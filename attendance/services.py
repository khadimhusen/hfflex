"""Attendance logic: raw punches in, one row per worker per day out."""
import calendar
from bisect import bisect_right
from collections import defaultdict
from datetime import date as date_type, datetime, time, timedelta

from django.db import transaction
from django.db.models import Count, Max, Min, Q
from django.utils.dateparse import parse_datetime

from employee.models import Worker

from . import rules, shifts
from .models import AttendanceDay, PunchLog, ShiftAssignment

NO_TIME_STATUSES = (AttendanceDay.ABSENT, AttendanceDay.LEAVE, AttendanceDay.WEEKLY_OFF, AttendanceDay.HOLIDAY)
PUNCH_STATUSES = (AttendanceDay.PRESENT, AttendanceDay.HALF, AttendanceDay.REVIEW)


class AttendanceError(ValueError):
    """Something the person using the screen must fix; the message is shown to them.
    field names the input that is wrong, when one is."""

    def __init__(self, message, field='detail'):
        super().__init__(message)
        self.field = field


# ---- worker codes ---------------------------------------------------------------

def clean_code(value):
    """A device code as stored: trimmed, and without leading zeros ("0037" and "37" are one person)."""
    text = str(value if value is not None else '').strip()
    return text.lstrip('0') or ('0' if text else '')


class WorkerMatcher:
    """Finds the worker a code belongs to on a given day. Load once, use for a whole batch."""

    def __init__(self):
        self.by_code = defaultdict(list)
        for worker in Worker.objects.exclude(emp_code__isnull=True).exclude(emp_code=''):
            self.by_code[clean_code(worker.emp_code)].append(worker)

    def find(self, code, day):
        """The worker with this code who was employed on `day`. A code shared by two workers
        (one has left) goes to whoever was employed then; if that is still not one person,
        None, so the punch is left for somebody to sort out rather than guessed."""
        candidates = self.by_code.get(clean_code(code), [])
        employed = [w for w in candidates
                    if w.date_of_join <= day and (w.date_of_releave is None or w.date_of_releave >= day)]
        if len(employed) > 1:
            employed = [w for w in employed if w.is_active] or employed
        return employed[0] if len(employed) == 1 else None


# ---- recording punches ----------------------------------------------------------

def _parse_when(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=None, microsecond=0)
    text = str(value or '').strip()
    for fmt in ('%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y_%H:%M'):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    parsed = parse_datetime(text.replace('T', ' ')) if text else None
    if parsed is None:
        raise ValueError(f'"{text}" is not a date and time')
    return parsed.replace(tzinfo=None, microsecond=0)


def record_punches(rows, source='manual', user=None):
    """Save punches from any source: dicts with emp_code, punched_at (a datetime or text),
    and optionally device and note. Punches already stored are skipped, so the same file
    or the same sync can be run twice safely. Returns the counts and then rebuilds the
    affected days."""
    result = {'received': 0, 'created': 0, 'duplicates': 0, 'invalid': 0, 'unmatched': 0, 'errors': []}
    clean = {}
    for index, row in enumerate(rows, start=1):
        result['received'] += 1
        try:
            code = clean_code(row.get('emp_code'))
            if not code:
                raise ValueError('no employee code')
            when = _parse_when(row.get('punched_at'))
        except (ValueError, AttributeError) as error:
            result['invalid'] += 1
            if len(result['errors']) < 20:
                result['errors'].append(f'Row {index}: {error}')
            continue
        key = (code, when)
        if key in clean:
            result['duplicates'] += 1
            continue
        clean[key] = {'device': str(row.get('device') or '')[:32], 'note': str(row.get('note') or '')[:200]}
    if not clean:
        return result

    first = min(when for _, when in clean)
    last = max(when for _, when in clean)
    codes = {code for code, _ in clean}
    existing = set(PunchLog.objects.filter(punched_at__gte=first, punched_at__lte=last, emp_code__in=codes)
                   .values_list('emp_code', 'punched_at'))
    matcher = WorkerMatcher()
    new_logs, touched = [], defaultdict(list)
    for (code, when), extra in clean.items():
        if (code, when) in existing:
            result['duplicates'] += 1
            continue
        worker = matcher.find(code, when.date())
        if worker is None:
            result['unmatched'] += 1
        else:
            touched[worker.pk].append(when.date())
        new_logs.append(PunchLog(worker=worker, emp_code=code, punched_at=when, source=source,
                                 created_by=user, **extra))
    with transaction.atomic():
        PunchLog.objects.bulk_create(new_logs, batch_size=1000, ignore_conflicts=True)
        for worker_id, days in touched.items():
            rebuild_days(Worker.objects.get(pk=worker_id), min(days), max(days) + timedelta(days=1))
    result['created'] = len(new_logs)
    return result


