"""Which meetings and action items a user gets: shared by the API (new app) and the pages (old app),
so both follow the same rules."""
import re

from django.db.models import Count, F, Func, Q, TextField, Value
from django.utils import timezone

from .filters import OPEN_ITEM
from .models import ActionItem, Meeting
from .permissions import visible_meetings

SEARCH_FIELDS = ['number', 'title', 'agenda_text', 'minutes_text', 'location', 'attendees__name']
DONE = Q(is_done=True) | Q(task__is_closed=True)


def _without_tags(field):
    """The agenda/minutes with their HTML tags removed, so a search for "li" or
    "div" does not match every meeting."""
    return Func(F(field), Value('<[^>]*>'), Value(' '), Value('g'), function='regexp_replace',
                output_field=TextField())


def meetings_for(user):
    """The meetings this user may see, with the searchable text of the agenda and minutes."""
    qs = Meeting.objects.select_related('created_by', 'finalised_by')
    qs = visible_meetings(user, qs)
    return qs.annotate(agenda_text=_without_tags('agenda'), minutes_text=_without_tags('minutes'))


def with_counts(qs):
    """The per-meeting numbers a list row shows, newest meeting first."""
    return qs.annotate(
        attendee_count=Count('attendees', distinct=True),
        external_count=Count('attendees', filter=Q(attendees__user__isnull=True), distinct=True),
        total_items=Count('action_items', distinct=True),
        open_items=Count('action_items', filter=OPEN_ITEM, distinct=True),
    # Counting makes Django drop the model's default ordering, so say it here: newest first.
    ).order_by('-meeting_date', '-id')


def search(qs, text):
    """Every word must be somewhere in the meeting (the same rule as the API's ?search=)."""
    for word in (w for w in re.split(r'[ ,]+', (text or '').strip()) if w):
        anywhere = Q()
        for field in SEARCH_FIELDS:
            anywhere |= Q(**{f'{field}__icontains': word})
        found = Meeting.objects.annotate(
            agenda_text=_without_tags('agenda'), minutes_text=_without_tags('minutes')).filter(anywhere)
        qs = qs.filter(pk__in=found.values('pk'))
    return qs


def action_items(user, owner=None, meeting=None, status=None, overdue=False):
    """Action items of the meetings the user can see, soonest due first.
    owner: 'me' or a user id; status: 'open' or 'done'."""
    visible = visible_meetings(user, Meeting.objects.all()).values('pk')
    qs = ActionItem.objects.filter(meeting__in=visible).select_related('meeting', 'owner', 'task')
    if owner == 'me':
        qs = qs.filter(owner=user)
    elif owner and str(owner).isdigit():
        qs = qs.filter(owner_id=int(owner))
    if meeting and str(meeting).isdigit():
        qs = qs.filter(meeting_id=int(meeting))
    if status == 'open':
        qs = qs.exclude(DONE)
    elif status == 'done':
        qs = qs.filter(DONE)
    if overdue:
        qs = qs.exclude(DONE).filter(due_date__lt=timezone.now().date())
    return qs.order_by('due_date', 'id')
