"""Worker attendance in the old app (server-rendered pages)."""
import datetime
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from attendance import etimeoffice, services
from attendance.models import AttendanceDay, PunchLog, ShiftAssignment
from employee.models import Department, Worker

D = datetime.date(2001, 3, 5)           # a Monday
BASE = '/attendance/'


def at(day, hour, minute=0):
    return datetime.datetime.combine(day, datetime.time(hour, minute))


class OldBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('oldstaff', 'a@example.com', 'x', is_staff=True)
        cls.plain = User.objects.create_user('oldplain', 'b@example.com', 'x')
        cls.hr = User.objects.create_user('oldhr', 'c@example.com', 'x')
        department = Department.objects.filter(department_name__iexact='hr').first() \
            or Department.objects.create(department_name='hr')
        department.user.add(cls.hr)
        cls.worker = Worker.objects.create(worker_name='OLD WORKER', emp_code='5801',
                                           date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.client = Client()
        self.client.force_login(self.staff)

    def punch(self, *times, day=D):
        services.record_punches([{'emp_code': '5801', 'punched_at': at(day, *t)} for t in times])

    def day(self, day=D):
        return AttendanceDay.objects.get(worker=self.worker, date=day)

    def get(self, path, **params):
        reply = self.client.get(BASE + path, params)
        self.assertEqual(reply.status_code, 200, (path, reply.status_code))
        return reply.content.decode()


class AccessTests(OldBase):
    PAGES = ['', 'person/', 'month/', 'month/excel/', 'shifts/', 'shifts/give/', 'punches/', 'punches/new/',
             'punches/import/', 'punches/fetch/', 'punches/unknown/']

    def test_signed_out_people_are_sent_to_log_in(self):
        for page in self.PAGES:
            reply = Client().get(BASE + page)
            self.assertEqual(reply.status_code, 302, page)
            self.assertIn('/login/', reply['Location'], page)

    def test_only_hr_gets_in(self):
        self.client.force_login(self.plain)
        for page in self.PAGES:
            self.assertEqual(self.client.get(BASE + page).status_code, 403, page)
        reply = self.client.post(BASE + f'day/{self.worker.pk}/2001-03-05/mark/', {'status': 'leave'})
        self.assertEqual(reply.status_code, 403)
        self.assertFalse(AttendanceDay.objects.filter(worker=self.worker).exists())

    def test_the_hr_department_gets_in(self):
        self.client.force_login(self.hr)
        for page in self.PAGES:
            self.assertEqual(self.client.get(BASE + page).status_code, 200, page)

    def test_the_sidebar_shows_attendance_to_hr_only(self):
        self.assertIn('sidebarAttendanceLink', self.get(''))
        self.client.force_login(self.plain)
        self.assertNotIn('sidebarAttendanceLink', self.client.get('/meetings/').content.decode())

    def test_changes_need_a_post(self):
        for path in ('mark-absent/', 'punches/relink/', 'person/shift/'):
            self.assertEqual(self.client.get(BASE + path).status_code, 405, path)


class DailyTests(OldBase):
    def test_the_day_lists_the_worker_with_their_times(self):
        self.punch((8, 0), (17, 30))
        html = self.get('', date='2001-03-05', q='OLD WORKER')
        for text in ('OLD WORKER', '08:00', '17:30', 'Present', 'Monday, 05/03/2001'):
            self.assertIn(text, html)

    def test_a_review_day_has_the_add_punch_button(self):
        self.punch((8, 0))
        html = self.get('', date='2001-03-05', q='OLD WORKER')
        self.assertIn(f'punches/new/?worker={self.worker.pk}&amp;date=2001-03-05', html)

    def test_marking_keeps_the_times_and_a_day_off_drops_them(self):
        self.punch((8, 0), (17, 30))
        url = BASE + f'day/{self.worker.pk}/2001-03-05/mark/'
        self.client.post(url, {'status': 'half'})
        self.assertEqual((self.day().status, self.day().in_time, self.day().is_manual), ('half', at(D, 8), True))
        self.client.post(url, {'status': 'leave'})
        self.assertEqual((self.day().status, self.day().in_time), ('leave', None))

    def test_marking_the_rest_absent(self):
        self.client.post(BASE + 'mark-absent/', {'date': '2001-03-05'})
        self.assertEqual(self.day().status, AttendanceDay.ABSENT)

    def test_a_future_day_cannot_be_marked_absent(self):
        later = datetime.date.today() + datetime.timedelta(days=5)
        self.client.post(BASE + 'mark-absent/', {'date': later.isoformat()})
        self.assertFalse(AttendanceDay.objects.filter(date=later).exists())

    def test_next_must_stay_on_this_site(self):
        reply = self.client.post(BASE + f'day/{self.worker.pk}/2001-03-05/mark/',
                                 {'status': 'leave', 'next': 'https://evil.example.com/'})
        self.assertTrue(reply['Location'].startswith(BASE))


class DayFormTests(OldBase):
    def url(self, tail=''):
        return BASE + f'day/{self.worker.pk}/2001-03-05/{tail}'

    def test_saving_a_day_by_hand(self):
        reply = self.client.post(self.url(), {'status': 'present', 'shift': 'General', 'in_time': '2001-03-05T09:00',
                                              'out_time': '2001-03-05T19:00', 'remarks': 'site visit'})
        self.assertEqual(reply.status_code, 302)
        row = self.day()
        self.assertEqual((row.shift, row.overtime_minutes, row.remarks, row.is_manual), ('General', 60, 'site visit', True))

    def test_a_backwards_time_is_explained_and_not_saved(self):
        reply = self.client.post(self.url(), {'status': 'present', 'in_time': '2001-03-05T19:00',
                                              'out_time': '2001-03-05T09:00'})
        self.assertIn('out time must be after', reply.content.decode())
        self.assertFalse(AttendanceDay.objects.filter(worker=self.worker).exists())

    def test_use_punches_again(self):
        self.punch((8, 0), (17, 30))
        services.set_day(self.worker, D, 'leave', self.staff)
        self.client.post(self.url('clear/'))
        self.assertEqual((self.day().status, self.day().is_manual), ('present', False))

    def test_a_bad_date_is_not_found(self):
        self.assertEqual(self.client.get(BASE + f'day/{self.worker.pk}/soon/').status_code, 404)


class PunchFormTests(OldBase):
    def test_person_and_date_are_filled_and_the_time_is_blank_and_required(self):
        html = self.get('punches/new/', worker=self.worker.pk, date='2001-03-05')
        self.assertIn(f'value="{self.worker.pk}" selected', html)
        self.assertIn('value="2001-03-05"', html)
        reply = self.client.post(BASE + 'punches/new/', {'worker': self.worker.pk, 'date': '2001-03-05', 'time': ''})
        self.assertIn('This field is required', reply.content.decode())
        self.assertFalse(PunchLog.objects.filter(worker=self.worker).exists())

    def test_adding_a_punch_works_the_day_out_again(self):
        self.punch((8, 0))
        reply = self.client.post(BASE + 'punches/new/', {'worker': self.worker.pk, 'date': '2001-03-05',
                                                         'time': '17:30', 'note': 'forgot'})
        self.assertEqual(reply.status_code, 302)
        self.assertEqual((self.day().status, self.day().out_time), ('present', at(D, 17, 30)))

    def test_the_same_punch_twice_is_refused(self):
        self.punch((8, 0))
        reply = self.client.post(BASE + 'punches/new/', {'worker': self.worker.pk, 'date': '2001-03-05', 'time': '08:00'})
        self.assertIn('already recorded', reply.content.decode())


class PersonTests(OldBase):
    def test_the_columns_in_the_asked_order(self):
        self.punch((8, 0), (12, 30), (13, 15), (17, 30))
        html = self.get('person/', worker=self.worker.pk, month='2001-03')
        start = html.index('<thead class="thead-dark">')
        head = html[start:html.index('</thead>', start)]
        names = ['Date', 'Day', 'Status', 'Shift', 'In', 'Break On', 'Break Off', 'Break Time', 'Out', 'Work Hours', 'OT',
                 'Punch Count', 'Remark']
        places = [head.index(f'>{name}</th>') for name in names]
        self.assertEqual(places, sorted(places))
        for text in ('12:30', '13:15', '0:45', '8:45'):
            self.assertIn(text, html)

    def test_the_status_filter_and_the_log_tab(self):
        self.punch((8, 0), (17, 30))
        only = self.get('person/', worker=self.worker.pk, month='2001-03', show='absent')
        self.assertIn('No days match', only)
        log = self.get('person/', worker=self.worker.pk, month='2001-03', tab='log')
        self.assertIn('Entered by hand', log)

    def test_choosing_the_usual_shift(self):
        self.client.post(BASE + 'person/shift/', {'worker': self.worker.pk, 'shift': '2nd'})
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.default_shift, '2nd')
        self.client.post(BASE + 'person/shift/', {'worker': self.worker.pk, 'shift': 'Graveyard'})
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.default_shift, '2nd')

    def test_a_nonsense_address_still_shows_the_page(self):
        self.assertIn('Choose a worker', self.get('person/', worker='abc', month='soon'))


