"""Minutes of meeting in the old app (server-rendered pages). The same data and rules as the new
app: who sees what comes from querysets/permissions, saving from MeetingSerializer, and finalising,
tasks and "done" from services."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_POST
from rest_framework.exceptions import ValidationError

from . import querysets, richtext, services
from .api_serializers import MeetingSerializer, full_name
from .api_viewsets import XLSX
from .exports import excel_filename, generate_meetings_xlsx
from .filters import MeetingFilter
from .forms import ActionItemFormSet, MeetingForm, OutsideFormSet, kept_rows, user_choices
from .models import MEETING_TYPES, Meeting
from .pdfs import build_minutes_pdf, pdf_filename
from .permissions import can_delete_meeting, can_edit_meeting, can_update_action_status

login_page = login_required(login_url='/login/')

# The quick tabs above the list, each one a filter of the API.
QUICK = [
    ('all', 'All meetings', {}),
    ('drafts', 'Drafts', {'status': 'draft'}),
    ('open', 'With open action items', {'has_open_items': 'true'}),
    ('mine', 'Where I attended', {'mine': 'true'}),
]
ACTION_TABS = [('open', 'Open'), ('overdue', 'Overdue'), ('done', 'Done')]


def _error_messages(error):
    """A serializer/service error (nested dicts and lists) as plain sentences."""
    if isinstance(error, dict):
        return [message for value in error.values() for message in _error_messages(value)]
    if isinstance(error, (list, tuple)):
        return [message for value in error for message in _error_messages(value)]
    return [str(error)]


def _get_meeting(user, pk):
    """Someone else's meeting simply does not exist (404), like in the API."""
    return get_object_or_404(querysets.meetings_for(user), pk=pk)


def _mark_items(items, user):
    """Adds what the templates need to know about each action item."""
    today = timezone.now().date()
    items = list(items)
    for item in items:
        item.owner_name = full_name(item.owner)
        item.overdue = item.status == 'open' and item.due_date < today
        item.can_change = can_update_action_status(user, item)
    return items


# ---- list ---------------------------------------------------------------------------

def _filtered(request):
    """The meetings for the list and the Excel file, filtered by what is in the address bar."""
    data = request.GET.copy()
    quick = data.get('quick') or 'all'
    for key, _label, params in QUICK:
        if key == quick:
            data.update(params)
    meetings = MeetingFilter(data, queryset=querysets.with_counts(querysets.meetings_for(request.user)),
                             request=request).qs
    return querysets.search(meetings, data.get('q')), quick


@login_page
def meeting_list(request):
    meetings, quick = _filtered(request)
    page = Paginator(meetings, 25).get_page(request.GET.get('page'))
    for meeting in page:
        meeting.inside_count = meeting.attendee_count - meeting.external_count
    kept = request.GET.copy()
    kept.pop('page', None)
    filters = {key: request.GET.get(key, '') for key in ('q', 'meeting_type', 'date_from', 'date_to')}
    return render(request, 'meetings/list.html', {
        'page_obj': page, 'quick': quick, 'quick_tabs': [(key, label) for key, label, _ in QUICK],
        'filters': filters, 'meeting_types': MEETING_TYPES, 'query': kept.urlencode(),
        'filtered': quick != 'all' or any(filters.values()),
    })


@login_page
def meeting_excel(request):
    meetings, _quick = _filtered(request)
    response = HttpResponse(content_type=XLSX)
    response['Content-Disposition'] = f'attachment; filename="{excel_filename()}"'
    generate_meetings_xlsx(response, meetings)
    return response


# ---- one meeting ----------------------------------------------------------------------

@login_page
def meeting_detail(request, pk):
    meeting = _get_meeting(request.user, pk)
    attendees = list(meeting.attendees.all())
    items = _mark_items(meeting.action_items.select_related('owner', 'task', 'meeting'), request.user)
    previous = services.previous_open_items(meeting)
    for item in previous:
        item.owner_name = full_name(item.owner)
    return render(request, 'meetings/detail.html', {
        'meeting': meeting,
        'agenda_html': mark_safe(richtext.rich_html(meeting.agenda)),      # cleaned: safe formatting only
        'minutes_html': mark_safe(richtext.rich_html(meeting.minutes)),
        'attendees': attendees,
        'items': items,
        'open_count': sum(1 for item in items if item.status == 'open'),
        'previous_items': previous,
        'created_by_name': full_name(meeting.created_by),
        'finalised_by_name': full_name(meeting.finalised_by),
        'can_edit': can_edit_meeting(request.user, meeting),
        'can_delete': can_delete_meeting(request.user, meeting),
    })


