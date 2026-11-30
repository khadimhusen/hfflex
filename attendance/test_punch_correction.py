"""Deleting a punch leaves it out of the calculation only; its type (In, Out, Break On, Break Off,
Undefined) can be set by hand. Either way the punch stays in the log exactly as it came in."""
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


class CorrectionBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('pcstaff', 'a@example.com', 'x', is_staff=True)
        cls.plain = User.objects.create_user('pcplain', 'b@example.com', 'x')
        cls.worker = Worker.objects.create(worker_name='PC WORKER', emp_code='6101', date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def punch(self, *times, code='6101'):
        services.record_punches([{'emp_code': code, 'punched_at': t} for t in times])

    def row_of(self, when, code='6101'):
        return PunchLog.objects.get(emp_code=code, punched_at=when)

    def delete(self, when):
        return self.api.delete(f'{PUNCHES}{self.row_of(when).pk}/')

    def restore(self, when):
        return self.api.post(f'{PUNCHES}{self.row_of(when).pk}/restore/')

    def set_role(self, when, role, api=None):
        return (api or self.api).post(f'{PUNCHES}{self.row_of(when).pk}/set-role/', {'role': role}, format='json')

    def day(self, number=5):
        return AttendanceDay.objects.get(worker=self.worker, date=datetime.date(2001, 3, number))

    def listed(self):
        results = self.api.get(PUNCHES, {'search': 'PC WORKER', 'page_size': 100}).data['results']
        return {p['punched_at'][11:16]: p for p in results}


class DeleteForCalculationTests(CorrectionBase):
    def test_the_punch_stays_in_the_log_marked_deleted(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13, 10), at(5, 17, 30))
        self.assertEqual(self.delete(at(5, 13, 10)).status_code, 204)
        punch = self.row_of(at(5, 13, 10))                                   # still there, as it came in
        self.assertTrue(punch.ignored)
        self.assertEqual((punch.emp_code, punch.punched_at), ('6101', at(5, 13, 10)))
        shown = self.listed()['13:10']
        self.assertEqual((shown['ignored'], shown['role'], shown['role_display']), (True, 'deleted', 'Deleted'))

    def test_the_day_is_worked_out_without_it(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13, 10), at(5, 17, 30))
        self.assertEqual(self.day().break_minutes, 40)
        self.delete(at(5, 13, 10))
        row = self.day()
        self.assertEqual((row.status, row.break_minutes), (AttendanceDay.REVIEW, 0))          # three punches now
        self.assertIn('break punch is missing', row.remarks)

    def test_the_other_punches_are_read_again_around_it(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13, 10), at(5, 17, 30))
        self.delete(at(5, 13, 10))
        roles = {k: p['role'] for k, p in self.listed().items()}
        self.assertEqual(roles, {'08:00': 'in', '12:30': 'other', '13:10': 'deleted', '17:30': 'out'})

    def test_restoring_brings_it_back(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13, 10), at(5, 17, 30))
        self.delete(at(5, 13, 10))
        reply = self.restore(at(5, 13, 10))
        self.assertEqual(reply.status_code, 200)
        self.assertEqual((reply.data['ignored'], reply.data['role']), (False, 'break_off'))
        row = self.day()
        self.assertEqual((row.status, row.break_minutes), (AttendanceDay.PRESENT, 40))

    def test_a_sync_that_fetches_it_again_does_not_bring_it_back(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13, 10), at(5, 17, 30))
        self.delete(at(5, 13, 10))
        again = services.record_punches([{'emp_code': '6101', 'punched_at': at(5, 13, 10)}], source='etimeoffice')
        self.assertEqual((again['created'], again['duplicates']), (0, 1))
        self.assertTrue(self.row_of(at(5, 13, 10)).ignored)
        self.assertEqual(self.day().break_minutes, 0)

    def test_leaving_out_every_punch_of_a_day_removes_its_row_and_restoring_makes_it_again(self):
        self.punch(at(5, 8), at(5, 17))
        self.delete(at(5, 8))
        self.delete(at(5, 17))
        self.assertFalse(AttendanceDay.objects.filter(worker=self.worker).exists())
        self.restore(at(5, 8))
        self.restore(at(5, 17))
        self.assertEqual(self.day().status, AttendanceDay.PRESENT)

    def test_it_reaches_the_days_after_it(self):
        self.punch(at(5, 20), at(6, 4), at(6, 10))                            # one night shift filed under the 5th
        self.delete(at(5, 20))
        self.assertEqual(sorted(r.date.day for r in AttendanceDay.objects.filter(worker=self.worker)), [6])
        self.restore(at(5, 20))
        self.assertEqual(sorted(r.date.day for r in AttendanceDay.objects.filter(worker=self.worker)), [5])

    def test_left_out_punches_are_not_counted_on_the_person_and_month_lists(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 13, 10), at(5, 17, 30))
        self.delete(at(5, 12, 30))
        logs = services.punches_by_session_day(self.worker, datetime.date(2001, 3, 1), datetime.date(2001, 3, 31))
        self.assertEqual([p.punched_at.strftime('%H:%M') for p in logs[datetime.date(2001, 3, 5)]],
                         ['08:00', '13:10', '17:30'])

    def test_a_day_corrected_by_hand_stays(self):
        self.punch(at(5, 8), at(5, 17))
        services.set_day(self.worker, datetime.date(2001, 3, 5), AttendanceDay.LEAVE, self.staff, remarks='Fever')
        self.delete(at(5, 17))
        row = self.day()
        self.assertEqual((row.status, row.remarks), (AttendanceDay.LEAVE, 'Fever'))

    def test_who_and_when_is_recorded(self):
        self.punch(at(5, 8))
        self.delete(at(5, 8))
        punch = self.row_of(at(5, 8))
        self.assertEqual(punch.edited_by, self.staff)
        self.assertIsNotNone(punch.edited)

    def test_the_log_can_be_filtered_to_deleted_punches(self):
        self.punch(at(5, 8), at(5, 17))
        self.delete(at(5, 17))
        gone = self.api.get(PUNCHES, {'ignored': 'true', 'search': 'PC WORKER'}).data['results']
        self.assertEqual([p['punched_at'][11:16] for p in gone], ['17:00'])


