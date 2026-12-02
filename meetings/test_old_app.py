"""Minutes of meeting in the old app (server-rendered pages)."""
from html.parser import HTMLParser
from io import BytesIO

from django.test import Client
from openpyxl import load_workbook

from meetings.models import ActionItem, Meeting
from meetings.richtext import rich_html
from meetings.test_meetings import DAY, MeetingBase
from task.models import Task

LATER = '2099-03-05'                # due dates in the future: an overdue task would lock its owner out


class _FormReader(HTMLParser):
    """What a browser would send for form#meetingForm if nothing were touched."""

    def __init__(self):
        super().__init__()
        self.data, self.inside, self.template = [], False, 0
        self.select = self.textarea = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'template':
            self.template += 1
        if tag == 'form' and a.get('id') == 'meetingForm':
            self.inside = True
        if not self.inside or self.template:
            return
        if tag == 'input' and a.get('name'):
            if a.get('type') in ('checkbox', 'radio'):
                if 'checked' in a:
                    self.data.append((a['name'], a.get('value', 'on')))
            else:
                self.data.append((a['name'], a.get('value') or ''))
        elif tag == 'select' and a.get('name'):
            self.select = [a['name'], None, None]                  # name, first option, selected option
        elif tag == 'option' and self.select:
            if self.select[1] is None:
                self.select[1] = a.get('value', '')
            if 'selected' in a:
                self.select[2] = a.get('value', '')
        elif tag == 'textarea':
            self.textarea = [a['name'], '']

    def handle_data(self, data):
        if self.textarea:
            self.textarea[1] += data

    def handle_endtag(self, tag):
        if tag == 'template':
            self.template -= 1
        elif tag == 'form':
            self.inside = False
        elif tag == 'select' and self.select:
            name, first, selected = self.select
            self.data.append((name, first if selected is None else selected))
            self.select = None
        elif tag == 'textarea' and self.textarea:
            name, value = self.textarea
            self.data.append((name, value[1:] if value.startswith(chr(10)) else value))
            self.textarea = None

    @classmethod
    def read(cls, html):
        reader = cls()
        reader.feed(html)
        data = {}
        for name, value in reader.data:
            data.setdefault(name, []).append(value)
        return data


class OldAppBase(MeetingBase):
    def setUp(self):
        super().setUp()
        self.web = Client()
        self.sign_in(self.creator)

    def sign_in(self, user):
        self.web = Client()
        self.web.force_login(user)

    def post_data(self, outside=(), items=(), finalise='0', **extra):
        data = {
            'title': 'Old app review', 'meeting_type': 'Production', 'meeting_date': DAY.isoformat(),
            'meeting_time': '11:00', 'location': 'Conference room', 'agenda': '<ol><li>Pending jobs</li></ol>',
            'minutes': '<div>Only jobs with <b>cylinders</b> ready. <font size="5">Big</font></div>',
            'next_meeting_at': '', 'attendees': [str(self.attendee.pk)], 'finalise': finalise,
            'outside-TOTAL_FORMS': len(outside), 'outside-INITIAL_FORMS': 0,
            'items-TOTAL_FORMS': len(items), 'items-INITIAL_FORMS': 0,
        }
        for prefix, rows in (('outside', outside), ('items', items)):
            for index, row in enumerate(rows):
                data.update({f'{prefix}-{index}-{key}': value for key, value in row.items()})
        data.update(extra)
        return data

    def item(self, **extra):
        row = {'description': 'Confirm film delivery', 'owner': str(self.owner.pk), 'due_date': LATER,
               'priority': 'HIGH'}
        row.update(extra)
        return row

    def make(self, **extra):
        extra.setdefault('items', [self.item()])
        response = self.web.post('/meetings/new/', self.post_data(**extra))
        self.assertEqual(response.status_code, 302, response.content.decode()[-4000:])
        return Meeting.objects.get(title=extra.get('title', 'Old app review'))

    def edit_data(self, meeting):
        response = self.web.get(f'/meetings/{meeting.pk}/edit/')
        self.assertEqual(response.status_code, 200)
        return _FormReader.read(response.content.decode())


