"""Deleting (or adding) a punch works the person's days out again from that day onwards."""
import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from attendance import services
from attendance.models import AttendanceDay, PunchLog
from employee.models import Worker

PUNCHES = '/api/attendance/punches/'


def at(day, hour, minute=0):
    return datetime.datetime.combine(datetime.date(2001, 3, day), datetime.time(hour, minute))


class DeleteAPunchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('dpstaff', 'a@example.com', 'x', is_staff=True)
        cls.worker = Worker.objects.create(worker_name='DP WORKER', emp_code='6001', date_of_join=datetime.date(2000, 1, 1))
        cls.other = Worker.objects.create(worker_name='DP OTHER', emp_code='6002', date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def punch(self, *times, code='6001'):
        services.record_punches([{'emp_code': code, 'punched_at': t} for t in times])

    def delete(self, when, code='6001'):
        return self.api.delete(f'{PUNCHES}{PunchLog.objects.get(emp_code=code, punched_at=when).pk}/')

    def rows(self, worker=None):
        return {r.date.day: r for r in AttendanceDay.objects.filter(worker=worker or self.worker)}

    def test_taking_out_the_first_punch_of_a_long_session_regroups_the_days_after_it(self):
        # In at 20:00 on the 5th; 04:00 and 10:00 the next morning are all one session (within 16 hours)
        # filed under the 5th. Without the 20:00 punch the morning ones are their own day, the 6th.
        self.punch(at(5, 20), at(6, 4), at(6, 10))
        self.assertEqual(sorted(self.rows()), [5])
        self.assertEqual(self.delete(at(5, 20)).status_code, 204)
        rows = self.rows()
        self.assertEqual(sorted(rows), [6])
        self.assertEqual((rows[6].in_time, rows[6].out_time), (at(6, 4), at(6, 10)))

    def test_every_later_day_is_looked_at_not_just_the_next(self):
        self.punch(at(5, 8), at(5, 17), at(8, 8), at(8, 17))
        stale = AttendanceDay.objects.get(worker=self.worker, date=datetime.date(2001, 3, 8))
        AttendanceDay.objects.filter(pk=stale.pk).update(worked_minutes=1, status='half')       # an out-of-date row
        self.delete(at(5, 17))
        later = AttendanceDay.objects.get(worker=self.worker, date=datetime.date(2001, 3, 8))
        self.assertEqual((later.worked_minutes, later.status), (540, 'present'))                 # worked out again

    def test_the_day_of_the_deleted_punch_is_worked_out_without_it(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13), at(5, 17))
        self.delete(at(5, 13))
        row = self.rows()[5]
        self.assertEqual((row.break_minutes, row.status), (0, AttendanceDay.REVIEW))             # three punches now

    def test_deleting_the_last_punch_of_a_day_removes_that_days_row(self):
        self.punch(at(5, 8))
        self.delete(at(5, 8))
        self.assertEqual(self.rows(), {})

    def test_a_day_corrected_by_hand_stays_as_it_was(self):
        self.punch(at(5, 8), at(5, 17), at(6, 8), at(6, 17))
        services.set_day(self.worker, datetime.date(2001, 3, 6), AttendanceDay.LEAVE, self.staff, remarks='Fever')
        self.delete(at(5, 17))
        kept = self.rows()[6]
        self.assertEqual((kept.status, kept.remarks, kept.is_manual), (AttendanceDay.LEAVE, 'Fever', True))

    def test_someone_elses_days_are_not_touched(self):
        self.punch(at(5, 8), at(5, 17))
        self.punch(at(5, 8), at(5, 17), code='6002')
        AttendanceDay.objects.filter(worker=self.other).update(worked_minutes=7)               # marker
        self.delete(at(5, 17))
        self.assertEqual(self.rows(self.other)[5].worked_minutes, 7)

    def test_a_punch_with_an_unknown_code_deletes_without_trouble(self):
        self.punch(at(5, 8), code='7777')
        self.assertEqual(self.delete(at(5, 8), code='7777').status_code, 204)

    def test_it_reaches_forward_past_today(self):
        # a punch dated after today (a clock set wrong) is still followed to its own date
        future = datetime.datetime.now() + datetime.timedelta(days=40)
        self.punch(future.replace(microsecond=0), future.replace(microsecond=0) + datetime.timedelta(hours=9))
        self.assertTrue(AttendanceDay.objects.filter(worker=self.worker, date=future.date()).exists())
        before = datetime.datetime.now() - datetime.timedelta(days=3)
        self.punch(before.replace(microsecond=0))
        self.assertEqual(self.delete(before.replace(microsecond=0)).status_code, 204)
        self.assertTrue(AttendanceDay.objects.filter(worker=self.worker, date=future.date()).exists())

    def test_adding_a_punch_regroups_the_sessions_after_it_too(self):
        self.punch(at(6, 4), at(6, 10))                                  # their own day, the 6th
        self.assertEqual(sorted(self.rows()), [6])
        reply = self.api.post(PUNCHES, {'worker': self.worker.pk, 'punched_at': '2001-03-05T20:00:00'}, format='json')
        self.assertEqual(reply.status_code, 201)
        self.assertEqual(sorted(self.rows()), [5])                       # now one night shift from the 5th
