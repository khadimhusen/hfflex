"""Giving a worker a code that punched with nobody to own it (the Unknown codes tab)."""
import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from attendance import services
from attendance.models import AttendanceDay, PunchLog
from employee.models import Worker

URL = '/api/attendance/punches/assign-code/'


def at(day, hour, minute=0):
    return datetime.datetime.combine(datetime.date(2001, 3, day), datetime.time(hour, minute))


class AssignCodeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('acstaff', 'a@example.com', 'x', is_staff=True)
        cls.plain = User.objects.create_user('acplain', 'b@example.com', 'x')
        cls.new = Worker.objects.create(worker_name='AC NEW', date_of_join=datetime.date(2000, 1, 1))
        cls.has_code = Worker.objects.create(worker_name='AC HAS CODE', emp_code='6201', date_of_join=datetime.date(2000, 1, 1))
        cls.other = Worker.objects.create(worker_name='AC OTHER', emp_code='6300', date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)
        services.record_punches([{'emp_code': '6200', 'punched_at': at(5, 8)}, {'emp_code': '6200', 'punched_at': at(5, 17)}])

    def assign(self, worker=None, code='6200', api=None, **extra):
        return (api or self.api).post(URL, {'emp_code': code, 'worker': (worker or self.new).pk, **extra}, format='json')

    def test_the_workers_code_is_set_and_the_punches_and_days_follow(self):
        self.assertTrue(PunchLog.objects.filter(emp_code='6200', worker__isnull=True).exists())
        response = self.assign()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.data['attached'], response.data['emp_code']), (2, '6200'))
        self.new.refresh_from_db()
        self.assertEqual(self.new.emp_code, '6200')
        self.assertEqual(PunchLog.objects.filter(emp_code='6200', worker=self.new).count(), 2)
        row = AttendanceDay.objects.get(worker=self.new, date=datetime.date(2001, 3, 5))
        self.assertEqual((row.status, row.worked_minutes), (AttendanceDay.PRESENT, 540))

    def test_the_code_leaves_the_unknown_list(self):
        self.assign()
        self.assertNotIn('6200', {row['emp_code'] for row in services.unmatched_codes()})

    def test_a_code_typed_with_zeros_is_stored_without_them(self):
        response = self.assign(code='06200')
        self.assertEqual((response.status_code, response.data['emp_code']), (200, '6200'))

    def test_a_worker_who_has_another_code_is_not_changed_without_asking(self):
        response = self.assign(self.has_code)
        self.assertEqual(response.status_code, 400)
        self.assertIn('already has the code 6201', response.data['detail'])
        self.has_code.refresh_from_db()
        self.assertEqual(self.has_code.emp_code, '6201')
        self.assertTrue(PunchLog.objects.filter(emp_code='6200', worker__isnull=True).exists())

    def test_replace_changes_it(self):
        response = self.assign(self.has_code, replace=True)
        self.assertEqual(response.status_code, 200)
        self.has_code.refresh_from_db()
        self.assertEqual(self.has_code.emp_code, '6200')

    def test_the_same_code_again_is_fine_for_the_worker_who_has_it(self):
        Worker.objects.filter(pk=self.new.pk).update(emp_code='6200')
        self.new.refresh_from_db()
        self.assertEqual(self.assign().status_code, 200)

    def test_a_code_another_active_worker_has_is_refused(self):
        services.record_punches([{'emp_code': '6300', 'punched_at': at(5, 8)}])           # matched to AC OTHER, not unknown
        PunchLog.objects.filter(emp_code='6300').update(worker=None)                       # make it unknown for the test
        response = self.assign(code='6300')
        self.assertEqual(response.status_code, 400)
        self.assertIn('AC OTHER already has the code 6300', response.data['detail'])

    def test_a_code_with_no_unknown_punches_is_refused(self):
        response = self.assign(code='9999')
        self.assertEqual(response.status_code, 400)
        self.assertIn('No punches without a worker', response.data['detail'])
        self.new.refresh_from_db()
        self.assertIsNone(self.new.emp_code)

    def test_a_code_too_long_for_the_record_is_refused(self):
        services.record_punches([{'emp_code': '1234567', 'punched_at': at(5, 8)}])
        self.assertEqual(self.assign(code='1234567').status_code, 400)

    def test_bad_input_is_refused(self):
        self.assertEqual(self.api.post(URL, {'emp_code': '6200'}, format='json').status_code, 400)
        self.assertEqual(self.api.post(URL, {'emp_code': '6200', 'worker': 0}, format='json').status_code, 400)
        self.assertEqual(self.api.post(URL, {'emp_code': '', 'worker': self.new.pk}, format='json').status_code, 400)

    def test_only_staff_can_assign(self):
        other = APIClient()
        other.force_authenticate(self.plain)
        self.assertIn(self.assign(api=other).status_code, (403, 404))
        self.new.refresh_from_db()
        self.assertIsNone(self.new.emp_code)
