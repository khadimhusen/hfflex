"""PDF downloads of the attendance screens: Daily, Month Sheet, Person, Shift Roster, Punch Log."""
import datetime
import re

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from attendance import pdfs, services
from attendance.models import PunchLog
from employee.models import Department, Worker

PUNCHES = '/api/attendance/punches/'
DAYS = '/api/attendance/days/'
D = datetime.date(2001, 3, 5)


def at(day, hour, minute=0):
    return datetime.datetime.combine(datetime.date(2001, 3, day), datetime.time(hour, minute))


class PdfBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('pdfstaff', 'a@example.com', 'x', is_staff=True)
        cls.viewer = User.objects.create_user('pdfviewer', 'b@example.com', 'x')
        Department.objects.create(department_name='attendance_view_only').user.add(cls.viewer)
        cls.plain = User.objects.create_user('pdfplain', 'c@example.com', 'x')
        cls.worker = Worker.objects.create(worker_name='PDF WORKER', emp_code='6701', date_of_join=datetime.date(2000, 1, 1))
        cls.other = Worker.objects.create(worker_name='PDF OTHER', emp_code='6702', date_of_join=datetime.date(2000, 1, 1))
        services.record_punches([{'emp_code': '6701', 'punched_at': at(5, 8)}, {'emp_code': '6701', 'punched_at': at(5, 17, 30)},
                                 {'emp_code': '6702', 'punched_at': at(5, 9)}, {'emp_code': '7770', 'punched_at': at(5, 10)}])
        services.assign_shift([cls.worker], D, datetime.date(2001, 3, 11), '1st')

    def client_for(self, user):
        api = APIClient()
        api.force_authenticate(user)
        return api


class ReportContentTests(PdfBase):
    """What goes into each PDF, before it is drawn."""

    def rows(self, report, section=0):
        return report['sections'][section]['rows']

    def mine(self, report, section=0, column=1):
        return [r for r in self.rows(report, section) if r[column] in ('PDF WORKER', 'PDF OTHER')]

    def test_daily_shows_the_day_with_its_times_and_hours(self):
        report = pdfs.daily_report(D, search='pdf worker')
        (row,) = self.rows(report)
        self.assertEqual(row[:9], ['6701', 'PDF WORKER', 'Present', '1st', '08:00', '', '', '', '17:30'])
        self.assertEqual((row[9], row[10]), ('9:30', '1:30'))
        self.assertIn('Daily Attendance - Monday, 05/03/2001', report['title'])
        self.assertEqual(report['filename'], 'attendance_daily_2001-03-05.pdf')

    def test_daily_shows_when_the_break_began_and_ended(self):
        services.record_punches([{'emp_code': '6702', 'punched_at': at(6, h, m)}
                                 for h, m in ((8, 0), (12, 30), (13, 15), (17, 30))])
        report = pdfs.daily_report(datetime.date(2001, 3, 6), search='pdf other')
        section = report['sections'][0]
        self.assertEqual(section['header'][4:9], ['In', 'Break On', 'Break Off', 'Break Time', 'Out'])
        self.assertEqual(section['rows'][0][4:9], ['08:00', '12:30', '13:15', '0:45', '17:30'])
        self.assertEqual((len(section['header']), sum(section['widths'])), (12, 277))

    def test_daily_follows_the_status_filter(self):
        names = [r[1] for r in self.mine(pdfs.daily_report(D, status='review', search='pdf'))]
        self.assertEqual(names, ['PDF OTHER'])                             # one punch only

    def test_month_has_a_column_for_every_day_and_the_totals(self):
        report = pdfs.month_report(2001, 3, search='pdf worker')
        section = report['sections'][0]
        self.assertEqual(len(section['header']), 2 + 31 + 7 + 3)
        (row,) = section['rows']
        self.assertEqual((row[0], row[1], row[2 + 4]), ('6701', 'PDF WORKER', 'P'))          # the 5th
        self.assertEqual(row[-1], '1')
        self.assertLessEqual(sum(section['widths']), 277)

    def test_person_has_the_days_and_the_punch_log(self):
        report = pdfs.person_report(self.worker, 2001, 3)
        days, log = self.rows(report, 0), self.rows(report, 1)
        self.assertEqual(len(days), 31)
        fifth = days[4]
        self.assertEqual((fifth[0], fifth[2], fifth[3], fifth[4], fifth[8]), ('05/03', 'Present', '1st', '08:00', '17:30'))
        self.assertEqual([(r[2], r[3]) for r in log], [('08:00', 'In'), ('17:30', 'Out')])
        self.assertIn('PDF WORKER (6701)', report['title'])

    def test_person_can_show_one_kind_of_day(self):
        report = pdfs.person_report(self.worker, 2001, 3, show='present')
        self.assertEqual([r[0] for r in self.rows(report)], ['05/03'])
        self.assertEqual(len(self.rows(report, 1)), 2)                      # the log stays whole

    def test_roster_on_a_date_says_why(self):
        report = pdfs.roster_report(D, search='pdf')
        got = {r[1]: (r[2], r[3]) for r in self.rows(report)}
        self.assertEqual(got['PDF WORKER'], ('1st', 'Assigned 05/03/2001 to 11/03/2001'))
        self.assertEqual(got['PDF OTHER'], ('-', 'Not set'))

    def test_assignments_can_be_for_one_worker(self):
        report = pdfs.assignments_report(self.worker)
        (row,) = self.rows(report)
        self.assertEqual(row[:4], ['6701', 'PDF WORKER', '05/03/2001', '11/03/2001'])
        self.assertEqual(self.rows(pdfs.assignments_report(self.other)), [])

    def test_punch_log_has_related_and_shift_and_marks_unknown_codes(self):
        queryset = PunchLog.objects.filter(punched_at__date=D)
        report = pdfs.punch_report(queryset, {'From': '2001-03-05'})
        rows = {(r[1], r[0][-5:]): r for r in self.rows(report)}
        self.assertEqual(rows[('6701', '17:30')][2:5], ['PDF WORKER', '1st', 'Out'])
        self.assertEqual(rows[('7770', '10:00')][2], 'Unknown code')
        self.assertIn('4 punches', report['lines'][0])
        self.assertEqual(report['lines'][1], 'From: 05/03/2001')

    def test_a_very_long_log_is_cut_and_says_so(self):
        limit, pdfs.PUNCH_LIMIT = pdfs.PUNCH_LIMIT, 2
        try:
            report = pdfs.punch_report(PunchLog.objects.filter(punched_at__date=D), {})
        finally:
            pdfs.PUNCH_LIMIT = limit
        self.assertEqual(len(self.rows(report)), 2)
        self.assertIn('Only the newest 2 of 4', report['lines'][0])