def relink_punches():
    """After a worker is given (or changes) an employee code: attach the punches that had
    no worker, then rebuild the days they touch."""
    matcher = WorkerMatcher()
    attached, touched = 0, defaultdict(list)
    for punch in PunchLog.objects.filter(worker__isnull=True):
        worker = matcher.find(punch.emp_code, punch.punched_at.date())
        if worker is not None:
            punch.worker = worker
            punch.save(update_fields=['worker'])
            touched[worker.pk].append(punch.punched_at.date())
            attached += 1
    for worker_id, days in touched.items():
        rebuild_days(Worker.objects.get(pk=worker_id), min(days), max(days) + timedelta(days=1))
    return {'attached': attached, 'still_unmatched': PunchLog.objects.filter(worker__isnull=True).count()}


CODE_MAX_LENGTH = 5                 # Worker.emp_code is at most this long


@transaction.atomic
def assign_code(code, worker, replace=False):
    """Give a worker the code that some punches came in under with nobody to own them. Their punches
    are attached and their days built (relink_punches). A worker who already has a different code keeps
    it unless replace is set (the old code's later punches would then have no owner), and a code
    another active worker has is refused. Returns relink_punches()'s counts."""
    code = clean_code(code)
    if not code:
        raise AttendanceError('Give the code.')
    if len(code) > CODE_MAX_LENGTH:
        raise AttendanceError(f'A code can be at most {CODE_MAX_LENGTH} characters.')
    if not PunchLog.objects.filter(worker__isnull=True, emp_code=code).exists():
        raise AttendanceError(f'No punches without a worker have the code {code}.')
    current = clean_code(worker.emp_code)
    if current and current != code and not replace:
        raise AttendanceError(f'{worker.worker_name} already has the code {worker.emp_code}. '
                              f'Choose to replace it if that code is wrong.')
    for other in Worker.objects.exclude(pk=worker.pk).filter(is_active=True).exclude(emp_code__isnull=True):
        if clean_code(other.emp_code) == code:
            raise AttendanceError(f'{other.worker_name} already has the code {code}.')
    worker.emp_code = code
    worker.save(update_fields=['emp_code'])
    return relink_punches()


def unmatched_codes():
    """Codes that punched but belong to nobody yet: the list to fix in the worker records."""
    return list(PunchLog.objects.filter(worker__isnull=True).values('emp_code')
                .annotate(punches=Count('id'), first=Min('punched_at'), last=Max('punched_at'))
                .order_by('-punches', 'emp_code'))


# ---- punches -> days ------------------------------------------------------------

def _sessions(times, overrides=None):
    """Punch times (ascending) grouped into work sessions: a session is the punches within SESSION_SPAN
    of its first one. A double tap is one punch. A punch a person set to Out ends its session (the next
    punch starts a new one), and one set to In starts a session: what they say is where the day ends or
    begins, whatever the clock would suggest."""
    overrides = overrides or {}
    sessions = []
    for when in times:
        if sessions and when - sessions[-1][-1] <= rules.DOUBLE_TAP and when not in overrides:
            continue
        starts_new = (not sessions
                      or when - sessions[-1][0] >= rules.SESSION_SPAN
                      or overrides.get(sessions[-1][-1]) == 'out'
                      or overrides.get(when) == 'in')
        if starts_new:
            sessions.append([when])
        else:
            sessions[-1].append(when)
    return sessions


# ---- shifts given for a range of dates ---------------------------------------------
# A worker's ShiftAssignment rows are date ranges (from_date to to_date, both days included) that
# never overlap. The shift on a day is the one of the range the day falls in; a day outside every
# range takes the shift of the last entry before it; before the first entry (or with none at all)
# it is the worker's usual shift, and with that unset the shift is guessed from the punches.

def shift_lookup(worker, date_from, date_to):
    """A function date -> the shift this worker is on that day. (A rebuild reads punches up to two
    days past its range, so entries starting up to then are loaded.)"""
    spans = list(ShiftAssignment.objects.filter(worker=worker, from_date__lte=date_to + timedelta(days=2))
                 .order_by('from_date').values_list('from_date', 'shift'))
    starts = [start for start, _ in spans]
    usual = worker.default_shift

    def shift_on(day):
        i = bisect_right(starts, day) - 1               # the last entry that began on or before the day
        return spans[i][1] if i >= 0 else usual
    return shift_on


