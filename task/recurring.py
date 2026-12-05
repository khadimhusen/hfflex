"""When a recurring task is due to be created -- the rules, used by the daily command and by the
forms that save the settings.

A task is created `advance_days` before it is due. The command runs once a day, but a run can be
missed, so it does not insist on the exact day:

  monthly   every due date from today up to `advance_days` ahead (also across the end of a month)
  interval  once the day has come; if the whole period was missed, one task, due today

Nothing is ever created with a due date in the past: an overdue task would lock its assignee for
something they were never shown."""
from datetime import date, timedelta

EVERY_MONTH = list(range(1, 13))


def parse_months(text):
    """'1,2, 3,' -> [1, 2, 3]. Empty pieces are ignored; anything else that is not a month is an error."""
    months = set()
    for piece in str(text or '').split(','):
        piece = piece.strip()
        if not piece:
            continue
        if not piece.isdigit() or not 1 <= int(piece) <= 12:
            raise ValueError(f'"{piece}" is not a month: use numbers 1 to 12, separated by commas.')
        months.add(int(piece))
    return sorted(months)


def tidy_months(text):
    return ','.join(str(m) for m in parse_months(text))


def schedule_errors(recur_type, day_of_month, months, interval_days):
    """What is wrong with a recurring task's schedule, by field name ({} when it will work)."""
    errors = {}
    if recur_type == 'monthly':
        if not day_of_month or not 1 <= day_of_month <= 31:
            errors['day_of_month'] = 'Give the day of the month the task is due (1 to 31).'
        try:
            if not parse_months(months):
                errors['months'] = 'Give the months, e.g. 1,2,3,4,5,6,7,8,9,10,11,12 for every month.'
        except ValueError as problem:
            errors['months'] = str(problem)
    elif recur_type == 'interval' and not interval_days:
        errors['interval_days'] = 'Give how many days apart the task repeats (at least 1).'
    return errors


def monthly_due_dates(day_of_month, months, today, advance_days):
    """The dates between today and `advance_days` ahead on which a monthly task falls due. A month
    without that day (the 31st of April) has none."""
    last_day = today + timedelta(days=advance_days)
    found = []
    year, month = today.year, today.month
    while (year, month) <= (last_day.year, last_day.month):
        if month in months:
            try:
                due = date(year, month, day_of_month)
            except ValueError:
                due = None
            if due is not None and today <= due <= last_day:
                found.append(due)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return found


def interval_due_date(last_due, interval_days, today, advance_days):
    """The due date of the interval task to create today, or None when it is not time yet."""
    if last_due is None:                                  # never created: start now
        return today + timedelta(days=advance_days)
    due = last_due + timedelta(days=interval_days)
    if today < due - timedelta(days=advance_days):
        return None
    return max(due, today)                                # missed altogether: due today, not in the past


# ---- choosing the start of an "every N days" task -------------------------------------------------
# No separate field is stored: the command counts from `last_created_date` (the due date last
# handled), so a chosen date is recorded as "one period before it" and becomes the next due date.

START_TOO_EARLY = 'Pick tomorrow or a later date. For something due today, add an ordinary task.'


def next_due_date(r):
    """When an 'every N days' task is next due, or None when that is not fixed yet."""
    if r is None or r.recur_type != 'interval' or not r.last_created_date or not r.interval_days:
        return None
    return r.last_created_date + timedelta(days=r.interval_days)


def start_date_error(start, shown, today=None):
    """Why `start` cannot be chosen, or None. `shown` is the next due date the form already had:
    leaving that as it was is never an error, even if it has slipped into the past."""
    if start is None or start == shown or start > (today or date.today()):
        return None
    return START_TOO_EARLY


def apply_start_date(r, start, today=None):
    """Make `start` the next due date. A date that is not in the future changes nothing (an old
    date merely left in the form)."""
    if r.recur_type == 'interval' and r.interval_days and start and start > (today or date.today()):
        r.last_created_date = start - timedelta(days=r.interval_days)


def due_dates(r, today):
    """The due dates for which recurring task `r` should have a task by now and may not yet.
    Raises ValueError when its schedule is unusable."""
    problems = schedule_errors(r.recur_type, r.day_of_month, r.months, r.interval_days)
    if problems:
        raise ValueError(' '.join(problems.values()))
    advance = r.advance_days or 0
    if r.recur_type == 'monthly':
        dates = monthly_due_dates(r.day_of_month, parse_months(r.months), today, advance)
        return [d for d in dates if r.last_created_date is None or d > r.last_created_date]
    due = interval_due_date(r.last_created_date, r.interval_days, today, advance)
    return [due] if due is not None else []