class MonthTests(OldBase):
    def test_the_grid_and_the_excel_file(self):
        self.punch((8, 0), (17, 30))
        html = self.get('month/', month='2001-03', q='OLD WORKER')
        for text in ('March 2001', 'OLD WORKER', 's-present', 'Logs (2): 08:00, 17:30'):
            self.assertIn(text, html)
        reply = self.client.get(BASE + 'month/excel/', {'month': '2001-03'})
        self.assertEqual(reply.status_code, 200)
        self.assertIn('attachment', reply['Content-Disposition'])


class ShiftPageTests(OldBase):
    def give(self, first='2001-03-05', last='2001-03-11', shift='2nd', **extra):
        return self.client.post(BASE + 'shifts/give/', {'workers': [self.worker.pk], 'from_date': first,
                                                        'to_date': last, 'shift': shift, **extra})

    def spans(self):
        return [(e.from_date.day, e.to_date.day, e.shift) for e in
                ShiftAssignment.objects.filter(worker=self.worker).order_by('from_date')]

    def test_a_shift_with_no_overlap_is_saved_at_once(self):
        self.assertEqual(self.give().status_code, 302)
        self.assertEqual(self.spans(), [(5, 11, '2nd')])

    def test_an_overlap_asks_first_and_saves_nothing(self):
        self.give('2001-03-01', '2001-03-20', '1st')
        reply = self.give('2001-03-05', '2001-03-07', '2nd')
        html = reply.content.decode()
        self.assertEqual(reply.status_code, 200)
        for text in ('Replace shifts already given?', 'OLD WORKER', 'Kept: 01/03/2001 to 04/03/2001', 'and 08/03/2001 to 20/03/2001'):
            self.assertIn(text, html)
        self.assertEqual(self.spans(), [(1, 20, '1st')])

    def test_confirming_replaces_and_going_back_does_not(self):
        self.give('2001-03-01', '2001-03-20', '1st')
        back = self.give('2001-03-05', '2001-03-07', '2nd', go_back='1')
        self.assertIn('Give a shift', back.content.decode())
        self.assertEqual(self.spans(), [(1, 20, '1st')])
        self.assertEqual(self.give('2001-03-05', '2001-03-07', '2nd', confirm='1').status_code, 302)
        self.assertEqual(self.spans(), [(1, 4, '1st'), (5, 7, '2nd'), (8, 20, '1st')])

    def test_bad_input_is_explained(self):
        reply = self.give('2001-03-07', '2001-03-05')
        self.assertIn('must not be before', reply.content.decode())
        self.assertEqual(self.give(shift='').status_code, 200)
        self.assertEqual(self.spans(), [])

    def test_the_roster_and_the_list_and_removing(self):
        self.give()
        later = self.get('shifts/', date='2001-04-02', q='OLD WORKER')
        self.assertIn('Last assigned 05/03/2001 to 11/03/2001', later)
        listed = self.get('shifts/', tab='all', worker=self.worker.pk)
        self.assertIn('2nd (16:00', listed)
        entry = ShiftAssignment.objects.get(worker=self.worker)
        self.client.post(BASE + f'shifts/{entry.pk}/remove/')
        self.assertEqual(self.spans(), [])