class AccessTests(OldAppBase):
    def test_every_page_needs_a_login(self):
        meeting = self.make()
        anonymous = Client()
        for url in ('/meetings/', '/meetings/new/', '/meetings/actions/', '/meetings/excel/',
                    f'/meetings/{meeting.pk}/', f'/meetings/{meeting.pk}/edit/', f'/meetings/{meeting.pk}/pdf/'):
            response = anonymous.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn('/login/', response['Location'], url)

    def test_everybody_gets_a_meetings_menu_in_the_sidebar(self):
        self.sign_in(self.stranger)
        html = self.web.get('/meetings/').content.decode()
        sidebar = html[html.index('class="sidebar'):]
        self.assertIn('id="sidebarMeetingsLink"', sidebar)
        self.assertIn('href="/meetings/actions/"', sidebar)

    def test_someone_elses_meeting_does_not_exist(self):
        meeting = self.make()
        self.sign_in(self.stranger)
        self.assertNotIn(meeting.number, self.web.get('/meetings/').content.decode())
        for url in (f'/meetings/{meeting.pk}/', f'/meetings/{meeting.pk}/edit/', f'/meetings/{meeting.pk}/pdf/'):
            self.assertEqual(self.web.get(url).status_code, 404, url)
        self.assertEqual(self.web.post(f'/meetings/{meeting.pk}/delete/').status_code, 404)

    def test_an_attendee_reads_but_cannot_change(self):
        meeting = self.make()
        self.sign_in(self.attendee)
        html = self.web.get(f'/meetings/{meeting.pk}/').content.decode()
        self.assertIn('<b>cylinders</b>', html)
        self.assertNotIn(f'/meetings/{meeting.pk}/edit/', html)
        self.assertEqual(self.web.get(f'/meetings/{meeting.pk}/edit/').status_code, 403)
        for action in ('finalise', 'delete'):
            self.assertEqual(self.web.post(f'/meetings/{meeting.pk}/{action}/').status_code, 403, action)
        self.assertTrue(Meeting.objects.filter(pk=meeting.pk, status='draft').exists())

    def test_changes_are_not_made_by_just_visiting_a_link(self):
        meeting = self.make()
        item = meeting.action_items.get()
        for url in (f'/meetings/{meeting.pk}/finalise/', f'/meetings/{meeting.pk}/delete/',
                    f'/meetings/actions/{item.pk}/done/', f'/meetings/actions/{item.pk}/reopen/'):
            self.assertEqual(self.web.get(url).status_code, 405, url)


