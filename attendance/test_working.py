"""While a shift is still running, an unfinished day shows as Working, not Needs Review."""
import datetime
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from attendance import rules, services
from attendance.models import AttendanceDay
from employee.models import Worker

DAYS = '/api/attendance/days/'
D = datetime.date(2001, 3, 5)
NEXT = datetime.date(2001, 3, 6)


def at(day, hour, minute=0):
    return datetime.datetime.combine(day, datetime.time(hour, minute))


class WorkingBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('wkstaff', 'a@example.com', 'x', is_staff=True)
        cls.worker = Worker.objects.create(worker_name='WK WORKER', emp_code='6801', date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def punch(self, *times):
        services.record_punches([{'emp_code': '6801', 'punched_at': t} for t in times])

    def now(self, when):
        patcher = mock.patch.object(services, 'clock_now', return_value=when)
        patcher.start()
        self.addCleanup(patcher.stop)

    def roster_row(self, day=D):
        data = self.api.get(DAYS + f'roster/?date={day.isoformat()}').data
        row = next(r for r in data['rows'] if r['worker'] == self.worker.pk)['day']
        return row, data['counts']

    def stored(self, day=D):
        return AttendanceDay.objects.get(worker=self.worker, date=day)


class DayShiftTests(WorkingBase):
    def test_an_in_at_eight_is_working_while_the_shift_runs(self):
        self.punch(at(D, 8))
        self.now(at(D, 11, 30))
        row, counts = self.roster_row()
        self.assertEqual((row['status'], row['status_display'], row['remarks']), ('working', 'Working', ''))
        self.assertEqual(counts['working'], 1)

    def test_nothing_in_the_database_changes(self):
        self.punch(at(D, 8))
        self.now(at(D, 11, 30))
        self.roster_row()
        self.assertEqual((self.stored().status, self.stored().remarks), ('review', 'Only one punch: no out time'))

    def test_an_hour_after_the_shift_ends_it_needs_review(self):
        self.punch(at(D, 8))
        for moment, expected in ((at(D, 19, 59), 'working'), (at(D, 20, 45), 'working'),
                                 (at(D, 21, 0), 'review'), (at(NEXT, 9), 'review')):
            with mock.patch.object(services, 'clock_now', return_value=moment):
                self.assertEqual(self.roster_row()[0]['status'], expected, moment)
        self.assertEqual(rules.SHIFT_END_GRACE, datetime.timedelta(hours=1))

    def test_the_out_punch_settles_it_at_once(self):
        self.punch(at(D, 8), at(D, 20))
        self.now(at(D, 20, 10))
        self.assertEqual(self.roster_row()[0]['status'], 'present')

    def test_a_break_during_the_shift_does_not_make_it_half_or_review(self):
        self.punch(at(D, 8), at(D, 12, 30))                       # reads as in and out: a half day
        self.now(at(D, 12, 45))
        self.assertEqual(self.roster_row()[0]['status'], 'working')
        self.punch(at(D, 13, 10))                                 # back from the break: three punches
        self.assertEqual(self.stored().status, 'review')
        self.assertEqual(self.roster_row()[0]['status'], 'working')

    def test_a_past_day_is_judged_as_before(self):
        self.punch(at(D, 8))
        self.now(at(NEXT, 10))
        self.assertEqual(self.roster_row()[0]['status'], 'review')

    def test_a_day_set_by_hand_stays_what_was_set(self):
        self.punch(at(D, 8))
        services.set_day(self.worker, D, AttendanceDay.REVIEW, self.staff, in_time=at(D, 8))
        self.now(at(D, 11))
        self.assertEqual(self.roster_row()[0]['status'], 'review')

    def test_an_out_with_no_in_still_asks_for_a_look(self):
        self.punch(at(D, 8))
        pk = self.worker.punches.get().pk
        self.api.post(f'/api/attendance/punches/{pk}/set-role/', {'role': 'out'}, format='json')
        self.now(at(D, 9))
        self.assertEqual(self.roster_row()[0]['status'], 'review')


class OtherShiftTests(WorkingBase):
    def test_a_night_shift_is_working_into_the_next_morning(self):
        self.punch(at(D, 20))
        for moment, expected in ((at(D, 23), 'working'), (at(NEXT, 7), 'working'), (at(NEXT, 9, 5), 'review')):
            with mock.patch.object(services, 'clock_now', return_value=moment):
                self.assertEqual(self.roster_row()[0]['status'], expected, moment)

    def test_the_end_follows_the_workers_shift(self):
        Worker.objects.filter(pk=self.worker.pk).update(default_shift='1st')            # 08:00 to 16:00
        self.punch(at(D, 8))
        for moment, expected in ((at(D, 16, 30), 'working'), (at(D, 17, 0), 'review')):
            with mock.patch.object(services, 'clock_now', return_value=moment):
                self.assertEqual(self.roster_row()[0]['status'], expected, moment)

    def test_coming_in_after_the_shift_hours_counts_a_shift_from_then(self):
        Worker.objects.filter(pk=self.worker.pk).update(default_shift='1st')
        self.punch(at(D, 17))
        self.worker.refresh_from_db()
        self.assertEqual(services.shift_end(self.stored()), at(NEXT, 1))


class EverywhereElseTests(WorkingBase):
    def setUp(self):
        super().setUp()
        self.punch(at(D, 8))
        self.now(at(D, 11))

    def test_the_person_page(self):
        data = self.api.get(DAYS + f'person/?worker={self.worker.pk}&month=2001-03').data
        self.assertEqual((data['counts'].get('working'), data['counts'].get('review')), (1, None))
        self.assertEqual(next(d for d in data['days'] if d['date'] == '2001-03-05')['day']['status'], 'working')

    def test_the_month_sheet(self):
        data = self.api.get(DAYS + 'month/?month=2001-03').data
        row = next(r for r in data['rows'] if r['worker'] == self.worker.pk)
        self.assertEqual((row['days']['5']['status'], row['paid_days']), ('working', 0))

    def test_the_downloads_and_the_classic_pages(self):
        for url in ('month-excel/?month=2001-03', 'month-pdf/?month=2001-03', 'daily-pdf/?date=2001-03-05',
                    f'person-pdf/?worker={self.worker.pk}&month=2001-03'):
            self.assertEqual(self.api.get(DAYS + url).status_code, 200, url)
        self.client.force_login(self.staff)
        for url in ('/attendance/?date=2001-03-05&q=wk', f'/attendance/person/?worker={self.worker.pk}&month=2001-03',
                    '/attendance/month/?month=2001-03&q=wk'):
            html = self.client.get(url).content.decode()
            self.assertIn('s-working' if 'month' not in url.split('?')[0] else 'Working', html, url)

    def test_working_cannot_be_marked_by_hand(self):
        reply = self.api.post(DAYS, {'worker': self.worker.pk, 'date': '2001-03-05', 'status': 'working'}, format='json')
        self.assertEqual(reply.status_code, 400)
        with self.assertRaises(services.AttendanceError):
            services.set_day(self.worker, D, 'working', self.staff)

    def test_marking_absent_leaves_a_running_day_alone(self):
        services.mark_absent(D, self.staff)
        self.assertEqual(self.stored().status, 'review')
