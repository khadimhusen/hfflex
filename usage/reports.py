"""What the directors see: screen time per person, one person's days, who is online, and
what the marketing people have been doing in the CRM."""
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.contrib.auth.models import User
from django.db.models import Count

from crm.models import DealAttachment, DealStageHistory, DealTask, Lead, Deal, Note
from employee.models import Department
from quotation.models import Quotation

from .models import UsageDay
from .services import machine_login_ids

ONLINE_WITHIN = timedelta(minutes=3)
MAX_RANGE_DAYS = 366


def full_name(user):
    return user.get_full_name().strip() or user.username


def tracked_users():
    """Active people who use the site: everyone except the machine logins."""
    return User.objects.filter(is_active=True).exclude(pk__in=machine_login_ids()).order_by(
        'first_name', 'username')


def _bounds(date_from, date_to):
    return datetime.combine(date_from, time.min), datetime.combine(date_to + timedelta(days=1), time.min)


def _top(counter, limit=None):
    ranked = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    return ranked[:limit] if limit else ranked


def summary(date_from, date_to):
    """One row per tracked person: total active time in the range, days active, average per
    active day, first and last time seen, and the modules they spent it in."""
    rows = defaultdict(lambda: {'seconds': 0, 'days': 0, 'first': None, 'last': None,
                                'modules': defaultdict(int)})
    for day in UsageDay.objects.filter(date__gte=date_from, date__lte=date_to):
        row = rows[day.user_id]
        row['seconds'] += day.active_seconds
        row['days'] += 1
        row['first'] = day.first_seen if row['first'] is None else min(row['first'], day.first_seen)
        row['last'] = day.last_seen if row['last'] is None else max(row['last'], day.last_seen)
        for module, seconds in day.modules.items():
            row['modules'][module] += seconds
    result = []
    for user in tracked_users():
        row = rows.get(user.pk)
        modules = _top(row['modules']) if row else []
        result.append({
            'user': user.pk, 'username': user.username, 'name': full_name(user),
            'total_seconds': row['seconds'] if row else 0,
            'active_days': row['days'] if row else 0,
            'average_seconds': round(row['seconds'] / row['days']) if row and row['days'] else 0,
            'first_seen': row['first'] if row else None,
            'last_seen': row['last'] if row else None,
            'top_module': modules[0][0] if modules else '',
            'modules': [{'module': m, 'seconds': s} for m, s in modules],
        })
    return result


def user_detail(user, date_from, date_to):
    """One person's days in the range (newest first) and their module and page totals."""
    days, modules, pages = [], defaultdict(int), defaultdict(int)
    for day in UsageDay.objects.filter(user=user, date__gte=date_from, date__lte=date_to).order_by('-date'):
        days.append({
            'date': day.date, 'active_seconds': day.active_seconds, 'first_seen': day.first_seen,
            'last_seen': day.last_seen,
            'modules': [{'module': m, 'seconds': s} for m, s in _top(day.modules)],
        })
        for module, seconds in day.modules.items():
            modules[module] += seconds
        for page, seconds in day.pages.items():
            pages[page] += seconds
    return {
        'user': user.pk, 'name': full_name(user), 'username': user.username,
        'total_seconds': sum(d['active_seconds'] for d in days), 'active_days': len(days), 'days': days,
        'modules': [{'module': m, 'seconds': s} for m, s in _top(modules)],
        'pages': [{'page': p, 'seconds': s} for p, s in _top(pages, 30)],
    }


def online(now=None):
    """People with a heartbeat in the last three minutes."""
    now = now or datetime.now()
    rows = UsageDay.objects.filter(date=now.date(), last_seen__gte=now - ONLINE_WITHIN).select_related('user')
    return [{'user': r.user_id, 'name': full_name(r.user), 'last_seen': r.last_seen}
            for r in rows.order_by('-last_seen') if r.user_id not in machine_login_ids()]


# ---- marketing -------------------------------------------------------------------

METRICS = [
    ('leads_added', 'Leads added'),
    ('leads_converted', 'Leads converted'),
    ('deals_added', 'Deals added'),
    ('stage_changes', 'Deal stage changes'),
    ('notes_added', 'Notes added'),
    ('tasks_added', 'Follow-up tasks added'),
    ('files_uploaded', 'Files uploaded'),
    ('quotations_made', 'Quotations made'),
]


def marketing_users():
    department = Department.objects.filter(department_name__iexact='marketing').first()
    if department is None:
        return User.objects.none()
    return department.user.filter(is_active=True).exclude(pk__in=machine_login_ids()).order_by(
        'first_name', 'username')


def _counts(queryset, user_field):
    return {row[user_field]: row['n'] for row in queryset.values(user_field).annotate(n=Count('id'))
            if row[user_field] is not None}


def marketing_activity(date_from, date_to):
    """For each person in the marketing department: their screen time and what they did in
    the CRM and quotations in the range, taken from records the system already keeps."""
    start, end = _bounds(date_from, date_to)
    counts = {
        'leads_added': _counts(Lead.objects.filter(created_at__gte=start, created_at__lt=end), 'owner'),
        'leads_converted': _counts(Lead.objects.filter(converted_at__gte=start, converted_at__lt=end), 'owner'),
        'deals_added': _counts(Deal.objects.filter(created_at__gte=start, created_at__lt=end), 'owner'),
        'stage_changes': _counts(DealStageHistory.objects.filter(changed_at__gte=start, changed_at__lt=end),
                                 'changed_by'),
        'notes_added': _counts(Note.objects.filter(created_at__gte=start, created_at__lt=end), 'created_by'),
        'tasks_added': _counts(DealTask.objects.filter(created_at__gte=start, created_at__lt=end), 'created_by'),
        'files_uploaded': _counts(DealAttachment.objects.filter(uploaded_at__gte=start, uploaded_at__lt=end),
                                  'uploaded_by'),
        'quotations_made': _counts(Quotation.objects.filter(created__gte=start, created__lt=end), 'createdby'),
    }
    time_by_user = {row['user']: row for row in summary(date_from, date_to)}
    result = []
    for user in marketing_users():
        spent = time_by_user.get(user.pk, {})
        entry = {
            'user': user.pk, 'username': user.username, 'name': full_name(user),
            'total_seconds': spent.get('total_seconds', 0), 'active_days': spent.get('active_days', 0),
            'average_seconds': spent.get('average_seconds', 0), 'last_seen': spent.get('last_seen'),
        }
        entry.update({key: counts[key].get(user.pk, 0) for key, _ in METRICS})
        entry['total_actions'] = sum(entry[key] for key, _ in METRICS)
        result.append(entry)
    return result