class DownloadTests(PdfBase):
    def urls(self):
        return {
            DAYS + 'daily-pdf/?date=2001-03-05': 'attendance_daily_2001-03-05.pdf',
            DAYS + 'month-pdf/?month=2001-03': 'attendance_month_2001-03.pdf',
            DAYS + f'person-pdf/?worker={self.worker.pk}&month=2001-03': 'attendance_6701_2001-03.pdf',
            DAYS + 'shifts-pdf/?date=2001-03-05': 'shift_roster_2001-03-05.pdf',
            DAYS + 'shifts-pdf/?tab=all': 'shift_assignments.pdf',
            PUNCHES + 'pdf/?date_from=2001-03-05&date_to=2001-03-05': 'punch_log_2001-03-05_2001-03-05.pdf',
        }

    def test_every_screen_downloads_a_pdf(self):
        api = self.client_for(self.staff)
        for url, name in self.urls().items():
            reply = api.get(url)
            self.assertEqual(reply.status_code, 200, url)
            self.assertEqual(reply['Content-Type'], 'application/pdf')
            self.assertEqual(reply['Content-Disposition'], f'attachment; filename="{name}"')
            self.assertTrue(reply.content.startswith(b'%PDF'), url)
            self.assertGreater(len(reply.content), 1500, url)

    def test_view_only_users_may_download_and_others_may_not(self):
        viewer, plain = self.client_for(self.viewer), self.client_for(self.plain)
        for url in self.urls():
            self.assertEqual(viewer.get(url).status_code, 200, url)
            self.assertIn(plain.get(url).status_code, (403, 404), url)

    def test_the_classic_site_session_opens_them_too(self):
        self.client.force_login(self.staff)
        for url in self.urls():
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_bad_input_is_refused(self):
        api = self.client_for(self.staff)
        for url in (DAYS + 'daily-pdf/', DAYS + 'month-pdf/?month=soon', DAYS + 'person-pdf/?month=2001-03',
                    DAYS + 'person-pdf/?worker=0&month=2001-03', DAYS + 'shifts-pdf/?tab=all&worker=0'):
            self.assertEqual(api.get(url).status_code, 400, url)

    def test_empty_screens_still_make_a_pdf(self):
        api = self.client_for(self.staff)
        for url in (DAYS + 'daily-pdf/?date=1990-01-01', DAYS + 'month-pdf/?month=1990-01&q=nobody',
                    PUNCHES + 'pdf/?search=nobody-at-all'):
            self.assertEqual(api.get(url).status_code, 200, url)

    def test_a_hindi_name_does_not_break_it(self):
        Worker.objects.create(worker_name='रवि कुमार', emp_code='6703', date_of_join=datetime.date(2000, 1, 1))
        self.assertEqual(self.client_for(self.staff).get(DAYS + 'daily-pdf/?date=2001-03-05').status_code, 200)


class ClassicPageButtonTests(PdfBase):
    """Each classic page's PDF button points at a download that works, with the page's own filters."""

    def test_every_page_has_a_working_pdf_button(self):
        self.client.force_login(self.viewer)                     # view-only users get the button too
        pages = ['/attendance/?date=2001-03-05&q=pdf&status=present', '/attendance/month/?month=2001-03&q=pdf',
                 f'/attendance/person/?worker={self.worker.pk}&month=2001-03&show=present',
                 '/attendance/shifts/?date=2001-03-05&q=pdf', f'/attendance/shifts/?tab=all&worker={self.worker.pk}',
                 '/attendance/shifts/?tab=all',
                 '/attendance/punches/?search=pdf&date_from=2001-03-05&date_to=2001-03-05&hide_deleted=1']
        for page in pages:
            html = self.client.get(page).content.decode()
            links = [h.replace('&amp;', '&') for h in re.findall(r'href="(/api/attendance/[^"]*pdf/[^"]*)"', html)]
            self.assertEqual(len(links), 1, page)
            reply = self.client.get(links[0])
            self.assertEqual((reply.status_code, reply['Content-Type']), (200, 'application/pdf'), links[0])