@login_page
def meeting_new(request):
    return _meeting_form(request, None)


@login_page
def meeting_edit(request, pk):
    meeting = _get_meeting(request.user, pk)
    if not can_edit_meeting(request.user, meeting):
        raise PermissionDenied('Only the creator or a staff user can edit this meeting.')
    return _meeting_form(request, meeting)


def _initial(meeting, attendees, items):
    """What the forms show for a saved meeting."""
    if meeting is None:
        return {}, [], []
    fields = {name: getattr(meeting, name) for name in (
        'title', 'meeting_type', 'meeting_date', 'meeting_time', 'location', 'agenda', 'minutes', 'next_meeting_at')}
    fields['attendees'] = [a.user_id for a in attendees if a.user_id]
    outside = [{'name': a.name, 'organisation': a.organisation} for a in attendees if not a.user_id]
    rows = [{'id': i.pk, 'description': i.description, 'owner': i.owner_id, 'due_date': i.due_date,
             'priority': i.priority} for i in items]
    return fields, outside, rows


def _payload(form, outside, rows):
    """The forms' values in the shape the API takes."""
    data = form.cleaned_data

    def iso(value):
        return value.isoformat() if value else None

    attendees = [{'user': pk} for pk in data['attendees']]
    attendees += [{'name': row['name'], 'organisation': row.get('organisation', '')}
                  for row in kept_rows(outside) if row.get('name')]
    items = []
    for row in kept_rows(rows):
        if row['blank']:
            continue
        item = {'description': row['description'], 'owner': row['owner'], 'due_date': iso(row['due_date']),
                'priority': row.get('priority') or 'NORMAL'}
        if row.get('id'):
            item['id'] = row['id']
        items.append(item)
    return {
        'title': data['title'], 'meeting_type': data['meeting_type'], 'meeting_date': iso(data['meeting_date']),
        'meeting_time': iso(data['meeting_time']), 'location': data['location'], 'agenda': data['agenda'],
        'minutes': data['minutes'], 'next_meeting_at': iso(data['next_meeting_at']),
        'attendees': attendees, 'action_items': items,
    }


def _save(request, meeting, payload):
    """(meeting, []) once saved, or (None, [what is wrong])."""
    serializer = MeetingSerializer(meeting, data=payload, context={'request': request})
    try:
        serializer.is_valid(raise_exception=True)
        return serializer.save(), []
    except ValidationError as error:
        return None, _error_messages(error.detail)


def _after_save(request, meeting, was_new):
    """Finalise if that button was pressed; say what happened; go to the meeting."""
    if request.POST.get('finalise') == '1' and not meeting.is_final:
        try:
            services.finalise(Meeting.objects.get(pk=meeting.pk), request.user)
        except ValidationError as error:
            # saved, but finalising was refused: keep the draft and say why
            messages.warning(request, f'{meeting.number} was saved as a draft. '
                                      + ' '.join(_error_messages(error.detail)))
            return redirect('meetings:edit', pk=meeting.pk)
        messages.success(request, f'{meeting.number} finalised.')
    elif was_new:
        messages.success(request, f'{meeting.number} saved as a draft.')
    else:
        messages.success(request, 'Changes saved.')
    return redirect('meetings:detail', pk=meeting.pk)


