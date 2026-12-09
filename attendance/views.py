"""Worker attendance in the old app (server-rendered pages): the daily sheet, one person's month,
the month sheet, the shift roster and the punch log. The same data, rules and access (HR only) as
the new app: everything is done by services and actions."""
from datetime import date as date_type, datetime, timedelta
from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from crm.querysets import can_use_attendance, can_view_attendance
from employee.models import Worker

from . import actions, services, shifts
from .exports import excel_filename, generate_month_xlsx
from .filters import PunchFilter
from .forms import AssignCodeForm, DayForm, FetchForm, ImportForm, PunchForm, ShiftForm, people, person_label
from .models import ROLES, AttendanceDay, PunchLog, ShiftAssignment

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
PAGE_SIZE = 50
STATUS_SHORT = {'present': 'P', 'half': 'H', 'absent': 'A', 'leave': 'L', 'weekly_off': 'WO', 'holiday': 'HD',
                'review': '?', 'working': 'W'}
ROLE_CHOICES = [('', 'Automatic')] + ROLES


def _page(allowed, message):
    def wrap(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            if not allowed(request.user, request.method):
                raise PermissionDenied(message)
            return view(request, *args, **kwargs)
        return login_required(login_url='/login/')(inner)
    return wrap


def _may_read(user, method):
    """A page to look at: view-only users may open it, and anything but a GET needs the right to change."""
    return can_view_attendance(user) if method in ('GET', 'HEAD') else can_use_attendance(user)


# A page for looking (view-only users included).
hr_page = _page(_may_read, 'Attendance is only for HR and the attendance departments.')
# A page or action that changes something: not for view-only users, however they ask for it.
edit_page = _page(lambda user, method: can_use_attendance(user), 'You can look at attendance but not change it.')


# ---- small helpers ------------------------------------------------------------------

def _date(value, default=None):
    try:
        return datetime.strptime(str(value), '%Y-%m-%d').date()
    except ValueError:
        return default


def _month(value):
    """(year, month) from 'YYYY-MM', or this month."""
    try:
        parsed = datetime.strptime(str(value), '%Y-%m')
    except ValueError:
        parsed = date_type.today()
    return parsed.year, parsed.month


def _month_text(year, month):
    return f'{year}-{month:02d}'


def _next_month(year, month, step):
    index = year * 12 + month - 1 + step
    return index // 12, index % 12 + 1


def _worker(value):
    try:
        return Worker.objects.filter(pk=int(value)).first()
    except (ValueError, TypeError):
        return None


def _url(name, params=None, args=None):
    url = reverse(f'attendance:{name}', args=args)
    kept = {k: v for k, v in (params or {}).items() if v not in (None, '')}
    return f'{url}?{urlencode(kept, doseq=True)}' if kept else url


def _back(request, default):
    """Where to go after saving: the page the person came from, if it is one of ours."""
    url = request.POST.get('next') or request.GET.get('next')
    if url and url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
        return url
    return default


def _page_query(request):
    kept = request.GET.copy()
    kept.pop('page', None)
    return kept.urlencode()


# ---- the daily sheet ----------------------------------------------------------------

@hr_page
def daily(request):
    today = date_type.today()
    day = _date(request.GET.get('date'), today)
    status = request.GET.get('status', '')
    search = (request.GET.get('q') or '').strip()
    rows = services.roster(day)
    counts = {'not_marked': 0}
    for _, row in rows:
        key = row.status if row else 'not_marked'
        counts[key] = counts.get(key, 0) + 1
    chips = [{'key': key, 'label': label, 'count': counts.get(key, 0),
              'url': _url('daily', {'date': day, 'q': search, 'status': '' if status == key else key})}
             for key, label in AttendanceDay.STATUSES + [('not_marked', 'Not marked')]]
    needle = search.lower()
    shown = [(worker, row) for worker, row in rows
             if (not needle or needle in f'{worker.worker_name} {worker.emp_code or ""}'.lower())
             and (not status or (row.status if row else 'not_marked') == status)]
    return render(request, 'attendance/daily.html', {
        'day': day, 'today': today, 'previous': day - timedelta(days=1), 'next_day': day + timedelta(days=1),
        'status': status, 'search': search, 'chips': chips, 'rows': shown, 'total': len(rows),
        'statuses': AttendanceDay.MANUAL_STATUSES, 'can_mark_absent': day <= today and counts['not_marked'] > 0,
        'month': _month_text(day.year, day.month),
    })


@edit_page
@require_POST
def mark_absent(request):
    day = _date(request.POST.get('date'))
    if day is None or day > date_type.today():
        messages.error(request, 'That day has not happened yet.')
    else:
        created = services.mark_absent(day, request.user)
        messages.success(request, f'{created} marked.')
    return redirect(_back(request, _url('daily', {'date': day})))


@edit_page
@require_POST
def quick_mark(request, worker_id, day):
    """A decision for the day that keeps the times already on it (a day off carries none)."""
    worker, when = get_object_or_404(Worker, pk=worker_id), _date(day)
    if when is None:
        raise Http404
    row = AttendanceDay.objects.filter(worker=worker, date=when).first()
    try:
        services.set_day(worker, when, request.POST.get('status', ''), request.user,
                         in_time=row.in_time if row else None, out_time=row.out_time if row else None,
                         shift=row.shift if row else '', remarks=row.remarks if row else '')
        messages.success(request, f'{worker.worker_name} marked.')
    except services.AttendanceError as error:
        messages.error(request, str(error))
    return redirect(_back(request, _url('daily', {'date': when})))


@edit_page
def day_edit(request, worker_id, day):
    worker, when = get_object_or_404(Worker, pk=worker_id), _date(day)
    if when is None:
        raise Http404
    row = AttendanceDay.objects.filter(worker=worker, date=when).select_related('edited_by').first()
    back = _back(request, _url('daily', {'date': when}))
    initial = {'status': row.status if row else AttendanceDay.PRESENT, 'shift': row.shift if row else '',
               'in_time': row.in_time if row else None, 'out_time': row.out_time if row else None,
               'remarks': row.remarks if row else ''}
    form = DayForm(request.POST or None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        values = form.cleaned_data
        try:
            services.set_day(worker, when, values['status'], request.user, in_time=values['in_time'],
                             out_time=values['out_time'], shift=values['shift'], remarks=values['remarks'])
        except services.AttendanceError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, 'The day is saved. Later punches will not change it.')
            return redirect(back)
    punches = services.punches_by_session_day(worker, when, when).get(when, [])
    return render(request, 'attendance/day_form.html', {
        'worker': worker, 'day': when, 'row': row, 'form': form, 'next': back, 'punches': punches,
    })


@edit_page
@require_POST
def day_clear(request, worker_id, day):
    """"Use punches again": drop the hand-made day and let the punches decide."""
    row = get_object_or_404(AttendanceDay, worker_id=worker_id, date=_date(day))
    services.clear_manual(row)
    messages.success(request, 'The day was worked out from the punches again.')
    return redirect(_back(request, _url('daily', {'date': _date(day)})))


# ---- one person's month -------------------------------------------------------------

def _day_kind(entry, today):
    if entry['row']:
        return 'row'
    if not entry['employed']:
        return 'not_employed'
    if entry['holiday']:
        return 'holiday'
    return 'not_marked' if entry['date'] <= today else 'future'


@hr_page
def person(request):
    today = date_type.today()
    year, month = _month(request.GET.get('month'))
    month_text = _month_text(year, month)
    worker = _worker(request.GET.get('worker'))
    show = request.GET.get('show', '')
    tab = 'log' if request.GET.get('tab') == 'log' else 'days'
    months = {_month_text(*_next_month(today.year, today.month, -i)) for i in range(37)} | {month_text}
    context = {
        'workers': [(w.pk, person_label(w)) for w in people()], 'worker': worker, 'month': month_text,
        'months': [(m, datetime.strptime(m, '%Y-%m')) for m in sorted(months, reverse=True)],
        'previous': _month_text(*_next_month(year, month, -1)), 'following': _month_text(*_next_month(year, month, 1)),
        'this_month': _month_text(today.year, today.month), 'show': show, 'tab': tab, 'today': today,
        'show_choices': [('', 'All days')] + AttendanceDay.STATUSES + [('not_marked', 'Not marked')],
        'usual_choices': [('', 'Not set (guess from punches)')] + shifts.choices(active_only=False),
        'usual_text': shifts.names().get(worker.default_shift, worker.default_shift) if worker else '',
    }
    if worker:
        data = services.person_month(worker, year, month)
        days = []
        for entry in data['days']:
            entry['kind'] = _day_kind(entry, today)
            key = entry['row'].status if entry['row'] else entry['kind']
            if not show or key == show:
                days.append(entry)
        counts = {**data['counts'], 'not_marked': data['not_marked']}
        first, last = services.month_range(year, month)
        context.update({
            'data': data, 'days': days,
            'chips': [{'key': key, 'label': label, 'count': counts.get(key, 0),
                       'url': _url('person', {'worker': worker.pk, 'month': month_text,
                                              'show': '' if show == key else key})}
                      for key, label in AttendanceDay.STATUSES + [('not_marked', 'Not marked')]],
            'punch_count': sum(len(entry['punches']) for entry in data['days']),
        })
        if tab == 'log':
            log = list(PunchLog.objects.filter(worker=worker, punched_at__date__gte=first, punched_at__date__lte=last)
                       .select_related('worker', 'created_by').order_by('punched_at', 'id'))
            roles = services.classify_punches(log)
            for punch in log:
                punch.kind = roles.get(punch.pk, {})
            context['log'] = log
    return render(request, 'attendance/person.html', context)


@edit_page
@require_POST
def person_shift(request):
    worker = get_object_or_404(Worker, pk=request.POST.get('worker') or 0)
    try:
        services.set_usual_shift(worker, request.POST.get('shift', ''))
        messages.success(request, "The worker's usual shift is saved. This month's days were worked out again.")
    except services.AttendanceError as error:
        messages.error(request, str(error))
    return redirect(_back(request, _url('person', {'worker': worker.pk})))


# ---- the month sheet ------------------------------------------------------------------

@hr_page
def month_view(request):
    year, month = _month(request.GET.get('month'))
    search = (request.GET.get('q') or '').strip()
    first, last = services.month_range(year, month)
    days = [date_type(year, month, n) for n in range(1, last.day + 1)]
    needle = search.lower()
    rows = []
    for entry in services.month_sheet(year, month):
        worker = entry['worker']
        if needle and needle not in f'{worker.worker_name} {worker.emp_code or ""}'.lower():
            continue
        logs = services.punches_by_session_day(worker, first, last) if entry['days'] else {}
        cells = []
        for day in days:
            row = entry['days'].get(day.day)
            cell = {'date': day, 'row': row}
            if row:
                parts = [row.get_status_display()]
                if row.worked_minutes:
                    parts.append(f'{row.worked_minutes // 60}:{row.worked_minutes % 60:02d} h')
                if row.is_manual:
                    parts.append('set by hand')
                punches = logs.get(day, [])
                if punches:
                    times = ', '.join(p.punched_at.strftime('%H:%M' if p.punched_at.date() == day else '%H:%M (%d/%m)')
                                      for p in punches)
                    parts.append(f'Logs ({len(punches)}): {times}')
                cell.update(short=STATUS_SHORT[row.status], title=' | '.join(parts))
            cells.append(cell)
        rows.append({**entry, 'cells': cells,
                     'totals': [entry['counts'].get(key, 0) or '' for key, _ in AttendanceDay.STATUSES]})
    return render(request, 'attendance/month.html', {
        'month': _month_text(year, month), 'first': first, 'days': days, 'rows': rows, 'search': search,
        'previous': _month_text(*_next_month(year, month, -1)), 'following': _month_text(*_next_month(year, month, 1)),
        'this_month': _month_text(date_type.today().year, date_type.today().month),
        'legend': [(key, STATUS_SHORT[key], label) for key, label in AttendanceDay.STATUSES],
    })


@hr_page
def month_excel(request):
    year, month = _month(request.GET.get('month'))
    response = HttpResponse(content_type=XLSX)
    response['Content-Disposition'] = f'attachment; filename="{excel_filename(year, month)}"'
    generate_month_xlsx(response, year, month, services.month_sheet(year, month))
    return response


# ---- the shift roster ---------------------------------------------------------------

@hr_page
def roster(request):
    today = date_type.today()
    tab = 'all' if request.GET.get('tab') == 'all' else 'date'
    context = {'tab': tab, 'today': today}
    if tab == 'date':
        day = _date(request.GET.get('date'), today)
        search = (request.GET.get('q') or '').strip()
        rows = services.shifts_on(day)
        counts = [(shift.key, sum(1 for r in rows if r['shift'] == shift.key)) for shift in shifts.load().shifts]
        counts.append(('No shift', sum(1 for r in rows if not r['shift'])))
        needle = search.lower()
        context.update({
            'day': day, 'previous': day - timedelta(days=1), 'next_day': day + timedelta(days=1), 'search': search,
            'counts': [(label, count) for label, count in counts if count],
            'rows': [r for r in rows
                     if not needle or needle in f'{r["worker"].worker_name} {r["worker"].emp_code or ""}'.lower()],
        })
    else:
        worker = _worker(request.GET.get('worker'))
        entries = ShiftAssignment.objects.select_related('worker')
        if worker:
            entries = entries.filter(worker=worker)
        names = shifts.names()
        entries = list(entries[:500])
        for entry in entries:
            entry.shift_text = names.get(entry.shift, entry.shift)
        context.update({'worker': worker, 'workers': [(w.pk, person_label(w)) for w in people()],
                        'entries': entries})
    return render(request, 'attendance/shifts.html', context)


@edit_page
def shift_give(request):
    """Give a shift. If the dates overlap shifts already given, ask first, saying what is replaced."""
    back = _back(request, _url('shifts'))
    if request.method == 'POST':
        form = ShiftForm(request.POST)
        if form.is_valid() and not request.POST.get('go_back'):
            values = form.cleaned_data
            workers = list(values['workers'])
            args = (workers, values['from_date'], values['to_date'])
            try:
                overlaps = [] if request.POST.get('confirm') else services.shift_conflicts(*args)
                if overlaps:
                    return render(request, 'attendance/shift_confirm.html', {
                        'overlaps': overlaps, 'workers': workers, 'values': values, 'next': back})
                services.assign_shift(*args, values['shift'], request.user)
            except services.AttendanceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, f'Shift saved for {len(workers)} worker{"" if len(workers) == 1 else "s"}. '
                                          'The days were worked out again.')
                return redirect(back)
    else:
        start = _date(request.GET.get('from'), date_type.today())
        form = ShiftForm(initial={'workers': [w for w in [_worker(request.GET.get('worker'))] if w],
                                  'from_date': start, 'to_date': start + timedelta(days=6)})
    return render(request, 'attendance/shift_form.html', {'form': form, 'next': back})