class PunchLogPageTests(OldBase):
    def setUp(self):
        super().setUp()
        self.punch((8, 0), (17, 30))
        self.last = PunchLog.objects.get(worker=self.worker, punched_at=at(D, 17, 30))

    def test_the_log_with_filters(self):
        html = self.get('punches/', search='OLD WORKER')
        self.assertIn('05/03/2001 17:30', html)
        self.assertNotIn('05/03/2001 17:30', self.get('punches/', search='OLD WORKER', date_from='2001-04-01'))

    def test_delete_and_restore(self):
        self.client.post(BASE + f'punches/{self.last.pk}/delete/')
        self.assertEqual(self.day().status, AttendanceDay.REVIEW)
        self.assertNotIn('05/03/2001 17:30', self.get('punches/', search='OLD WORKER', hide_deleted='1'))
        self.client.post(BASE + f'punches/{self.last.pk}/restore/')
        self.assertEqual(self.day().status, AttendanceDay.PRESENT)

    def test_setting_what_a_punch_counts_as(self):
        self.client.post(BASE + f'punches/{self.last.pk}/role/', {'role': 'other'})
        self.last.refresh_from_db()
        self.assertEqual(self.last.role, 'other')
        self.client.post(BASE + f'punches/{self.last.pk}/role/', {'role': 'nonsense'})
        self.last.refresh_from_db()
        self.assertEqual(self.last.role, 'other')

    def test_importing_a_csv(self):
        upload = SimpleUploadedFile('p.csv', b'emp_code,punched_at\n5801,06/03/2001 08:00\n5801,06/03/2001 17:00\n')
        reply = self.client.post(BASE + 'punches/import/', {'file': upload})
        self.assertIn('2 new punches', reply.content.decode())
        self.assertEqual(self.day(D + datetime.timedelta(days=1)).status, AttendanceDay.PRESENT)

    def test_fetch_now_and_its_limits(self):
        with mock.patch.object(etimeoffice, 'sync', return_value={'received': 3, 'created': 2, 'duplicates': 1,
                                                                  'unmatched': 0, 'invalid': 0}) as sync:
            reply = self.client.post(BASE + 'punches/fetch/', {'date_from': '2001-03-01', 'date_to': '2001-03-02'})
            self.assertIn('2 new', reply.content.decode())
            long = self.client.post(BASE + 'punches/fetch/', {'date_from': '2001-01-01', 'date_to': '2001-03-02'})
            self.assertIn('days at a time', long.content.decode())
        self.assertEqual(sync.call_count, 1)

    def test_giving_an_unknown_code_to_a_worker(self):
        services.record_punches([{'emp_code': '5899', 'punched_at': at(D, 8)}])
        newcomer = Worker.objects.create(worker_name='OLD NEWCOMER', date_of_join=datetime.date(2000, 1, 1))
        self.assertIn('5899', self.get('punches/unknown/'))
        reply = self.client.post(BASE + 'punches/assign-code/', {'code': '5899', 'worker': newcomer.pk})
        self.assertEqual(reply.status_code, 302)
        newcomer.refresh_from_db()
        self.assertEqual(newcomer.emp_code, '5899')
        self.assertEqual(PunchLog.objects.get(emp_code='5899').worker, newcomer)

    def test_a_code_with_no_loose_punches_goes_back_to_the_list(self):
        self.assertEqual(self.client.get(BASE + 'punches/assign-code/', {'code': '0000'}).status_code, 302)
