"""The shifts live in a table (attendance.ShiftType): adding or changing one needs no code."""
import datetime
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from rest_framework.test import APIClient

from attendance import forms as attendance_forms, services, shifts
from attendance.apps import fill_shift_types
from attendance.models import AttendanceDay, ShiftAssignment, ShiftType
from employee.models import Worker

DAYS = '/api/attendance/days/'
D = datetime.date(2001, 3, 5)


def at(day, hour, minute=0):
    return datetime.datetime.combine(day, datetime.time(hour, minute))


class TheTableTests(TestCase):
    def test_the_shifts_the_factory_started_with_are_there(self):
        rows = {s.code: (s.start_time.strftime('%H:%M'), s.minutes) for s in ShiftType.objects.all()}
        self.assertEqual(rows, {'Day': ('08:00', 720), 'Night': ('20:00', 720), '1st': ('08:00', 480),
                                '2nd': ('16:00', 480), '3rd': ('00:00', 480), 'General': ('09:00', 540),
                                'Mid': ('12:00', 480)})

    def test_they_come_in_the_set_order(self):
        self.assertEqual([s.key for s in shifts.load().shifts],
                         ['Day', 'Night', '1st', '2nd', '3rd', 'General', 'Mid'])

    def test_an_empty_table_is_filled_after_a_migrate_and_a_full_one_is_left_alone(self):
        ShiftType.objects.filter(code='Mid').update(label='Middle')
        self.assertEqual(shifts.seed_defaults(), 0)
        self.assertEqual(ShiftType.objects.get(code='Mid').label, 'Middle')
        ShiftType.objects.all().delete()
        fill_shift_types(sender=None)
        self.assertEqual(ShiftType.objects.count(), 7)

    def test_the_label_defaults_to_the_code(self):
        self.assertEqual(ShiftType.objects.create(code='Eve', start_time=datetime.time(14), minutes=360).label, 'Eve')

    def test_a_dropdown_reads_well_and_marks_a_shift_that_is_not_in_use(self):
        ShiftType.objects.filter(code='Mid').update(is_active=False)
        catalogue = shifts.load()
        self.assertEqual(dict(catalogue.choices())['1st'], '1st (08:00\u201316:00)')
        self.assertNotIn('Mid', dict(catalogue.choices()))
        self.assertEqual(dict(catalogue.choices(active_only=False))['Mid'], 'Mid (12:00\u201320:00) - not in use')
        self.assertTrue(catalogue.has('Mid') and not catalogue.has('Mid', active_only=True))
        self.assertFalse(catalogue.has('Graveyard'))


class AddingAShiftTests(TestCase):
    """A shift made in the admin works everywhere without a release."""

    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('stfstaff', 'a@example.com', 'x', is_staff=True)
        cls.worker = Worker.objects.create(worker_name='ST WORKER', emp_code='6901', date_of_join=datetime.date(2000, 1, 1))
        ShiftType.objects.create(code='Eve', label='Evening', start_time=datetime.time(14), minutes=6 * 60, sort_order=75)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def test_it_can_be_given_and_overtime_follows_its_length(self):
        services.assign_shift([self.worker], D, D, 'Eve', self.staff)
        services.record_punches([{'emp_code': '6901', 'punched_at': at(D, 14)}, {'emp_code': '6901', 'punched_at': at(D, 21)}])
        row = AttendanceDay.objects.get(worker=self.worker, date=D)
        self.assertEqual((row.shift, row.worked_minutes, row.overtime_minutes), ('Eve', 420, 60))

    def test_it_is_in_the_list_for_the_screens(self):
        shown = {s['code']: s for s in self.api.get(DAYS + 'shift-types/').data}
        self.assertEqual((shown['Eve']['text'], shown['Eve']['minutes'], shown['Eve']['start'], shown['Eve']['active']),
                         ('Evening (14:00\u201320:00)', 360, '14:00', True))

    def test_the_list_is_in_the_set_order(self):
        codes = [s['code'] for s in self.api.get(DAYS + 'shift-types/').data]
        self.assertEqual(codes, ['Day', 'Night', '1st', '2nd', '3rd', 'General', 'Mid', 'Eve'])      # 10 ... 70, then 75

    def test_the_classic_forms_offer_it_without_a_restart(self):
        form = attendance_forms.ShiftForm()
        self.assertIn('Eve', [value for value, _ in form.fields['shift'].choices])
        self.assertIn('Eve', [value for value, _ in attendance_forms.DayForm().fields['shift'].choices])

    def test_a_day_can_be_marked_with_it_by_hand(self):
        reply = self.api.post(DAYS, {'worker': self.worker.pk, 'date': '2001-03-05', 'status': 'present', 'shift': 'Eve',
                                     'in_time': '2001-03-05T14:00:00', 'out_time': '2001-03-05T21:00:00'}, format='json')
        self.assertEqual((reply.status_code, reply.data['shift'], reply.data['overtime_minutes']), (201, 'Eve', 60))

    def test_a_shift_that_does_not_exist_is_refused_everywhere(self):
        bad = self.api.post(DAYS, {'worker': self.worker.pk, 'date': '2001-03-05', 'status': 'present',
                                   'shift': 'Graveyard'}, format='json')
        self.assertEqual(bad.status_code, 400)
        with self.assertRaises(services.AttendanceError):
            services.assign_shift([self.worker], D, D, 'Graveyard', self.staff)
        with self.assertRaises(services.AttendanceError):
            services.set_usual_shift(self.worker, 'Graveyard')


class SwitchingOneOffTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('sofstaff', 'a@example.com', 'x', is_staff=True)
        cls.worker = Worker.objects.create(worker_name='SO WORKER', emp_code='6902', date_of_join=datetime.date(2000, 1, 1))
        services.assign_shift([cls.worker], D, D, 'Mid', cls.staff)
        services.record_punches([{'emp_code': '6902', 'punched_at': at(D, 12)}, {'emp_code': '6902', 'punched_at': at(D, 20, 30)}])
        ShiftType.objects.filter(code='Mid').update(is_active=False)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def test_the_old_days_keep_the_shift(self):
        self.assertEqual(AttendanceDay.objects.get(worker=self.worker, date=D).shift, 'Mid')

    def test_it_is_still_listed_but_marked_and_still_has_its_length_for_overtime(self):
        shown = {s['code']: s for s in self.api.get(DAYS + 'shift-types/').data}
        self.assertFalse(shown['Mid']['active'])
        services.rebuild_days(self.worker, D, D)
        self.assertEqual(AttendanceDay.objects.get(worker=self.worker, date=D).overtime_minutes, 30)

    def test_it_cannot_be_given_any_more_but_an_old_day_can_be_saved_with_it(self):
        with self.assertRaises(services.AttendanceError):
            services.assign_shift([self.worker], datetime.date(2001, 3, 6), datetime.date(2001, 3, 6), 'Mid', self.staff)
        with self.assertRaises(services.AttendanceError):
            services.set_usual_shift(self.worker, 'Mid')
        reply = self.api.post(DAYS, {'worker': self.worker.pk, 'date': '2001-03-05', 'status': 'present', 'shift': 'Mid',
                                     'in_time': '2001-03-05T12:00:00', 'out_time': '2001-03-05T20:30:00'}, format='json')
        self.assertEqual(reply.status_code, 201)
        self.assertIn('Mid', [v for v, _ in attendance_forms.DayForm().fields['shift'].choices])
        self.assertNotIn('Mid', [v for v, _ in attendance_forms.ShiftForm().fields['shift'].choices])


class TheAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.boss = User.objects.create_superuser('admboss', 'a@example.com', 'x')
        cls.worker = Worker.objects.create(worker_name='AD WORKER', emp_code='6903', date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.client.force_login(self.boss)

    def url(self, shift, action='change'):
        return f'/admin/attendance/shifttype/{shift.pk}/{action}/'

    def test_a_new_shift_is_added_in_the_admin(self):
        reply = self.client.post('/admin/attendance/shifttype/add/', {
            'code': 'Eve', 'label': 'Evening', 'start_time': '14:00:00', 'minutes': '360', 'is_active': 'on',
            'sort_order': '75'})
        self.assertEqual(reply.status_code, 302, reply.content[:300])
        self.assertEqual(ShiftType.objects.get(code='Eve').minutes, 360)

    def test_the_code_cannot_be_changed_afterwards(self):
        mid = ShiftType.objects.get(code='Mid')
        self.client.post(self.url(mid), {'code': 'Renamed', 'label': 'Mid', 'start_time': '12:00:00', 'minutes': '480',
                                         'is_active': 'on', 'sort_order': '70'})
        self.assertTrue(ShiftType.objects.filter(code='Mid').exists())
        self.assertFalse(ShiftType.objects.filter(code='Renamed').exists())

    def test_a_shift_nobody_used_can_be_deleted_and_a_used_one_cannot(self):
        spare = ShiftType.objects.create(code='Spare', start_time=datetime.time(6), minutes=480)
        self.assertEqual(self.client.post(self.url(spare, 'delete'), {'post': 'yes'}).status_code, 302)
        self.assertFalse(ShiftType.objects.filter(code='Spare').exists())
        Worker.objects.filter(pk=self.worker.pk).update(default_shift='Mid')
        mid = ShiftType.objects.get(code='Mid')
        self.assertEqual(self.client.get(self.url(mid, 'delete')).status_code, 403)
        self.client.post(self.url(mid, 'delete'), {'post': 'yes'})
        self.assertTrue(ShiftType.objects.filter(code='Mid').exists())

    def test_a_shift_used_by_a_day_or_an_entry_counts_as_used(self):
        mid = ShiftType.objects.get(code='Mid')
        self.assertFalse(mid.is_used())
        services.assign_shift([self.worker], D, D, 'Mid', self.boss)
        self.assertTrue(mid.is_used())

    def test_changing_the_length_works_this_months_days_out_again(self):
        today = datetime.date.today()
        services.assign_shift([self.worker], today, today, 'Mid', self.boss)
        services.record_punches([{'emp_code': '6903', 'punched_at': at(today, 12)},
                                 {'emp_code': '6903', 'punched_at': at(today, 21)}])
        self.assertEqual(AttendanceDay.objects.get(worker=self.worker, date=today).overtime_minutes, 60)      # beyond 8h
        mid = ShiftType.objects.get(code='Mid')
        reply = self.client.post(self.url(mid), {'code': 'Mid', 'label': 'Mid', 'start_time': '12:00:00',
                                                 'minutes': '540', 'is_active': 'on', 'sort_order': '70'})
        self.assertEqual(reply.status_code, 302)
        self.assertEqual(AttendanceDay.objects.get(worker=self.worker, date=today).overtime_minutes, 0)       # beyond 9h

    def test_a_workers_usual_shift_is_picked_from_the_table(self):
        form = self.client.get(f'/admin/employee/worker/{self.worker.pk}/change/').content.decode()
        self.assertIn('Mid (12:00\u201320:00)', form)


class AShiftStartingAfterMidnightTests(TestCase):
    """The rule that a punch just before midnight belongs to the next day is not tied to the 3rd shift."""

    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('amnstaff', 'a@example.com', 'x', is_staff=True)
        cls.worker = Worker.objects.create(worker_name='AM WORKER', emp_code='6904', date_of_join=datetime.date(2000, 1, 1))
        ShiftType.objects.create(code='Early', start_time=datetime.time(2), minutes=8 * 60)
        ShiftType.objects.create(code='Late', start_time=datetime.time(5), minutes=8 * 60)

    def punch(self, code):
        Worker.objects.filter(pk=self.worker.pk).update(default_shift=code)
        self.worker.refresh_from_db()
        services.record_punches([{'emp_code': '6904', 'punched_at': at(D, 23, 40)}, {'emp_code': '6904', 'punched_at': at(D + datetime.timedelta(days=1), 10)}])

    def test_a_shift_starting_at_two_is_worked_the_day_after_the_late_evening_punch(self):
        self.punch('Early')
        self.assertEqual(sorted(r.date for r in AttendanceDay.objects.filter(worker=self.worker)), [D + datetime.timedelta(days=1)])

    def test_one_starting_at_five_is_not(self):
        self.punch('Late')
        self.assertEqual(sorted(r.date for r in AttendanceDay.objects.filter(worker=self.worker)), [D])