@edit_page
@require_POST
def shift_remove(request, pk):
    entry = get_object_or_404(ShiftAssignment.objects.select_related('worker'), pk=pk)
    services.remove_assignment(entry)
    messages.success(request, 'The entry was removed. Its days were worked out again.')
    return redirect(_back(request, _url('shifts', {'tab': 'all'})))


# ---- the punch log ------------------------------------------------------------------

@hr_page
def punch_list(request):
    data = request.GET.copy()
    if data.get('hide_deleted'):
        data['ignored'] = 'false'
    found = PunchFilter(data, queryset=PunchLog.objects.select_related('worker', 'created_by')).qs
    page = Paginator(found, PAGE_SIZE).get_page(request.GET.get('page'))
    roles = services.classify_punches(list(page))
    for punch in page:
        punch.kind = roles.get(punch.pk, {})
    filters = {key: request.GET.get(key, '')
               for key in ('search', 'date_from', 'date_to', 'source', 'unmatched', 'hide_deleted')}
    return render(request, 'attendance/punches.html', {
        'page_obj': page, 'filters': filters, 'query': _page_query(request), 'sources': PunchLog.SOURCES,
        'role_choices': ROLE_CHOICES, 'unknown_count': len(services.unmatched_codes()),
    })


@edit_page
def punch_new(request):
    back = _back(request, _url('punches'))
    if request.method == 'POST':
        form = PunchForm(request.POST)
        if form.is_valid():
            try:
                actions.add_manual_punch(form.cleaned_data['worker'], form.when(), form.cleaned_data['note'],
                                         request.user)
            except services.AttendanceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, 'Punch added. The day was worked out again.')
                return redirect(back)
    else:
        form = PunchForm(initial={'worker': _worker(request.GET.get('worker')), 'date': _date(request.GET.get('date'))})
    return render(request, 'attendance/punch_form.html', {'form': form, 'next': back})


