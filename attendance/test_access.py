"""Who may use worker attendance: HR, and the users of the 'attendance' department (attendance only)."""
import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from attendance.templatetags.attendance_tags import can_see_attendance
from crm.querysets import can_use_attendance, is_hr
from crm.views_dashboard import me_payload
from employee.models import Department, Worker

PUNCHES = '/api/attendance/punches/'
DAYS = '/api/attendance/days/'
HOLIDAYS = '/api/holidays/holidays/'


class AttendanceDepartmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.member = User.objects.create_user('acmember', 'a@example.com', 'x')
        cls.plain = User.objects.create_user('acother', 'b@example.com', 'x')
        cls.department = Department.objects.create(department_name='Attendance')        # the name is not case-sensitive
        cls.department.user.add(cls.member)
        cls.worker = Worker.objects.create(worker_name='AC WORKER', emp_code='6501', date_of_join=datetime.date(2000, 1, 1))

    def client_for(self, user):
        api = APIClient()
        api.force_authenticate(user)
        return api

    def test_a_member_may_use_it_and_a_plain_user_may_not(self):
        self.assertTrue(can_use_attendance(self.member))
        self.assertFalse(can_use_attendance(self.plain))
        self.assertTrue(can_see_attendance(self.member))
        self.assertFalse(can_see_attendance(self.plain))

    def test_a_member_is_not_hr(self):
        self.assertFalse(is_hr(self.member))

    def test_the_api_opens_for_a_member_only(self):
        member, plain = self.client_for(self.member), self.client_for(self.plain)
        for url in (PUNCHES, DAYS + 'people/', DAYS + 'roster/?date=2001-03-05', DAYS + 'month/?month=2001-03'):
            self.assertEqual(member.get(url).status_code, 200, url)
            self.assertIn(plain.get(url).status_code, (403, 404), url)

    def test_a_member_can_correct_attendance(self):
        reply = self.client_for(self.member).post(PUNCHES, {'worker': self.worker.pk, 'punched_at': '2001-03-05T08:00:00'},
                                                 format='json')
        self.assertEqual(reply.status_code, 201, reply.content)

    def test_a_member_does_not_get_the_rest_of_hr(self):
        modules = me_payload(self.member)['modules']
        self.assertEqual((modules['attendance'], modules['recruitment']), (True, False))
        self.assertFalse(me_payload(self.member)['is_hr'])
        reply = self.client_for(self.member).post(HOLIDAYS, {'date': '2001-03-05', 'name': 'x'}, format='json')
        self.assertIn(reply.status_code, (403, 404))

    def test_the_menu_flag_is_off_for_a_plain_user(self):
        self.assertFalse(me_payload(self.plain)['modules']['attendance'])

    def test_the_classic_pages_open_for_a_member_only(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get('/attendance/').status_code, 200)
        self.client.force_login(self.plain)
        self.assertEqual(self.client.get('/attendance/').status_code, 403)

    def test_taking_a_user_out_of_the_department_takes_the_access_away(self):
        self.department.user.remove(self.member)
        self.assertFalse(can_use_attendance(self.member))

    def test_an_inactive_user_has_no_access(self):
        User.objects.filter(pk=self.member.pk).update(is_active=False)
        self.member.refresh_from_db()
        self.assertFalse(can_use_attendance(self.member))

    def test_hr_and_staff_still_have_it(self):
        hr = User.objects.create_user('achr', 'c@example.com', 'x')
        Department.objects.create(department_name='hr').user.add(hr)
        staff = User.objects.create_user('acstaff', 'd@example.com', 'x', is_staff=True)
        self.assertTrue(can_use_attendance(hr) and can_use_attendance(staff))
