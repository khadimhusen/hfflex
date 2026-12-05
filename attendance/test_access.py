"""Who may use worker attendance: HR, and the users of the 'attendance' department (attendance only)."""
import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from attendance import services
from attendance.models import AttendanceDay, PunchLog, ShiftAssignment
from attendance.templatetags.attendance_tags import can_see_attendance
from crm.querysets import can_use_attendance, can_view_attendance, is_hr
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


class ViewOnlyDepartmentTests(TestCase):
    """The 'attendance_view_only' department reads everything and changes nothing."""

    @classmethod
    def setUpTestData(cls):
        cls.viewer = User.objects.create_user('voviewer', 'a@example.com', 'x')
        cls.editor = User.objects.create_user('voeditor', 'b@example.com', 'x')
        cls.department = Department.objects.create(department_name='attendance_view_only')
        cls.department.user.add(cls.viewer)
        Department.objects.create(department_name='attendance').user.add(cls.editor)
        cls.worker = Worker.objects.create(worker_name='VO WORKER', emp_code='6601', date_of_join=datetime.date(2000, 1, 1))
        services.record_punches([{'emp_code': '6601', 'punched_at': datetime.datetime(2001, 3, 5, 8, 0)},
                                 {'emp_code': '6601', 'punched_at': datetime.datetime(2001, 3, 5, 17, 0)},
                                 {'emp_code': '7776', 'punched_at': datetime.datetime(2001, 3, 5, 9, 0)}])
        cls.punch = PunchLog.objects.get(emp_code='6601', punched_at=datetime.datetime(2001, 3, 5, 17, 0))
        services.assign_shift([cls.worker], datetime.date(2001, 3, 5), datetime.date(2001, 3, 11), '1st')
        cls.entry = ShiftAssignment.objects.get(worker=cls.worker)
        cls.day = AttendanceDay.objects.get(worker=cls.worker, date=datetime.date(2001, 3, 5))

    def api(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def snapshot(self):
        return (list(PunchLog.objects.filter(emp_code__in=['6601', '7776']).order_by('pk')
                     .values_list('pk', 'worker_id', 'ignored', 'role')),
                list(AttendanceDay.objects.filter(worker=self.worker).values_list('pk', 'status', 'is_manual', 'shift')),
                list(ShiftAssignment.objects.filter(worker=self.worker).values_list('pk', 'shift')),
                Worker.objects.get(pk=self.worker.pk).default_shift, Worker.objects.get(pk=self.worker.pk).emp_code)

    def test_what_the_user_may_do(self):
        self.assertTrue(can_view_attendance(self.viewer))
        self.assertFalse(can_use_attendance(self.viewer))
        me = me_payload(self.viewer)
        self.assertEqual((me['modules']['attendance'], me['can_edit_attendance'], me['modules']['recruitment']),
                         (True, False, False))
        self.assertTrue(me_payload(self.editor)['can_edit_attendance'])

    def test_every_reading_address_opens(self):
        viewer = self.api(self.viewer)
        for url in (PUNCHES, PUNCHES + f'{self.punch.pk}/', PUNCHES + 'unmatched/', DAYS, DAYS + 'people/',
                    DAYS + 'roster/?date=2001-03-05', DAYS + 'month/?month=2001-03',
                    DAYS + 'month-excel/?month=2001-03', DAYS + f'person/?worker={self.worker.pk}&month=2001-03',
                    DAYS + 'shifts-on/?date=2001-03-05', DAYS + 'shift-ranges/'):
            self.assertEqual(viewer.get(url).status_code, 200, url)

    def test_nothing_can_be_changed_through_the_api(self):
        before = self.snapshot()
        viewer = self.api(self.viewer)
        worker, p, day = self.worker.pk, self.punch.pk, self.day.pk
        attempts = [
            viewer.post(PUNCHES, {'worker': worker, 'punched_at': '2001-03-06T08:00:00'}, format='json'),
            viewer.delete(PUNCHES + f'{p}/'),
            viewer.post(PUNCHES + f'{p}/restore/'),
            viewer.post(PUNCHES + f'{p}/set-role/', {'role': 'other'}, format='json'),
            viewer.post(PUNCHES + 'assign-code/', {'emp_code': '7776', 'worker': worker, 'replace': True}, format='json'),
            viewer.post(PUNCHES + 'fetch-now/', {}, format='json'),
            viewer.post(PUNCHES + 'relink/'),
            viewer.post(PUNCHES + 'bulk/', {'rows': [{'emp_code': '6601', 'punched_at': '2001-03-07T08:00:00'}]}, format='json'),
            viewer.post(PUNCHES + 'import-csv/', {}, format='multipart'),
            viewer.post(DAYS, {'worker': worker, 'date': '2001-03-06', 'status': 'leave'}, format='json'),
            viewer.patch(DAYS + f'{day}/', {'status': 'absent'}, format='json'),
            viewer.delete(DAYS + f'{day}/'),
            viewer.post(DAYS + 'mark-absent/?date=2001-03-06'),
            viewer.post(DAYS + 'rebuild/?date_from=2001-03-05&date_to=2001-03-06'),
            viewer.post(DAYS + 'set-shift/', {'worker': worker, 'shift': '2nd'}, format='json'),
            viewer.post(DAYS + 'assign-shift/', {'workers': [worker], 'from_date': '2001-03-12', 'to_date': '2001-03-13',
                                                 'shift': '2nd'}, format='json'),
            viewer.post(DAYS + 'remove-shift-range/', {'id': self.entry.pk}, format='json'),
        ]
        for number, reply in enumerate(attempts):
            self.assertIn(reply.status_code, (403, 404, 405), f'attempt {number}: {reply.status_code}')
        self.assertEqual(self.snapshot(), before)

    def test_the_classic_pages_read_but_do_not_change(self):
        before = self.snapshot()
        self.client.force_login(self.viewer)
        for url in ('/attendance/', '/attendance/?date=2001-03-05', f'/attendance/person/?worker={self.worker.pk}&month=2001-03',
                    '/attendance/month/?month=2001-03', '/attendance/shifts/', '/attendance/shifts/?tab=all',
                    '/attendance/punches/', '/attendance/punches/unknown/'):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        w, p = self.worker.pk, self.punch.pk
        for url in (f'/attendance/day/{w}/2001-03-05/', '/attendance/shifts/give/', '/attendance/punches/new/',
                    '/attendance/punches/import/', '/attendance/punches/fetch/', '/attendance/punches/assign-code/?code=7776'):
            self.assertEqual(self.client.get(url).status_code, 403, url)
        for url, data in ((f'/attendance/punches/{p}/delete/', {}), (f'/attendance/punches/{p}/role/', {'role': 'other'}),
                          ('/attendance/punches/relink/', {}), ('/attendance/mark-absent/', {'date': '2001-03-06'}),
                          (f'/attendance/day/{w}/2001-03-05/mark/', {'status': 'leave'}),
                          (f'/attendance/day/{w}/2001-03-05/clear/', {}),
                          ('/attendance/person/shift/', {'worker': w, 'shift': '2nd'}),
                          (f'/attendance/shifts/{self.entry.pk}/remove/', {})):
            self.assertEqual(self.client.post(url, data).status_code, 403, url)
        self.assertEqual(self.snapshot(), before)

    def test_the_classic_pages_offer_no_change_buttons(self):
        def page(user, url):
            self.client.force_login(user)
            return self.client.get(url).content.decode()

        for url, offered in (('/attendance/punches/?search=VO+WORKER', ('Add punch', 'Fetch now', 'Import CSV',
                                                                       'Delete this punch', 'This punch counts as')),
                             ('/attendance/?date=2001-03-05', ('Mark remaining absent', 'Edit times and remarks')),
                             ('/attendance/shifts/?tab=all', ('Give a shift', 'Remove this entry')),
                             ('/attendance/punches/unknown/', ('Relink punches', 'Give to a worker')),
                             (f'/attendance/person/?worker={self.worker.pk}&month=2001-03', ('Mark or edit this day',))):
            editor, viewer = page(self.editor, url), page(self.viewer, url)
            for text in offered:
                self.assertIn(text, editor, f'{url}: editor should see {text}')
                self.assertNotIn(text, viewer, f'{url}: viewer should not see {text}')

    def test_someone_in_both_departments_may_change(self):
        Department.objects.get(department_name='attendance').user.add(self.viewer)
        self.assertTrue(can_use_attendance(self.viewer))

    def test_a_user_in_neither_sees_nothing(self):
        nobody = User.objects.create_user('vonobody', 'c@example.com', 'x')
        self.assertFalse(can_view_attendance(nobody))
        self.assertIn(self.api(nobody).get(PUNCHES).status_code, (403, 404))
