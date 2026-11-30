"""Sessions are read from a point where they are certain, never from an arbitrary window edge.

A session is the punches within 16 hours of its first. Read from the middle of a night-shift week, the first
punch seen is a morning OUT and would look like an IN, swallowing the evening's real in -- so a single
punch's label, or the rebuild of a single day, came out wrong."""
import datetime

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from attendance import rules, services
from attendance.models import AttendanceDay, PunchLog
from employee.models import Worker

PUNCHES = '/api/attendance/punches/'


def at(day, hour, minute=0):
    return datetime.datetime.combine(datetime.date(2001, 3, day), datetime.time(hour, minute))


class AnchoredTests(SimpleTestCase):
    def test_it_starts_at_the_last_long_gap_before_the_start(self):
        times = [at(1, 8), at(1, 20), at(3, 8), at(3, 20), at(4, 8), at(4, 20)]
        self.assertEqual(services.anchored(times, at(4, 0)), [at(3, 8), at(3, 20), at(4, 8), at(4, 20)])

    def test_a_chain_with_no_gap_starts_at_the_first_punch_it_has(self):
        times = [at(1, 20), at(2, 8), at(2, 20), at(3, 8), at(3, 20)]
        self.assertEqual(services.anchored(times, at(3, 0)), times)

    def test_nothing_after_the_start_is_chosen_as_the_anchor(self):
        times = [at(1, 8), at(1, 20), at(5, 8), at(5, 20)]
        self.assertEqual(services.anchored(times, at(2, 0)), times)             # the gap before 5th is after start

    def test_an_empty_list_is_fine(self):
        self.assertEqual(services.anchored([], at(1, 0)), [])

    def test_the_gap_is_the_session_span(self):
        a = at(1, 8)
        self.assertEqual(services.anchored([a, a + rules.SESSION_SPAN], a + rules.SESSION_SPAN), [a + rules.SESSION_SPAN])
        just_under = a + rules.SESSION_SPAN - datetime.timedelta(minutes=1)
        self.assertEqual(services.anchored([a, just_under], just_under), [a, just_under])


class SessionsFromAnyWindowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('sastaff', 'a@example.com', 'x', is_staff=True)
        cls.day = Worker.objects.create(worker_name='SA DAY', emp_code='6401', date_of_join=datetime.date(2000, 1, 1))
        cls.night = Worker.objects.create(worker_name='SA NIGHT', emp_code='6402', date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def punch(self, code, *times):
        services.record_punches([{'emp_code': code, 'punched_at': t} for t in times])

    def test_one_punch_on_its_own_is_labelled_from_its_whole_day(self):
        # a day shift: in 08:15, out 20:01 each day. The 20:01 on the 5th is an Out.
        self.punch('6401', at(4, 8, 15), at(4, 20, 1), at(5, 8, 2), at(5, 20, 1))
        punch = PunchLog.objects.get(emp_code='6401', punched_at=at(5, 20, 1))
        self.assertEqual(services.classify_punches([punch])[punch.pk]['role'], 'out')

    def test_a_page_of_the_log_that_ends_on_that_punch_is_labelled_right(self):
        self.punch('6401', at(4, 8, 15), at(4, 20, 1), at(5, 8, 2), at(5, 20, 1))
        results = self.api.get(PUNCHES, {'search': 'SA DAY', 'date_from': '2001-03-05', 'date_to': '2001-03-05'}).data['results']
        self.assertEqual({p['punched_at'][11:16]: p['role'] for p in results}, {'08:02': 'in', '20:01': 'out'})

    def test_setting_the_type_answers_with_the_right_label(self):
        self.punch('6401', at(4, 8, 15), at(4, 20, 1), at(5, 8, 2), at(5, 20, 1))
        pk = PunchLog.objects.get(emp_code='6401', punched_at=at(5, 20, 1)).pk
        reply = self.api.post(f'{PUNCHES}{pk}/set-role/', {'role': 'out'}, format='json')
        self.assertEqual((reply.data['role'], reply.data['role_display'], reply.data['role_set']), ('out', 'Out', 'out'))

    def test_restoring_a_punch_answers_with_the_right_label(self):
        self.punch('6401', at(4, 8, 15), at(4, 20, 1), at(5, 8, 2), at(5, 20, 1))
        pk = PunchLog.objects.get(emp_code='6401', punched_at=at(5, 20, 1)).pk
        self.api.delete(f'{PUNCHES}{pk}/')
        reply = self.api.post(f'{PUNCHES}{pk}/restore/')
        self.assertEqual(reply.data['role'], 'out')

    def test_a_night_shifts_morning_out_is_an_out_on_its_own(self):
        # in 20:00, out 08:00 next morning, five nights running
        times = []
        for night in range(1, 6):
            times += [at(night, 20), at(night + 1, 8)]
        self.punch('6402', *times)
        punch = PunchLog.objects.get(emp_code='6402', punched_at=at(5, 8))        # the morning out of night 4
        self.assertEqual(services.classify_punches([punch])[punch.pk]['role'], 'out')
        evening = PunchLog.objects.get(emp_code='6402', punched_at=at(5, 20))
        self.assertEqual(services.classify_punches([evening])[evening.pk]['role'], 'in')

    def test_rebuilding_one_night_shift_day_is_right_too(self):
        times = []
        for night in range(1, 6):
            times += [at(night, 20), at(night + 1, 8)]
        self.punch('6402', *times)
        AttendanceDay.objects.filter(worker=self.night).delete()
        services.rebuild_days(self.night, datetime.date(2001, 3, 3), datetime.date(2001, 3, 3))     # that day alone
        row = AttendanceDay.objects.get(worker=self.night, date=datetime.date(2001, 3, 3))
        self.assertEqual((row.in_time, row.out_time), (at(3, 20), at(4, 8)))

    def test_a_person_page_of_a_night_worker_files_punches_under_the_right_days(self):
        times = []
        for night in range(1, 6):
            times += [at(night, 20), at(night + 1, 8)]
        self.punch('6402', *times)
        logs = services.punches_by_session_day(self.night, datetime.date(2001, 3, 3), datetime.date(2001, 3, 3))
        self.assertEqual([p.punched_at for p in logs[datetime.date(2001, 3, 3)]], [at(3, 20), at(4, 8)])

    def test_unknown_codes_are_read_from_their_whole_day_too(self):
        self.punch('7778', at(4, 8, 15), at(4, 20, 1), at(5, 8, 2), at(5, 20, 1))
        punch = PunchLog.objects.get(emp_code='7778', punched_at=at(5, 20, 1))
        self.assertEqual(services.classify_punches([punch])[punch.pk]['role'], 'out')