def shifts_on(day):
    """Everyone employed on a day with the shift they have then, and why: 'range' (the day is in an
    entry), 'carried' (the last entry before it), 'usual' (their usual shift) or '' (none)."""
    workers = list(Worker.objects.filter(is_active=True, date_of_join__lte=day)
                   .filter(Q(date_of_releave__isnull=True) | Q(date_of_releave__gte=day)).order_by('worker_name'))
    last = {}
    for entry in ShiftAssignment.objects.filter(worker__in=workers, from_date__lte=day).order_by('from_date'):
        last[entry.worker_id] = entry
    rows = []
    for worker in workers:
        entry = last.get(worker.pk)
        if entry:
            source, shift = ('range' if entry.to_date >= day else 'carried'), entry.shift
        else:
            source, shift = ('usual' if worker.default_shift else ''), worker.default_shift
        rows.append({'worker': worker, 'shift': shift, 'source': source, 'entry': entry, 'usual': worker.default_shift})
    return rows


def rebuild_since(worker, start):
    """Work a worker's days out again from a date onwards, to today or their last punch if that is
    later. Something that changes at one date can change every day after it (the days after a shift
    entry take its shift; the sessions after a removed punch regroup), so a change is followed
    forward, not just the day it happened on. Starts a day earlier, for a 3rd-shift punch the evening
    before. Days corrected by hand are left alone. Returns how many day rows changed."""
    latest = PunchLog.objects.filter(worker=worker).aggregate(last=Max('punched_at'))['last']
    end = max(date_type.today(), start, latest.date() if latest else start)
    return rebuild_days(worker, start - timedelta(days=1), end)


def _kept(old, from_date, to_date):
    """What is left of an entry when a new one is given over from_date..to_date: the part before it
    and the part after it (none, one or two date ranges)."""
    one_day = timedelta(days=1)
    parts = []
    if old.from_date < from_date:
        parts.append((old.from_date, from_date - one_day))
    if old.to_date > to_date:
        parts.append((to_date + one_day, old.to_date))
    return parts


def _overlapping(worker, from_date, to_date):
    return ShiftAssignment.objects.filter(worker=worker, from_date__lte=to_date, to_date__gte=from_date)


def shift_conflicts(workers, from_date, to_date):
    """The entries that giving these workers a shift over from_date..to_date would replace or cut
    back, and what would be left of each -- so a person can be asked before it happens."""
    if to_date < from_date:
        raise AttendanceError('The to date must not be before the from date.')
    found = []
    for worker in workers:
        for old in _overlapping(worker, from_date, to_date).select_related('worker').order_by('from_date'):
            found.append({'entry': old, 'kept': _kept(old, from_date, to_date)})
    found.sort(key=lambda c: (c['entry'].worker.worker_name.lower(), c['entry'].from_date))
    return found


@transaction.atomic
def assign_shift(workers, from_date, to_date, shift, user=None):
    """Give workers a shift from one date to another, both included. Entries it overlaps are cut
    back, split or removed so the new one stands (shift_conflicts says which). Days corrected by
    hand are left alone. Returns how many day rows changed."""
    if not shifts.load().has(shift, active_only=True):
        raise AttendanceError('Choose one of the shifts.')
    if to_date < from_date:
        raise AttendanceError('The to date must not be before the from date.')
    changed = 0
    for worker in workers:
        earliest = from_date
        for old in list(_overlapping(worker, from_date, to_date)):
            earliest = min(earliest, old.from_date)
            parts = _kept(old, from_date, to_date)
            if not parts:
                old.delete()
                continue
            if len(parts) == 2:                           # the new entry sits inside it: keep both ends
                ShiftAssignment.objects.create(worker=worker, from_date=parts[1][0], to_date=parts[1][1],
                                               shift=old.shift, edited_by=old.edited_by)
            old.from_date, old.to_date = parts[0]
            old.save()
        ShiftAssignment.objects.create(worker=worker, from_date=from_date, to_date=to_date, shift=shift, edited_by=user)
        changed += rebuild_since(worker, earliest)
    return changed


@transaction.atomic
def remove_assignment(entry):
    """Take an entry away; its days fall back to the entry before them. Returns how many day rows changed."""
    worker, start = entry.worker, entry.from_date
    entry.delete()
    return rebuild_since(worker, start)


