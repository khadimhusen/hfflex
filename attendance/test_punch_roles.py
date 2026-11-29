"""What each punch is in its day: In, Out, Break On, Break Off, or Undefined -- and the day's shift."""
import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from attendance import services
from employee.models import Worker

PUNCHES = '/api/attendance/punches/'


def at(day, hour, minute=0):
    return datetime.datetime.combine(datetime.date(2001, 3, day), datetime.time(hour, minute))


class PunchRoleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('prstaff', 'a@example.com', 'x', is_staff=True)
        cls.worker = Worker.objects.create(worker_name='PR WORKER', emp_code='5901', date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def punch(self, *times, code='5901'):
        services.record_punches([{'emp_code': code, 'punched_at': t} for t in times])

    def roles(self, **params):
        """{'HH:MM': role} for the punches the API lists (oldest first)."""
        results = self.api.get(PUNCHES, {'search': 'PR WORKER', 'page_size': 100, **params}).data['results']
        return {p['punched_at'][11:16]: p['role'] for p in sorted(results, key=lambda p: p['punched_at'])}

    def test_a_full_day_is_in_break_on_break_off_out(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13, 10), at(5, 17, 30))
        self.assertEqual(self.roles(), {'08:00': 'in', '12:30': 'break_on', '13:10': 'break_off', '17:30': 'out'})

    def test_two_punches_are_in_and_out(self):
        self.punch(at(5, 8), at(5, 17))
        self.assertEqual(self.roles(), {'08:00': 'in', '17:00': 'out'})

    def test_a_lone_punch_is_an_in(self):
        self.punch(at(5, 8))
        self.assertEqual(self.roles(), {'08:00': 'in'})

    def test_the_middle_one_of_three_is_undefined(self):
        self.punch(at(5, 8), at(5, 13, 10), at(5, 17, 30))
        self.assertEqual(self.roles(), {'08:00': 'in', '13:10': 'other', '17:30': 'out'})

    def test_extra_punches_after_the_break_are_undefined(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13), at(5, 15, 30), at(5, 15, 40), at(5, 17, 30))
        self.assertEqual(self.roles(), {'08:00': 'in', '12:30': 'break_on', '13:00': 'break_off',
                                        '15:30': 'other', '15:40': 'other', '17:30': 'out'})

    def test_a_double_tap_is_undefined_and_does_not_move_the_others(self):
        self.punch(at(5, 8), at(5, 8, 1), at(5, 17))
        self.assertEqual(self.roles(), {'08:00': 'in', '08:01': 'other', '17:00': 'out'})

    def test_a_night_shift_is_one_day_across_midnight(self):
        self.punch(at(5, 20), at(6, 0, 45), at(6, 1, 30), at(6, 5))
        self.assertEqual(self.roles(), {'20:00': 'in', '00:45': 'break_on', '01:30': 'break_off', '05:00': 'out'})

    def test_a_page_that_holds_only_the_morning_punch_still_knows_it_is_the_out(self):
        self.punch(at(5, 20), at(6, 5))
        self.assertEqual(self.roles(date_from='2001-03-06', date_to='2001-03-06'), {'05:00': 'out'})

    def test_two_days_are_read_apart(self):
        self.punch(at(5, 8), at(5, 17), at(6, 8), at(6, 17))
        results = self.api.get(PUNCHES, {'search': 'PR WORKER'}).data['results']
        self.assertEqual(sorted(p['role'] for p in results), ['in', 'in', 'out', 'out'])

    def test_each_punch_carries_the_shift_of_its_day(self):
        self.punch(at(5, 8), at(5, 17))
        results = self.api.get(PUNCHES, {'search': 'PR WORKER'}).data['results']
        self.assertEqual({p['shift'] for p in results}, {'Day'})                    # a guess: no shift given

    def test_the_workers_own_shift_is_shown(self):
        Worker.objects.filter(pk=self.worker.pk).update(default_shift='2nd')
        self.punch(at(5, 16), at(6, 0, 10))
        results = self.api.get(PUNCHES, {'search': 'PR WORKER'}).data['results']
        self.assertEqual({p['shift'] for p in results}, {'2nd'})

    def test_a_third_shift_punch_before_midnight_has_the_third_shift(self):
        Worker.objects.filter(pk=self.worker.pk).update(default_shift='3rd')
        self.punch(at(5, 23, 55), at(6, 8, 5))
        results = self.api.get(PUNCHES, {'search': 'PR WORKER'}).data['results']
        self.assertEqual({(p['shift'], p['role']) for p in results}, {('3rd', 'in'), ('3rd', 'out')})

    def test_a_code_nobody_has_still_gets_roles_but_no_shift(self):
        self.punch(at(5, 8), at(5, 17), code='7777')
        results = self.api.get(PUNCHES, {'unmatched': 'true', 'search': '7777'}).data['results']
        self.assertEqual(sorted((p['role'], p['shift']) for p in results), [('in', ''), ('out', '')])

    def test_the_label_is_ready_to_show(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13), at(5, 17))
        labels = {p['role']: p['role_display'] for p in self.api.get(PUNCHES, {'search': 'PR WORKER'}).data['results']}
        self.assertEqual(labels, {'in': 'In', 'break_on': 'Break On', 'break_off': 'Break Off', 'out': 'Out'})