def _punch(pk):
    return get_object_or_404(PunchLog.objects.select_related('worker'), pk=pk)


@edit_page
@require_POST
def punch_delete(request, pk):
    services.change_punch(_punch(pk), request.user, ignored=True)
    messages.success(request, 'The punch is left out of the calculation. It can be brought back.')
    return redirect(_back(request, _url('punches')))


@edit_page
@require_POST
def punch_restore(request, pk):
    services.change_punch(_punch(pk), request.user, ignored=False)
    messages.success(request, 'The punch is back in the calculation.')
    return redirect(_back(request, _url('punches')))


@edit_page
@require_POST
def punch_role(request, pk):
    try:
        services.change_punch(_punch(pk), request.user, role=request.POST.get('role', ''))
        messages.success(request, 'Saved. The days were worked out again.')
    except services.AttendanceError as error:
        messages.error(request, str(error))
    return redirect(_back(request, _url('punches')))


@edit_page
def punch_import(request):
    form, result = ImportForm(), None
    if request.method == 'POST':
        form = ImportForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                result = actions.import_csv(form.cleaned_data['file'], request.user)
            except services.AttendanceError as error:
                form.add_error('file', str(error))
    return render(request, 'attendance/punch_import.html', {'form': form, 'result': result})


@edit_page
def punch_fetch(request):
    today = date_type.today()
    result = None
    if request.method == 'POST':
        form = FetchForm(request.POST)
        if form.is_valid():
            try:
                result = actions.fetch_now(form.cleaned_data['date_from'], form.cleaned_data['date_to'])
            except services.AttendanceError as error:
                form.add_error(None, str(error))
    else:
        form = FetchForm(initial={'date_from': today - timedelta(days=2), 'date_to': today})
    return render(request, 'attendance/punch_fetch.html', {'form': form, 'result': result,
                                                           'max_days': actions.FETCH_MAX_DAYS})


@hr_page
def unknown_codes(request):
    return render(request, 'attendance/unknown.html', {'codes': services.unmatched_codes()})


@edit_page
@require_POST
def relink(request):
    result = services.relink_punches()
    messages.success(request, f'{result["attached"]} punches attached; {result["still_unmatched"]} still have no worker.')
    return redirect('attendance:unknown')


@edit_page
def assign_code(request):
    code = request.POST.get('code') or request.GET.get('code') or ''
    entry = next((c for c in services.unmatched_codes() if c['emp_code'] == code), None)
    if entry is None:
        messages.error(request, f'No punches without a worker have the code {code}.')
        return redirect('attendance:unknown')
    form = AssignCodeForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        worker = form.cleaned_data['worker']
        try:
            result = services.assign_code(code, worker, form.cleaned_data['replace'])
        except services.AttendanceError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f'Code {code} given to {worker.worker_name}: {result["attached"]} punches '
                                      'attached and their days built.')
            return redirect('attendance:unknown')
    return render(request, 'attendance/assign_code.html', {'form': form, 'entry': entry})