@transaction.atomic
def set_usual_shift(worker, shift):
    """Set the shift a worker normally works (blank clears it) and work this month's days out again
    with it. Days of earlier months, and days corrected by hand, are left as they are."""
    if shift and not shifts.load().has(shift, active_only=True):
        raise AttendanceError('Choose one of the shifts.', 'shift')
    worker.default_shift = shift
    worker.save(update_fields=['default_shift'])
    today = date_type.today()
    return rebuild_days(worker, today.replace(day=1), today)


def session_day(first, shift_on, catalogue=None):
    """The working day a session belongs to: the day it started, except that someone on a shift that
    starts just after midnight (the 3rd, 0:00 to 8:00) who punches in shortly before midnight is working
    the day that follows."""
    if first.hour >= 20:
        tomorrow = first.date() + timedelta(days=1)
        early = (catalogue or shifts.load()).get(shift_on(tomorrow))
        if early and early.start_hour < rules.EARLY_SHIFT_BEFORE_HOUR:
            return tomorrow
    return first.date()


def shift_for(started):
    """A guess for a worker with no default shift: Day or Night, from when they came in."""
    return 'Day' if rules.DAY_SHIFT_FROM_HOUR <= started.hour < rules.DAY_SHIFT_UNTIL_HOUR else 'Night'


def standard_minutes(shift, catalogue):
    """Time beyond this counts as overtime: the shift's own length, or the plain
    standard day when the shift is only a guess (shift is '' then)."""
    return catalogue.minutes(shift) or rules.STANDARD_DAY_MINUTES


ROLE_KEYS = ('in', 'out', 'break_on', 'break_off')           # what a person can set a punch to (besides 'other')


def assign_roles(session, overrides=None):
    """What each punch of one work session counts as. The rule: the first is In, the last is Out, and
    with four or more the 2nd and 3rd are Break On and Break Off; the rest are Undefined ('other').
    overrides ({time: role}) are punches a person set by hand: they always show as set, and the others
    are worked out around them. A session that has only an Out (the In was never punched) has no In.
    Returns the in, out, break_on and break_off times (None when there is none), 'roles' for every time,
    and 'break_problem': a break that is half there, backwards, or a missing third punch -- the day needs
    a person to look at it."""
    overrides = overrides or {}

    def chosen(role, latest=False):
        found = [t for t in session if overrides.get(t) == role]
        return (max(found) if latest else min(found)) if found else None

    free = [t for t in session if t not in overrides]
    in_t = chosen('in') or (free[0] if free else None)
    free_after = [t for t in free if t != in_t]
    out_t = chosen('out', latest=True) or (free_after[-1] if free_after else None)
    if out_t is not None and in_t is not None and out_t <= in_t:          # choices that contradict: no out
        out_t = None
    bon, boff = chosen('break_on'), chosen('break_off', latest=True)
    explicit_break = bon is not None or boff is not None
    between = [t for t in free if (in_t is None or in_t < t) and (out_t is None or t < out_t)]
    if not explicit_break and len(session) >= 4 and len(between) >= 2:
        bon, boff = between[0], between[1]
    problem = (bon is None) != (boff is None) or (bon is not None and boff <= bon)
    if not explicit_break and len(session) == 3 and out_t is not None and len(between) == 1:
        problem = True                                       # in, ONE middle punch, out
    roles = {t: 'other' for t in session}
    for when, role in ((in_t, 'in'), (out_t, 'out'), (bon, 'break_on'), (boff, 'break_off')):
        if when is not None:
            roles[when] = role
    for when, role in overrides.items():                     # what a person set always shows as set
        if when in roles:
            roles[when] = role
    return {'in': in_t, 'out': out_t, 'break_on': bon, 'break_off': boff, 'roles': roles,
            'break_problem': problem, 'explicit_break': explicit_break}