class FormTests(OldAppBase):
    def test_the_blank_form_opens(self):
        html = self.web.get('/meetings/new/').content.decode()
        for part in ('id="meetingForm"', 'data-field="agenda"', 'data-field="minutes"', 'id="items-template"',
                     'items-__prefix__-description', 'outside-__prefix__-name'):
            self.assertIn(part, html)

    def test_saving_a_draft(self):
        meeting = self.make(outside=[{'name': 'Rahul', 'organisation': 'Sahara Agro'}, {'name': '', 'organisation': ''}],
                            items=[self.item(), {'description': '', 'owner': '', 'due_date': '', 'priority': 'NORMAL'}])
        self.assertEqual(meeting.status, 'draft')
        self.assertEqual(meeting.created_by, self.creator)
        self.assertEqual([a.name for a in meeting.attendees.all()], ['Mmattendee', 'Rahul'])
        self.assertEqual(meeting.minutes, '<div>Only jobs with <b>cylinders</b> ready. <font size="5">Big</font></div>')
        self.assertEqual(meeting.action_items.count(), 1)                       # the untouched row is dropped
        self.assertFalse(Task.objects.filter(taskname__startswith=meeting.number).exists())

    def test_save_and_finalise_makes_the_tasks(self):
        meeting = self.make(finalise='1')
        self.assertEqual(meeting.status, 'final')
        task = meeting.action_items.get().task
        self.assertEqual(task.task_alloted_to, self.owner)

    def test_finalising_without_minutes_keeps_the_draft_and_says_why(self):
        response = self.web.post('/meetings/new/', self.post_data(minutes='', finalise='1'), follow=True)
        meeting = Meeting.objects.get(title='Old app review')
        self.assertEqual(meeting.status, 'draft')
        self.assertEqual(response.redirect_chain[-1][0], f'/meetings/{meeting.pk}/edit/')
        self.assertIn('Write the minutes before finalising', response.content.decode())

    def test_mistakes_are_shown_and_nothing_typed_is_lost_or_run(self):
        response = self.web.post('/meetings/new/', self.post_data(
            title='', minutes='<div>kept <b>text</b></div><script>alert(1)</script><img src=x onerror=alert(2)>',
            items=[self.item(owner='', due_date='')]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for part in ('Choose who owns it.', 'Set a due date.', 'This field is required.', 'Confirm film delivery',
                     '&lt;div&gt;kept &lt;b&gt;text&lt;/b&gt;&lt;/div&gt;'):
            self.assertIn(part, html)
        self.assertNotIn('alert(1)', html)
        self.assertNotIn('onerror', html)
        self.assertFalse(Meeting.objects.filter(minutes__contains='kept').exists())

    def test_stored_text_is_cleaned_when_shown(self):
        meeting = self.make()
        Meeting.objects.filter(pk=meeting.pk).update(minutes='<div onclick="x()">hi<script>bad()</script></div>')
        for url in (f'/meetings/{meeting.pk}/', f'/meetings/{meeting.pk}/edit/'):
            html = self.web.get(url).content.decode()
            self.assertNotIn('bad()', html, url)
            self.assertNotIn('x()', html, url)

    def test_saving_the_edit_page_untouched_changes_nothing(self):
        meeting = self.make(outside=[{'name': 'Rahul', 'organisation': 'Sahara Agro'}], finalise='1',
                            next_meeting_at='2099-04-01T10:30')

        def snapshot():
            m = Meeting.objects.get(pk=meeting.pk)
            return (m.title, m.meeting_type, m.meeting_date, m.meeting_time, m.location, m.agenda, m.minutes,
                    m.next_meeting_at, m.status,
                    [(a.user_id, a.name, a.organisation) for a in m.attendees.all()],
                    list(m.action_items.values_list('id', 'description', 'owner', 'due_date', 'priority', 'task')))

        before = snapshot()
        response = self.web.post(f'/meetings/{meeting.pk}/edit/', self.edit_data(meeting))
        self.assertEqual(response.status_code, 302, response.content.decode()[-4000:])
        self.assertEqual(snapshot(), before)

    def test_editing_changes_a_final_meeting_and_its_task(self):
        meeting = self.make(finalise='1')
        data = self.edit_data(meeting)
        data['title'] = 'Renamed'
        data['items-0-description'] = 'Chase the film supplier'
        data['items-TOTAL_FORMS'] = '2'
        data.update({f'items-1-{key}': value for key, value in self.item(description='Second').items()})
        self.assertEqual(self.web.post(f'/meetings/{meeting.pk}/edit/', data).status_code, 302)
        first, second = ActionItem.objects.filter(meeting=meeting)
        self.assertIn('Chase the film supplier', first.task.taskname)
        self.assertIsNotNone(second.task)                                      # a new item gets its task at once

    def test_an_item_with_a_task_cannot_be_removed(self):
        meeting = self.make(finalise='1')
        html = self.web.get(f'/meetings/{meeting.pk}/edit/').content.decode()
        self.assertIn('It already has a task.', html)
        data = self.edit_data(meeting)
        data['items-0-DELETE'] = 'on'
        data['title'] = 'Should not be saved'
        response = self.web.post(f'/meetings/{meeting.pk}/edit/', data)
        self.assertEqual(response.status_code, 200)
        self.assertIn('already has a task', response.content.decode())
        meeting.refresh_from_db()
        self.assertEqual((meeting.title, meeting.action_items.count()), ('Old app review', 1))

    def test_a_draft_item_can_be_removed(self):
        meeting = self.make()
        data = self.edit_data(meeting)
        data['items-0-DELETE'] = 'on'
        self.assertEqual(self.web.post(f'/meetings/{meeting.pk}/edit/', data).status_code, 302)
        self.assertEqual(meeting.action_items.count(), 0)


class ListAndActionTests(OldAppBase):
    def test_search_and_quick_tabs(self):
        self.make()
        final = self.make(title='Finished one', finalise='1', minutes='<div>zebracrossing</div>')

        def listed(query):
            html = self.web.get(f'/meetings/{query}').content.decode()
            return [title for title in ('Old app review', 'Finished one') if title in html]

        self.assertEqual(listed(''), ['Old app review', 'Finished one'])
        self.assertEqual(listed('?q=zebracrossing'), ['Finished one'])
        self.assertEqual(listed('?q=div'), [])                                  # tags are not searched
        self.assertEqual(listed('?quick=drafts'), ['Old app review'])
        self.assertEqual(listed(f'?meeting_type=Board'), [])
        self.assertEqual(listed('?date_from=2001-03-02'), [])
        sheet = load_workbook(BytesIO(self.web.get('/meetings/excel/?q=zebracrossing').content)).active
        self.assertEqual([row[0] for row in sheet.iter_rows(min_row=5, values_only=True)], [final.number])

    def test_pdf(self):
        meeting = self.make()
        response = self.web.get(f'/meetings/{meeting.pk}/pdf/')
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))

    def test_mark_done_and_reopen(self):
        meeting = self.make(finalise='1')
        item = meeting.action_items.get()
        self.sign_in(self.owner)
        self.assertIn('Confirm film delivery', self.web.get('/meetings/actions/').content.decode())
        response = self.web.post(f'/meetings/actions/{item.pk}/done/', {'next': '/meetings/actions/?tab=open'})
        self.assertEqual(response['Location'], '/meetings/actions/?tab=open')
        item.refresh_from_db()
        self.assertEqual(item.status, 'done')
        self.assertTrue(item.task.is_closed)
        self.assertIn('Confirm film delivery', self.web.get('/meetings/actions/?tab=done').content.decode())
        response = self.web.post(f'/meetings/actions/{item.pk}/reopen/', {'next': 'https://elsewhere.example/'})
        self.assertEqual(response['Location'], f'/meetings/{meeting.pk}/')       # never sent off the site
        item.refresh_from_db()
        self.assertEqual(item.status, 'open')

    def test_a_stranger_cannot_touch_an_action_item(self):
        item = self.make(finalise='1').action_items.get()
        self.sign_in(self.stranger)
        self.assertEqual(self.web.post(f'/meetings/actions/{item.pk}/done/').status_code, 404)
        self.sign_in(self.attendee)                                              # sees it, but it is not theirs
        self.assertEqual(self.web.post(f'/meetings/actions/{item.pk}/done/').status_code, 403)

    def test_delete(self):
        meeting = self.make(finalise='1')
        self.assertEqual(self.web.post(f'/meetings/{meeting.pk}/delete/').status_code, 403)   # final: staff only
        self.sign_in(self.staff)
        self.assertEqual(self.web.post(f'/meetings/{meeting.pk}/delete/').status_code, 302)
        self.assertFalse(Meeting.objects.filter(pk=meeting.pk).exists())


class EditorTextTests(MeetingBase):
    def test_a_single_typed_line_is_not_escaped_twice(self):
        # what an editor holds after typing one line with & and a double space: no tags, only entities
        once = rich_html('R&amp;D&nbsp; plan &lt;draft&gt;')
        self.assertNotIn('&amp;amp;', once)
        self.assertNotIn('&amp;nbsp;', once)
        self.assertIn('R&amp;D', once)
        self.assertIn('&lt;draft&gt;', once)
        self.assertEqual(rich_html(once).count('&amp;'), once.count('&amp;'))

    def test_old_plain_text_is_still_escaped(self):
        self.assertEqual(rich_html('R&D < plan'), '<div>R&amp;D &lt; plan</div>')
