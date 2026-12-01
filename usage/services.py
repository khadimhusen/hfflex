"""Recording screen time: who is tracked, and how a heartbeat from the browser is credited."""
from datetime import datetime

from django.contrib.auth.models import User
from django.db import transaction

from employee.models import Department
from itemmaster.models import Machine

from .models import UsageDay

MAX_BEAT_SECONDS = 120        # the most one heartbeat may add
FIRST_BEAT_CREDIT = 60        # the most the first heartbeat of a day may add
SLACK_SECONDS = 10            # a heartbeat may claim this much more than the time since the last one
MAX_ITEMS = 12                # pages reported in one heartbeat
# People who happen to be linked to a machine but are not a shared machine login.
PEOPLE_DEPARTMENTS = ('manager', 'shiftsupervisor', 'directors')


def machine_login_ids():
    """Users that are a machine's own login (PRINT-1, SLIT-2 ...): linked to a machine, and not
    a superuser or someone in a manager, supervisor or director role. Nobody is "at the screen"
    for a shared machine login, so they are left out of screen time."""
    linked = set(Machine.objects.exclude(user=None).values_list('user_id', flat=True))
    people = set(User.objects.filter(is_superuser=True).values_list('id', flat=True))
    for name in PEOPLE_DEPARTMENTS:
        department = Department.objects.filter(department_name__iexact=name).first()
        if department:
            people |= set(department.user.values_list('id', flat=True))
    return linked - people


def is_tracked(user):
    """Cheap for one person (this runs on every page load): most users are not linked to a machine,
    which is a single query."""
    if not (user and user.is_authenticated):
        return False
    if not Machine.objects.filter(user=user).exists():
        return True
    if user.is_superuser:
        return True
    names = {n.lower() for n in Department.objects.filter(user=user).values_list('department_name', flat=True)}
    return bool(names & set(PEOPLE_DEPARTMENTS))


def clean_items(items):
    """The heartbeat's list of {page, module, seconds}: bad entries are dropped, not fatal."""
    clean = []
    for item in (items or [])[:MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        try:
            seconds = int(item.get('seconds', 0))
        except (TypeError, ValueError):
            continue
        if seconds <= 0:
            continue
        clean.append({
            'page': str(item.get('page') or 'other')[:120],
            'module': str(item.get('module') or 'Other')[:40],
            'seconds': min(seconds, MAX_BEAT_SECONDS),
        })
    return clean


@transaction.atomic
def record_beat(user, items, now=None):
    """Add the active seconds a browser reports. Returns {'tracked': bool, 'credited': seconds}.

    What is credited is capped by the real time since this person's last heartbeat, so a second
    open tab, a retry, or a forged number cannot add more time than has actually passed."""
    if not is_tracked(user):
        return {'tracked': False, 'credited': 0}
    items = clean_items(items)
    reported = sum(i['seconds'] for i in items)
    if not reported:
        return {'tracked': True, 'credited': 0}
    now = (now or datetime.now()).replace(microsecond=0)
    row, created = UsageDay.objects.select_for_update().get_or_create(
        user=user, date=now.date(), defaults={'first_seen': now, 'last_seen': now})
    if created:
        cap = FIRST_BEAT_CREDIT
    else:
        elapsed = max(0, (now - row.last_seen).total_seconds())
        cap = min(MAX_BEAT_SECONDS, elapsed + SLACK_SECONDS)
    credited_total = int(min(reported, cap))
    if credited_total <= 0:
        return {'tracked': True, 'credited': 0}
    factor = credited_total / reported
    credited = 0
    for item in items:
        seconds = int(round(item['seconds'] * factor))
        if not seconds:
            continue
        credited += seconds
        row.modules[item['module']] = row.modules.get(item['module'], 0) + seconds
        row.pages[item['page']] = row.pages.get(item['page'], 0) + seconds
    row.active_seconds += credited
    row.last_seen = now
    row.save()
    return {'tracked': True, 'credited': credited}