def _meeting_form(request, meeting):
    attendees = list(meeting.attendees.all()) if meeting else []
    items = list(meeting.action_items.select_related('owner', 'task', 'meeting')) if meeting else []
    users = user_choices(also=[a.user_id for a in attendees if a.user_id] + [i.owner_id for i in items])
    fields, outside_initial, item_initial = _initial(meeting, attendees, items)

    data = request.POST if request.method == 'POST' else None
    form = MeetingForm(data, initial=fields, users=users)
    outside = OutsideFormSet(data, initial=outside_initial, prefix='outside')
    rows = ActionItemFormSet(data, initial=item_initial, prefix='items', form_kwargs={'users': users})
    problems = []

    if data is not None:
        valid = [form.is_valid(), outside.is_valid(), rows.is_valid()]       # all three, so every error shows
        if all(valid):
            was_new = meeting is None
            target = None if was_new else Meeting.objects.get(pk=meeting.pk)
            saved, problems = _save(request, target, _payload(form, outside, rows))
            if saved is not None:
                return _after_save(request, saved, was_new)

    # An item with a task (or done) is history: it can be changed here but not removed.
    history = {str(i.pk): i for i in items if i.task_id or i.is_done}
    for row in rows.forms:
        item = history.get(str(row['id'].value() or ''))
        row.locked = item is not None
        row.done = item is not None and item.status == 'done'

    previous = services.previous_open_items(meeting) if meeting else []
    for item in previous:
        item.owner_name = full_name(item.owner)
    return render(request, 'meetings/form.html', {
        'meeting': meeting, 'form': form, 'outside': outside, 'rows': rows, 'problems': problems,
        # what the editors start with; cleaned even when it is only being shown again after an error
        'agenda_html': richtext.rich_html(form['agenda'].value() or ''),
        'minutes_html': richtext.rich_html(form['minutes'].value() or ''),
        'previous_items': previous,
        'cancel_url': reverse('meetings:detail', args=[meeting.pk]) if meeting else reverse('meetings:list'),
    })


@login_page
@require_POST
def meeting_finalise(request, pk):
    meeting = _get_meeting(request.user, pk)
    if not can_edit_meeting(request.user, meeting):
        raise PermissionDenied('Only the creator or a staff user can finalise this meeting.')
    try:
        services.finalise(Meeting.objects.get(pk=meeting.pk), request.user)
        messages.success(request, f'{meeting.number} finalised.')
    except ValidationError as error:
        messages.error(request, ' '.join(_error_messages(error.detail)))
    return redirect('meetings:detail', pk=meeting.pk)


@login_page
@require_POST
def meeting_delete(request, pk):
    meeting = _get_meeting(request.user, pk)
    if not can_delete_meeting(request.user, meeting):
        raise PermissionDenied('Only a staff user can delete a finalised meeting.')
    number = meeting.number
    Meeting.objects.get(pk=meeting.pk).delete()
    messages.success(request, f'{number} deleted.')
    return redirect('meetings:list')


@login_page
def meeting_pdf(request, pk):
    meeting = _get_meeting(request.user, pk)
    response = HttpResponse(build_minutes_pdf(meeting), content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{pdf_filename(meeting)}"'
    return response


# ---- action items ----------------------------------------------------------------------

@login_page
def action_item_list(request):
    tab = request.GET.get('tab')
    if tab not in dict(ACTION_TABS):
        tab = 'open'
    only_mine = request.GET.get('who') != 'all'
    items = querysets.action_items(
        request.user, owner='me' if only_mine else None,
        status=None if tab == 'overdue' else tab, overdue=tab == 'overdue')
    page = Paginator(items.select_related('meeting__created_by'), 100).get_page(request.GET.get('page'))
    page.object_list = _mark_items(page.object_list, request.user)
    return render(request, 'meetings/action_items.html', {
        'page_obj': page, 'tab': tab, 'tabs': ACTION_TABS, 'only_mine': only_mine,
    })


def _change_item(request, pk, change, done_message):
    item = get_object_or_404(querysets.action_items(request.user), pk=pk)
    if not can_update_action_status(request.user, item):
        raise PermissionDenied('Only the owner, the meeting creator or a staff user can do this.')
    change(item, request.user)
    messages.success(request, done_message)
    back = request.POST.get('next', '')
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()},
                                           require_https=request.is_secure()):
        back = reverse('meetings:detail', args=[item.meeting_id])
    return redirect(back)


@login_page
@require_POST
def action_item_done(request, pk):
    return _change_item(request, pk, services.mark_done, 'Action item marked done.')


@login_page
@require_POST
def action_item_reopen(request, pk):
    return _change_item(request, pk, services.reopen, 'Action item reopened.')