class SetThePunchTypeTests(CorrectionBase):
    def test_marking_the_odd_middle_punch_undefined_fixes_a_three_punch_day(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 17, 30))
        self.assertEqual(self.day().status, AttendanceDay.REVIEW)
        reply = self.set_role(at(5, 12, 30), 'other')
        self.assertEqual((reply.status_code, reply.data['role'], reply.data['role_set']), (200, 'other', 'other'))
        row = self.day()
        self.assertEqual((row.status, row.worked_minutes), (AttendanceDay.PRESENT, 570))
        self.assertEqual((row.in_time, row.out_time), (at(5, 8), at(5, 17, 30)))

    def test_setting_a_lone_middle_punch_to_break_on_still_needs_a_look(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 17, 30))
        self.set_role(at(5, 12, 30), 'break_on')
        row = self.day()
        self.assertEqual(row.status, AttendanceDay.REVIEW)
        self.assertIn('break punch is missing', row.remarks)
        self.assertIsNone(row.break_start)

    def test_both_break_punches_chosen_by_hand_replace_the_automatic_pair(self):
        # five punches: the automatic reading takes 9:00 and 12:30 as the break (3:30, too long)
        self.punch(at(5, 8), at(5, 9), at(5, 12, 30), at(5, 13, 10), at(5, 17, 30))
        self.assertEqual(self.day().status, AttendanceDay.REVIEW)
        self.set_role(at(5, 12, 30), 'break_on')
        self.set_role(at(5, 13, 10), 'break_off')
        row = self.day()
        self.assertEqual((row.break_start, row.break_end, row.break_minutes), (at(5, 12, 30), at(5, 13, 10), 40))
        self.assertEqual((row.status, row.worked_minutes), (AttendanceDay.PRESENT, 570 - 40))
        roles = {k: p['role'] for k, p in self.listed().items()}
        self.assertEqual(roles, {'08:00': 'in', '09:00': 'other', '12:30': 'break_on', '13:10': 'break_off',
                                 '17:30': 'out'})

    def test_an_early_stray_punch_set_undefined_moves_the_in(self):
        self.punch(at(5, 7), at(5, 8), at(5, 17))                             # three: in, one middle, out
        self.assertEqual(self.day().status, AttendanceDay.REVIEW)
        self.set_role(at(5, 7), 'other')
        row = self.day()
        self.assertEqual((row.in_time, row.status, row.worked_minutes), (at(5, 8), AttendanceDay.PRESENT, 540))

    def test_choosing_the_in_by_hand(self):
        self.punch(at(5, 7), at(5, 8), at(5, 17))
        self.set_role(at(5, 8), 'in')
        row = self.day()
        self.assertEqual((row.in_time, row.out_time), (at(5, 8), at(5, 17)))
        self.assertEqual(row.worked_minutes, 540)                              # the 7:00 punch is before the in

    def test_choosing_the_out_by_hand(self):
        self.punch(at(5, 8), at(5, 17), at(5, 17, 5))
        self.set_role(at(5, 17), 'out')
        row = self.day()
        self.assertEqual((row.in_time, row.out_time, row.worked_minutes), (at(5, 8), at(5, 17), 540))

    def test_a_blank_role_lets_the_day_decide_again(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 17, 30))
        self.set_role(at(5, 12, 30), 'other')
        self.assertEqual(self.day().status, AttendanceDay.PRESENT)
        reply = self.set_role(at(5, 12, 30), '')
        self.assertEqual((reply.data['role_set'], reply.data['role']), ('', 'other'))
        self.assertEqual(self.day().status, AttendanceDay.REVIEW)

    def test_the_log_says_which_types_were_set_by_hand(self):
        self.punch(at(5, 8), at(5, 17))
        self.set_role(at(5, 17), 'out')
        shown = self.listed()
        self.assertEqual((shown['17:00']['role_set'], shown['08:00']['role_set']), ('out', ''))

    def test_a_punch_set_undefined_is_still_counted_in_the_log_but_not_the_calculation(self):
        self.punch(at(5, 8), at(5, 8, 1), at(5, 17))
        self.set_role(at(5, 8, 1), 'other')
        logs = services.punches_by_session_day(self.worker, datetime.date(2001, 3, 1), datetime.date(2001, 3, 31))
        self.assertEqual(len(logs[datetime.date(2001, 3, 5)]), 3)

    def test_a_punch_set_undefined_shows_the_shift_of_the_day_it_is_in(self):
        self.punch(at(5, 20), at(6, 0, 45), at(6, 1, 30), at(6, 5))             # a night shift
        self.set_role(at(6, 0, 45), 'other')
        self.assertEqual({p['shift'] for p in self.listed().values()}, {'Night'})

    def test_a_deleted_punch_shows_the_shift_of_the_day_it_is_in_too(self):
        self.punch(at(5, 20), at(6, 0, 45), at(6, 1, 30), at(6, 5))
        self.delete(at(6, 0, 45))
        self.assertEqual({p['shift'] for p in self.listed().values()}, {'Night'})

    def test_an_unknown_type_is_refused(self):
        self.punch(at(5, 8))
        self.assertEqual(self.set_role(at(5, 8), 'lunch').status_code, 400)
        self.assertEqual(self.api.post(f'{PUNCHES}{self.row_of(at(5, 8)).pk}/set-role/', {}, format='json').status_code, 400)
        self.assertEqual(self.row_of(at(5, 8)).role, '')

    def test_a_code_with_no_worker_can_be_set_too(self):
        self.punch(at(5, 8), code='7777')
        pk = self.row_of(at(5, 8), '7777').pk
        reply = self.api.post(f'{PUNCHES}{pk}/set-role/', {'role': 'in'}, format='json')
        self.assertEqual((reply.status_code, reply.data['role_set'], reply.data['shift']), (200, 'in', ''))

    def test_only_staff_can_use_it(self):
        self.punch(at(5, 8), at(5, 17))
        other = APIClient()
        other.force_authenticate(self.plain)
        self.assertIn(self.set_role(at(5, 17), 'other', other).status_code, (403, 404))
        self.assertEqual(self.row_of(at(5, 17)).role, '')
        pk = self.row_of(at(5, 17)).pk
        self.assertIn(other.delete(f'{PUNCHES}{pk}/').status_code, (403, 404))
        self.assertFalse(self.row_of(at(5, 17)).ignored)

    def test_a_hand_made_day_is_not_touched(self):
        self.punch(at(5, 8), at(5, 12, 30), at(5, 17, 30))
        services.set_day(self.worker, datetime.date(2001, 3, 5), AttendanceDay.LEAVE, self.staff, remarks='Fever')
        self.set_role(at(5, 12, 30), 'other')
        self.assertEqual(self.day().status, AttendanceDay.LEAVE)


