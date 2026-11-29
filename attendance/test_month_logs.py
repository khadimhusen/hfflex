"""The month sheet carries every punch of each day, so hovering a day's cell can list them all."""
import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from attendance import services
from employee.models import Worker

MONTH = '/api/attendance/days/month/?month=2001-03'


def at(day, hour, minute=0):
    return datetime.datetime.combine(datetime.date(2001, 3, day), datetime.time(hour, minute))


class MonthLogsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('mlstaff', 'a@example.com', 'x', is_staff=True)
        cls.worker = Worker.objects.create(worker_name='ML WORKER', emp_code='5801', date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def day(self, number):
        rows = self.api.get(MONTH).data['rows']
        return next(r for r in rows if r['worker'] == self.worker.pk)['days'][str(number)]

    def punch(self, *times):
        services.record_punches([{'emp_code': '5801', 'punched_at': t} for t in times])

    def test_a_day_lists_all_its_punches_in_order(self):
        self.punch(at(5, 17, 30), at(5, 8, 0), at(5, 12, 30), at(5, 13, 10))
        self.assertEqual(self.day(5)['punches'], [t.isoformat() for t in (at(5, 8), at(5, 12, 30), at(5, 13, 10), at(5, 17, 30))])

    def test_a_needs_review_day_shows_its_lone_punch(self):
        self.punch(at(6, 8, 0))
        cell = self.day(6)
        self.assertEqual((cell['status'], cell['punches']), ('review', [at(6, 8).isoformat()]))

    def test_a_night_shifts_morning_punch_is_with_the_evening_it_belongs_to(self):
        self.punch(at(7, 20, 0), at(8, 6, 0))
        self.assertEqual(self.day(7)['punches'], [at(7, 20).isoformat(), at(8, 6).isoformat()])
        self.assertNotIn('8', next(r for r in self.api.get(MONTH).data['rows'] if r['worker'] == self.worker.pk)['days'])

    def test_a_double_tap_is_counted_as_a_log_too(self):
        self.punch(at(9, 8, 0), at(9, 8, 1), at(9, 17, 0))
        self.assertEqual(len(self.day(9)['punches']), 3)

    def test_a_day_made_by_hand_with_no_punches_has_an_empty_list(self):
        services.set_day(self.worker, datetime.date(2001, 3, 12), 'leave', self.staff)
        self.assertEqual(self.day(12)['punches'], [])