def summarise(session, shift='', overrides=None, catalogue=None):
    """One session of punch times -> the fields of the day row.
    shift is the worker's own shift, when they have one; without it the shift is guessed.
    overrides are the punches a person set to In / Out / Break On / Break Off by hand.
    catalogue is the shift list (shifts.load()), passed in by whoever works out many days."""
    catalogue = catalogue or shifts.load()
    found = assign_roles(session, overrides)
    first, last = found['in'], found['out']
    fields = {'shift': shift or (shift_for(first) if first else ''), 'in_time': first, 'out_time': last,
              'worked_minutes': 0, 'overtime_minutes': 0, 'remarks': '',
              'break_start': None, 'break_end': None, 'break_minutes': 0}
    if first is None:
        fields.update(status=AttendanceDay.REVIEW, remarks='In punch missing: add it by hand')
        return fields
    if last is None:
        fields.update(status=AttendanceDay.REVIEW, remarks='Only one punch: no out time')
        return fields
    gross = int((last - first).total_seconds() // 60)
    pause = 0
    if not found['break_problem'] and found['break_on'] is not None:
        fields['break_start'], fields['break_end'] = found['break_on'], found['break_off']
        pause = int((found['break_off'] - found['break_on']).total_seconds() // 60)
        fields['break_minutes'] = pause
    worked = max(0, gross - pause) if rules.DEDUCT_BREAK else gross
    fields['worked_minutes'] = worked
    if found['break_problem']:
        remark = ('A break punch is missing: check the punches' if found['explicit_break']
                  else 'Three punches: a break punch is missing')
        fields.update(status=AttendanceDay.REVIEW, remarks=remark)
    elif pause > rules.LONG_BREAK_MINUTES:
        fields.update(status=AttendanceDay.REVIEW, remarks=f'Break of {pause // 60}:{pause % 60:02d}: check the punches')
    elif worked >= rules.FULL_DAY_MINUTES:
        fields.update(status=AttendanceDay.PRESENT, overtime_minutes=max(0, worked - standard_minutes(shift, catalogue)))
    elif worked >= rules.HALF_DAY_MINUTES:
        fields['status'] = AttendanceDay.HALF
    else:
        fields.update(status=AttendanceDay.REVIEW, remarks='Very short stay')
    return fields


ANCHOR_LOOKBACK = timedelta(days=15)      # how far back to look for a point where the sessions are certain


def anchored(times, start):
    """Punch times (ascending, read from well before `start`) cut to begin where the sessions are certain.
    A session is the punches within SESSION_SPAN of its first, so grouping from an arbitrary punch can
    split a real session wrongly (a night shift's morning out-punch, read first, would look like an in and
    swallow the evening's real in). But a punch that comes SESSION_SPAN or more after the one before it
    always starts a session, whatever came earlier: begin at the last such punch at or before `start`."""
    chosen = 0
    for i, when in enumerate(times):
        if when > start:
            break
        if i == 0 or when - times[i - 1] >= rules.SESSION_SPAN:
            chosen = i
    return times[chosen:]


def calculation_punches(worker, window_start, window_end, code=None):
    """The punches a day is worked out from: those not left out ('deleted'), and not set to Undefined by
    hand. For a worker, or (worker None) for the punches of a code that has no worker. Returns their times
    in order -- from a point where the sessions are certain (anchored), which can be well before
    window_start -- and {time: role} for the ones a person set to In/Out/Break On/Break Off."""
    scope = PunchLog.objects.filter(punched_at__gte=window_start - ANCHOR_LOOKBACK, punched_at__lt=window_end,
                                    ignored=False)
    scope = scope.filter(worker=worker) if worker is not None else scope.filter(worker__isnull=True, emp_code=code)
    rows = list(scope.order_by('punched_at').values_list('punched_at', 'role'))
    times = anchored(sorted({when for when, role in rows if role != 'other'}), window_start)
    overrides = {when: role for when, role in rows if role in ROLE_KEYS}
    return times, overrides


def rebuild_days(worker, date_from, date_to):
    """Recalculate a worker's day rows between two dates from their punches.
    Rows corrected by hand are left alone; a row built from punches that no longer exist is removed."""
    window_start = datetime.combine(date_from - timedelta(days=1), time.min)
    window_end = datetime.combine(date_to + timedelta(days=2), time.min)
    times, overrides = calculation_punches(worker, window_start, window_end)
    shift_on = shift_lookup(worker, date_from, date_to)
    catalogue = shifts.load()
    by_date = defaultdict(list)
    for session in _sessions(times, overrides):
        day = session_day(session[0], shift_on, catalogue)
        if date_from <= day <= date_to:
            by_date[day].extend(session)
    existing = {row.date: row for row in AttendanceDay.objects.filter(worker=worker, date__gte=date_from,
                                                                         date__lte=date_to)}
    changed = 0
    for day, punches in by_date.items():
        row = existing.get(day)
        if row is not None and row.is_manual:
            continue
        fields = summarise(sorted(punches), shift_on(day), overrides, catalogue)
        if row is None:
            AttendanceDay.objects.create(worker=worker, date=day, **fields)
        else:
            for name, value in fields.items():
                setattr(row, name, value)
            row.save()
        changed += 1
    for day, row in existing.items():
        if day not in by_date and not row.is_manual and row.status in PUNCH_STATUSES:
            row.delete()                    # its punches are gone
            changed += 1
    return changed


def rebuild_range(date_from, date_to, worker=None):
    workers = [worker] if worker else Worker.objects.filter(
        Q(punches__punched_at__gte=datetime.combine(date_from - timedelta(days=1), time.min),
          punches__punched_at__lt=datetime.combine(date_to + timedelta(days=2), time.min))
        | Q(attendance_days__date__gte=date_from, attendance_days__date__lte=date_to)).distinct()
    return sum(rebuild_days(w, date_from, date_to) for w in workers)


# ---- corrections by hand --------------------------------------------------------

@transaction.atomic
def set_day(worker, day, status, user, in_time=None, out_time=None, shift='', remarks=''):
    """A person's decision for one worker's day. It stays until they clear it."""
    if status not in dict(AttendanceDay.MANUAL_STATUSES):
        raise AttendanceError('Choose a status for the day.')
    if status in NO_TIME_STATUSES:
        in_time = out_time = None
    if in_time and out_time and out_time <= in_time:
        raise AttendanceError('The out time must be after the in time.')
    worked = int((out_time - in_time).total_seconds() // 60) if in_time and out_time else 0
    shift = shift or shift_lookup(worker, day, day)(day)       # the day's own choice, else the worker's shift that week
    overtime = max(0, worked - standard_minutes(shift, shifts.load())) if status == AttendanceDay.PRESENT else 0
    if not shift and in_time:
        shift = shift_for(in_time)
    row, _ = AttendanceDay.objects.update_or_create(worker=worker, date=day, defaults={
        'status': status, 'in_time': in_time, 'out_time': out_time, 'shift': shift if status not in NO_TIME_STATUSES else '',
        'break_start': None, 'break_end': None, 'break_minutes': 0,           # a hand-made day has no break of its own
        'worked_minutes': worked, 'overtime_minutes': overtime, 'remarks': remarks.strip(),
        'is_manual': True, 'edited_by': user})
    return row


@transaction.atomic
def clear_manual(row):
    """Drop a hand-set day and let the punches decide again (nothing is left if there are none)."""
    worker, day = row.worker, row.date
    row.delete()
    rebuild_days(worker, day, day)
    return AttendanceDay.objects.filter(worker=worker, date=day).first()


# ---- who should be here ---------------------------------------------------------

def workers_for(day):
    """Workers on the roster for a day: employed that day, and active (or already with a row)."""
    return Worker.objects.filter(
        Q(is_active=True, date_of_join__lte=day) & (Q(date_of_releave__isnull=True) | Q(date_of_releave__gte=day))
        | Q(attendance_days__date=day)).distinct().order_by('worker_name')


# ---- shifts still running ------------------------------------------------------------

def clock_now():
    return datetime.now()


def shift_end(row, catalogue=None):
    """When the shift of a day row is over: by the shift's own hours, or (when it has none, or the person
    came in after them) a shift's length after the in punch."""
    shift = (catalogue or shifts.load()).get(row.shift)
    length = timedelta(minutes=shift.minutes) if shift else rules.UNKNOWN_SHIFT_LENGTH
    if shift:
        end = datetime.combine(row.date, time(shift.start_hour, shift.start_minute)) + length
        if end > row.in_time:
            return end
    return row.in_time + length


def still_on_shift(row, now, catalogue=None):
    """A day made from punches that looks unfinished (Needs Review or Half Day) while its shift, plus the
    grace for the out punch to arrive, is not over. A day with no in punch, or set by hand, is not."""
    return (not row.is_manual and row.status in (AttendanceDay.REVIEW, AttendanceDay.HALF)
            and row.in_time is not None and now < shift_end(row, catalogue) + rules.SHIFT_END_GRACE)


def show_working(rows, now=None):
    """Show the unfinished days of running shifts as Working. This only changes the rows in hand, never
    the database: when the shift is over the same row shows what it is."""
    now = now or clock_now()
    catalogue = shifts.load()
    for row in rows:
        if still_on_shift(row, now, catalogue):
            row.status, row.remarks = AttendanceDay.WORKING, ''
    return rows


def roster(day):
    rows = {r.worker_id: r for r in AttendanceDay.objects.filter(date=day).select_related('worker')}
    show_working(rows.values())
    return [(worker, rows.get(worker.pk)) for worker in workers_for(day)]


def holiday_on(day):
    """The company holiday on this date (from the holiday list), or None."""
    try:
        from holidaylist.models import Holiday
    except ImportError:             # the holiday list is not installed
        return None
    return Holiday.objects.filter(date=day).first()


@transaction.atomic
def mark_absent(day, user=None):
    """End-of-day: everyone on the roster with no row yet is Absent -- or on Holiday, when the
    date is on the holiday list. A punch that arrives later replaces this (it is not a
    hand-made decision)."""
    holiday = holiday_on(day)
    status, remarks = (AttendanceDay.HOLIDAY, f'Holiday: {holiday.name}') if holiday else (AttendanceDay.ABSENT, 'No punch')
    created = 0
    for worker, row in roster(day):
        if row is None:
            AttendanceDay.objects.create(worker=worker, date=day, status=status, remarks=remarks, edited_by=user)
            created += 1
    return created


# ---- the month sheet ------------------------------------------------------------

def month_range(year, month):
    return date_type(year, month, 1), date_type(year, month, calendar.monthrange(year, month)[1])


def punches_by_session_day(worker, date_from, date_to):
    """Every punch of a worker that counts (double taps included; the ones left out, 'deleted', are not),
    filed under the day its work session started -- so a night shift's morning out-punch sits with the
    evening it belongs to."""
    window_start = datetime.combine(date_from - timedelta(days=1), time.min)
    window_end = datetime.combine(date_to + timedelta(days=2), time.min)
    punches = list(PunchLog.objects.filter(worker=worker, punched_at__gte=window_start, punched_at__lt=window_end,
                                           ignored=False).order_by('punched_at', 'id'))
    times, overrides = calculation_punches(worker, window_start, window_end)
    starts = [session[0] for session in _sessions(times, overrides)]
    shift_on = shift_lookup(worker, date_from, date_to)
    catalogue = shifts.load()
    by_day, current = defaultdict(list), -1
    for punch in punches:
        while current + 1 < len(starts) and starts[current + 1] <= punch.punched_at:
            current += 1
        day = session_day(starts[current], shift_on, catalogue) if current >= 0 else None
        if day and date_from <= day <= date_to:
            by_day[day].append(punch)
    return by_day


ROLE_LABELS = {'in': 'In', 'out': 'Out', 'break_on': 'Break On', 'break_off': 'Break Off', 'other': 'Undefined',
               'deleted': 'Deleted'}


def classify_punches(punches):
    """For a list of PunchLog rows: {punch id: {'role', 'role_display', 'shift', 'by_hand'}} -- what each
    one counts as in its day (In, Out, Break On, Break Off, Undefined, or Deleted when it is left out of
    the calculation), the shift of that day, and whether a person set the role. The sessions are worked
    out from all of the worker's punches around these, so a page of the log still knows the punches
    that are not on it, and it uses the same rule the day sheets do (assign_roles)."""
    groups = defaultdict(list)
    for punch in punches:
        groups[('w', punch.worker_id) if punch.worker_id else ('c', punch.emp_code)].append(punch)
    result, catalogue = {}, shifts.load()
    for (kind, key), items in groups.items():
        lo = min(p.punched_at for p in items) - timedelta(days=1)
        hi = max(p.punched_at for p in items) + timedelta(days=1)
        times, overrides = calculation_punches(items[0].worker if kind == 'w' else None, lo, hi,
                                               code=None if kind == 'w' else key)
        if kind == 'w':
            shift_on = shift_lookup(items[0].worker, lo.date(), hi.date())
        else:
            shift_on = lambda day: ''
        roles, shift_of, spans = {}, {}, []
        for session in _sessions(times, overrides):
            roles.update(assign_roles(session, overrides)['roles'])
            guess = shift_for(session[0]) if kind == 'w' and overrides.get(session[0]) != 'out' else ''   # an Out with no In: unknown
            shift = shift_on(session_day(session[0], shift_on, catalogue)) or guess
            shift_of.update({when: shift for when in session})
            spans.append((session[0], shift))
        for punch in items:
            if punch.ignored:
                role = 'deleted'
            elif punch.role == 'other':
                role = 'other'
            else:
                role = roles.get(punch.punched_at, 'other')                  # a double tap is in no session
            shift = shift_of.get(punch.punched_at)
            if shift is None:                          # left out or set to Undefined: the shift of the session it is in
                inside = [s for start, s in spans if start <= punch.punched_at < start + rules.SESSION_SPAN]
                if inside:
                    shift = inside[-1]
                else:
                    shift = (shift_on(punch.punched_at.date()) or shift_for(punch.punched_at)) if kind == 'w' else ''
            result[punch.pk] = {'role': role, 'role_display': ROLE_LABELS[role], 'shift': shift,
                                'by_hand': bool(punch.role)}
    return result


@transaction.atomic
def change_punch(punch, user, ignored=None, role=None):
    """A person's correction of one punch, which stays as it came in: leave it out of the calculation
    (ignored=True) or bring it back (False), and/or say what it counts as (role: In, Out, Break On,
    Break Off, Undefined, or '' to let the day decide). The worker's days are then worked out again
    from that day onwards. Returns how many day rows changed."""
    if role is not None and role not in ROLE_KEYS + ('other', ''):
        raise AttendanceError('Choose In, Out, Break On, Break Off or Undefined.')
    if ignored is not None:
        punch.ignored = bool(ignored)
    if role is not None:
        punch.role = role
    punch.edited, punch.edited_by = datetime.now().replace(microsecond=0), user
    punch.save(update_fields=['ignored', 'role', 'edited', 'edited_by'])
    return rebuild_since(punch.worker, punch.punched_at.date()) if punch.worker_id else 0


def person_month(worker, year, month):
    """One worker's month, every calendar day in order: the day row (or none), whether they were
    employed that day, and the company holiday on it. Plus the same totals the month sheet shows."""
    first, last = month_range(year, month)
    rows = {r.date: r for r in show_working(list(AttendanceDay.objects.filter(
        worker=worker, date__gte=first, date__lte=last).select_related('worker', 'edited_by')))}
    holidays = {}
    try:
        from holidaylist.models import Holiday
        holidays = {h.date: h.name for h in Holiday.objects.filter(date__gte=first, date__lte=last)}
    except ImportError:             # the holiday list is not installed
        pass
    punches_by_day = punches_by_session_day(worker, first, last)
    days, counts, worked, overtime = [], defaultdict(int), 0, 0
    for number in range(1, last.day + 1):
        day = date_type(year, month, number)
        row = rows.get(day)
        employed = day >= worker.date_of_join and (worker.date_of_releave is None or day <= worker.date_of_releave)
        days.append({'date': day, 'employed': employed, 'holiday': holidays.get(day, ''), 'row': row,
                     'punches': punches_by_day.get(day, [])})
        if row is not None:
            counts[row.status] += 1
            worked += row.worked_minutes
            overtime += row.overtime_minutes
    counts = dict(counts)
    paid = (counts.get(AttendanceDay.PRESENT, 0) + counts.get(AttendanceDay.LEAVE, 0)
            + counts.get(AttendanceDay.WEEKLY_OFF, 0) + counts.get(AttendanceDay.HOLIDAY, 0)
            + counts.get(AttendanceDay.HALF, 0) / 2)
    return {'days': days, 'counts': counts, 'worked_minutes': worked, 'overtime_minutes': overtime,
            'paid_days': paid, 'not_marked': sum(1 for d in days if d['employed'] and d['row'] is None
                                                  and d['date'] <= date_type.today())}


def month_sheet(year, month):
    """Every worker with a row that month (or on the roster), a status per day, and totals."""
    first, last = month_range(year, month)
    rows = defaultdict(dict)
    for row in show_working(list(AttendanceDay.objects.filter(date__gte=first, date__lte=last)
                                 .select_related('worker'))):
        rows[row.worker_id][row.date.day] = row
    workers = {w.pk: w for w in Worker.objects.filter(pk__in=rows)}
    for worker in Worker.objects.filter(is_active=True, date_of_join__lte=last).filter(
            Q(date_of_releave__isnull=True) | Q(date_of_releave__gte=first)):
        workers.setdefault(worker.pk, worker)
    sheet = []
    for worker in sorted(workers.values(), key=lambda w: (w.worker_name or '').lower()):
        days = rows.get(worker.pk, {})
        counts = defaultdict(int)
        worked = overtime = 0
        for row in days.values():
            counts[row.status] += 1
            worked += row.worked_minutes
            overtime += row.overtime_minutes
        sheet.append({'worker': worker, 'days': days, 'counts': dict(counts), 'worked_minutes': worked,
                      'overtime_minutes': overtime,
                      'paid_days': counts[AttendanceDay.PRESENT] + counts[AttendanceDay.LEAVE]
                      + counts[AttendanceDay.WEEKLY_OFF] + counts[AttendanceDay.HOLIDAY]
                      + counts[AttendanceDay.HALF] / 2})
    return sheet