class MissingInTests(CorrectionBase):
    """The In was never punched: the Out is read as an In. Setting it to Out must show as Out, the punches after
    it must adjust, and adding the In by hand must make the day whole."""

    def setUp(self):
        super().setUp()
        # a day worker. The 5th's morning In (08:00) is missing; only the 20:01 out was punched.
        self.punch(at(4, 8, 15), at(4, 20, 1), at(5, 20, 1), at(6, 8, 6), at(6, 20, 2))

    def roles(self):
        return {f'{p["punched_at"][8:10]} {p["punched_at"][11:16]}': p['role'] for p in self.listed_all()}

    def listed_all(self):
        return self.api.get(PUNCHES, {'search': 'PC WORKER', 'page_size': 100}).data['results']

    def test_by_itself_the_lone_out_is_read_as_an_in_and_pairs_with_the_next_morning(self):
        # the starting point of the problem, as it is without anyone's help
        self.assertEqual(self.roles()['05 20:01'], 'in')
        self.assertEqual(self.roles()['06 08:06'], 'out')

    def test_setting_it_to_out_shows_out_and_not_undefined(self):
        reply = self.set_role(at(5, 20, 1), 'out')
        self.assertEqual((reply.status_code, reply.data['role'], reply.data['role_display']), (200, 'out', 'Out'))
        self.assertEqual(self.roles()['05 20:01'], 'out')

    def test_the_punches_after_it_adjust(self):
        self.set_role(at(5, 20, 1), 'out')
        roles = self.roles()
        self.assertEqual(roles['06 08:06'], 'in')                  # the next morning starts a new day now
        self.assertEqual(roles['06 20:02'], 'out')
        self.assertEqual((roles['04 08:15'], roles['04 20:01']), ('in', 'out'))   # the day before is untouched

    def test_the_day_with_the_out_only_asks_for_the_in(self):
        self.set_role(at(5, 20, 1), 'out')
        row = self.day(5)
        self.assertEqual((row.status, row.in_time, row.out_time), (AttendanceDay.REVIEW, None, at(5, 20, 1)))
        self.assertIn('In punch missing', row.remarks)
        self.assertEqual(row.worked_minutes, 0)

    def test_the_next_day_is_worked_out_as_its_own(self):
        self.set_role(at(5, 20, 1), 'out')
        row = self.day(6)
        self.assertEqual((row.status, row.in_time, row.out_time), (AttendanceDay.PRESENT, at(6, 8, 6), at(6, 20, 2)))

    def test_adding_the_in_by_hand_makes_the_day_whole(self):
        self.set_role(at(5, 20, 1), 'out')
        reply = self.api.post(PUNCHES, {'worker': self.worker.pk, 'punched_at': '2001-03-05T08:00:00',
                                        'note': 'In punch missed'}, format='json')
        self.assertEqual(reply.status_code, 201)
        row = self.day(5)
        self.assertEqual((row.status, row.in_time, row.out_time, row.worked_minutes),
                         (AttendanceDay.PRESENT, at(5, 8), at(5, 20, 1), 721))
        roles = self.roles()
        self.assertEqual((roles['05 08:00'], roles['05 20:01']), ('in', 'out'))
        self.assertEqual((roles['06 08:06'], roles['06 20:02']), ('in', 'out'))

    def test_adding_the_in_by_hand_works_without_setting_the_out_first(self):
        self.api.post(PUNCHES, {'worker': self.worker.pk, 'punched_at': '2001-03-05T08:00:00'}, format='json')
        row = self.day(5)
        self.assertEqual((row.status, row.in_time, row.out_time), (AttendanceDay.PRESENT, at(5, 8), at(5, 20, 1)))

    def test_setting_it_back_to_automatic_goes_back_to_how_it_was(self):
        self.set_role(at(5, 20, 1), 'out')
        self.set_role(at(5, 20, 1), '')
        self.assertEqual(self.roles()['05 20:01'], 'in')
        self.assertEqual(self.day(5).in_time, at(5, 20, 1))

    def test_a_punch_set_to_in_starts_a_day_even_when_it_looks_like_the_end_of_one(self):
        # 20:01 on the 5th is really the start of a night shift: In. The 06:08 punch is then its Out.
        self.punch(at(7, 20), at(8, 8))
        self.set_role(at(5, 20, 1), 'in')
        self.assertEqual(self.roles()['05 20:01'], 'in')
        self.assertEqual(self.roles()['06 08:06'], 'out')          # the same pairing, now by choice

    def test_an_in_set_by_hand_ends_the_session_before_it(self):
        self.punch(at(10, 8), at(10, 14))                              # 14:00 would pair with 08:00 as its out
        self.set_role(at(10, 14), 'in')
        roles = self.roles()
        self.assertEqual((roles['10 08:00'], roles['10 14:00']), ('in', 'in'))
        row = self.day(10)
        self.assertEqual(row.status, AttendanceDay.REVIEW)             # two sessions on one day: merged, out unknown or hand-picked

    def test_the_out_only_session_shows_no_guessed_shift(self):
        self.set_role(at(5, 20, 1), 'out')
        self.assertEqual(self.day(5).shift, '')
        shown = {p['punched_at'][8:16]: p for p in self.listed_all()}
        self.assertEqual(shown['05T20:01']['shift'], '')
