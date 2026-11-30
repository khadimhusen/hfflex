"""The eTimeOffice client. Nothing here touches the network or a real login: the HTTP call is replaced
and the settings are made-up values."""
import base64
import datetime
import os
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

import requests
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from attendance import etimeoffice
from attendance.models import AttendanceDay, PunchLog
from employee.models import Worker

FAKE = {'ETIMEOFFICE_CORPORATE_ID': 'ACME', 'ETIMEOFFICE_USERNAME': 'someone', 'ETIMEOFFICE_PASSWORD': 'pa:ss word'}


def reply(payload=None, status=200, bad_json=False):
    response = mock.Mock(status_code=status)
    if bad_json:
        response.json.side_effect = ValueError('no json')
    else:
        response.json.return_value = payload
    return response


def punches(*items):
    return {'Error': False, 'Msg': 'Success', 'IsAdmin': True, 'PunchData': [
        {'Name': 'X', 'Empcode': code, 'PunchDate': when, 'M_Flag': None, 'mcid': machine}
        for code, when, machine in items]}


@mock.patch.dict(os.environ, FAKE)
class ClientTests(SimpleTestCase):
    def test_the_login_is_base64_of_corporate_user_password_true(self):
        header = etimeoffice.auth_header('support', 'support', 'support@1')
        self.assertEqual(header, 'Basic ' + base64.b64encode(b'support:support:support@1:true').decode())

    def test_a_password_with_a_colon_is_kept_whole(self):
        header = etimeoffice.auth_header(*etimeoffice.credentials())
        self.assertEqual(base64.b64decode(header[6:]).decode(), 'ACME:someone:pa:ss word:true')

    def test_the_date_format_is_the_apis(self):
        self.assertEqual(etimeoffice.api_date(datetime.datetime(2026, 1, 1, 1, 0)), '01/01/2026_01:00')
        self.assertEqual(etimeoffice.api_date(datetime.datetime(2026, 12, 31, 23, 59)), '31/12/2026_23:59')

    def test_a_long_range_is_asked_for_a_week_at_a_time(self):
        start = datetime.datetime(2026, 11, 1)
        end = datetime.datetime(2026, 11, 20, 12, 0)
        pieces = etimeoffice.windows(start, end)
        self.assertEqual(pieces[0], (start, datetime.datetime(2026, 11, 8)))
        self.assertEqual(pieces[-1][1], end)
        self.assertTrue(all(a < b for a, b in pieces))
        self.assertTrue(all(pieces[i][1] == pieces[i + 1][0] for i in range(len(pieces) - 1)))        # no gaps
        self.assertEqual(len(pieces), 3)

    def test_a_short_range_is_one_request(self):
        start = datetime.datetime(2026, 11, 1)
        self.assertEqual(etimeoffice.windows(start, datetime.datetime(2026, 11, 3)), [(start, datetime.datetime(2026, 11, 3))])

    def test_the_default_start_is_the_beginning_of_a_day(self):
        now = datetime.datetime(2026, 11, 29, 15, 42)
        self.assertEqual(etimeoffice.default_start(2, now), datetime.datetime(2026, 11, 27, 0, 0))
        self.assertEqual(etimeoffice.default_start(0, now), datetime.datetime(2026, 11, 29, 0, 0))


class SettingsTests(SimpleTestCase):
    def test_missing_settings_are_named_and_no_value_is_shown(self):
        with mock.patch.dict(os.environ, {'ETIMEOFFICE_USERNAME': 'someone'}, clear=False), \
                mock.patch.object(etimeoffice, 'ENV_FILE', Path(tempfile.gettempdir()) / 'no-such-file.env'):
            os.environ.pop('ETIMEOFFICE_CORPORATE_ID', None)
            os.environ.pop('ETIMEOFFICE_PASSWORD', None)
            with self.assertRaises(etimeoffice.EtimeofficeError) as caught:
                etimeoffice.credentials()
        text = str(caught.exception)
        self.assertIn('ETIMEOFFICE_CORPORATE_ID', text)
        self.assertIn('ETIMEOFFICE_PASSWORD', text)
        self.assertNotIn('ETIMEOFFICE_USERNAME', text)
        self.assertNotIn('someone', text)

    def test_the_settings_can_come_from_the_env_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('SECRET_KEY=abc\nETIMEOFFICE_CORPORATE_ID="ACME"\nETIMEOFFICE_USERNAME=someone\n'
                            "ETIMEOFFICE_PASSWORD='from file'\n", encoding='utf-8')
            with mock.patch.object(etimeoffice, 'ENV_FILE', path), mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(etimeoffice.credentials(), ('ACME', 'someone', 'from file'))

    def test_the_environment_wins_over_the_env_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('ETIMEOFFICE_USERNAME=from-file\n', encoding='utf-8')
            with mock.patch.object(etimeoffice, 'ENV_FILE', path), mock.patch.dict(os.environ, FAKE):
                self.assertEqual(etimeoffice.read_setting('ETIMEOFFICE_USERNAME'), 'someone')


class ReplyTests(SimpleTestCase):
    def test_a_punch_reply_becomes_rows_with_the_machine(self):
        rows = etimeoffice.punch_rows(punches(('0001', '01/01/2026 15:58:00', '3'), ('0002', '01/01/2026 16:00:00', None)))
        self.assertEqual(rows, [{'emp_code': '0001', 'punched_at': '01/01/2026 15:58:00', 'device': '3'},
                                {'emp_code': '0002', 'punched_at': '01/01/2026 16:00:00', 'device': ''}])

    def test_a_plain_list_of_punches_is_understood_too(self):
        rows = etimeoffice.punch_rows([{'Empcode': '0001', 'PunchDate': '01/01/2026 09:00:00'}])
        self.assertEqual(rows, [{'emp_code': '0001', 'punched_at': '01/01/2026 09:00:00', 'device': ''}])

    def test_no_punches_is_an_empty_answer(self):
        self.assertEqual(etimeoffice.punch_rows({'Error': False, 'Msg': 'Success', 'PunchData': None}), [])
        self.assertEqual(etimeoffice.punch_rows([]), [])

    def test_no_record_found_is_not_a_failure(self):
        self.assertEqual(etimeoffice.punch_rows({'Error': True, 'Msg': 'No Record Found', 'PunchData': None}), [])

    def test_an_error_reply_is_a_failure_with_its_message(self):
        with self.assertRaises(etimeoffice.EtimeofficeError) as caught:
            etimeoffice.punch_rows({'Error': True, 'Msg': 'Invalid Credentials'})
        self.assertIn('Invalid Credentials', str(caught.exception))

    def test_something_else_is_refused(self):
        with self.assertRaises(etimeoffice.EtimeofficeError):
            etimeoffice.punch_rows('hello')


@mock.patch.dict(os.environ, FAKE)
class FetchTests(SimpleTestCase):
    START, END = datetime.datetime(2026, 11, 28, 0, 0), datetime.datetime(2026, 11, 29, 9, 30)

    def test_it_asks_for_the_right_page_with_the_login_and_dates(self):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(punches())) as get:
            etimeoffice.fetch_punches(self.START, self.END, 'ALL')
        (url,), kwargs = get.call_args
        self.assertEqual(url, 'https://api.etimeoffice.com/api/DownloadPunchDataMCID')
        self.assertEqual(kwargs['params'], {'Empcode': 'ALL', 'FromDate': '28/11/2026_00:00', 'ToDate': '29/11/2026_09:30'})
        self.assertTrue(kwargs['headers']['Authorization'].startswith('Basic '))
        self.assertEqual(kwargs['headers']['Content-Type'], 'application/json')
        self.assertGreater(kwargs['timeout'], 0)
        self.assertNotIn('pa:ss word', url + str(kwargs['params']))                 # the password is never in the address

    def test_a_refused_login_has_a_clear_message_without_the_login(self):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(status=401)):
            with self.assertRaises(etimeoffice.EtimeofficeError) as caught:
                etimeoffice.fetch_punches(self.START, self.END)
        self.assertIn('refused the login', str(caught.exception))
        self.assertNotIn('pa:ss word', str(caught.exception))

    def test_other_http_errors_are_reported_with_the_status(self):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(status=500)):
            with self.assertRaisesRegex(etimeoffice.EtimeofficeError, 'HTTP 500'):
                etimeoffice.fetch_punches(self.START, self.END)

    def test_no_connection_is_reported_without_the_login(self):
        boom = requests.ConnectionError('https://user:secret@host failed')
        with mock.patch.object(etimeoffice.requests, 'get', side_effect=boom):
            with self.assertRaises(etimeoffice.EtimeofficeError) as caught:
                etimeoffice.fetch_punches(self.START, self.END)
        self.assertIn('Could not reach eTimeOffice', str(caught.exception))
        self.assertNotIn('secret', str(caught.exception))

    def test_an_unreadable_reply_is_reported(self):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(bad_json=True)):
            with self.assertRaisesRegex(etimeoffice.EtimeofficeError, 'could not be read'):
                etimeoffice.fetch_punches(self.START, self.END)

    def test_without_a_login_nothing_is_sent(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(etimeoffice, 'ENV_FILE', Path(tempfile.gettempdir()) / 'no-such-file.env'), \
                mock.patch.object(etimeoffice.requests, 'get') as get:
            with self.assertRaises(etimeoffice.EtimeofficeError):
                etimeoffice.fetch_punches(self.START, self.END)
        get.assert_not_called()


@mock.patch.dict(os.environ, FAKE)
class SyncTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.worker = Worker.objects.create(worker_name='ETO WORKER', emp_code='5701', date_of_join=datetime.date(2000, 1, 1))

    def run_sync(self, payload, **kwargs):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(payload)):
            return etimeoffice.sync(datetime.datetime(2001, 3, 5), datetime.datetime(2001, 3, 6), **kwargs)

    def eto_payload(self):
        return punches(('05701', '05/03/2001 08:00:00', '3'), ('05701', '05/03/2001 17:30:00', '3'),
                       ('09999', '05/03/2001 08:05:00', '3'))

    def test_punches_are_stored_for_the_worker_and_the_day_is_built(self):
        result = self.run_sync(self.eto_payload())
        self.assertEqual((result['received'], result['created'], result['unmatched']), (3, 3, 1))
        stored = PunchLog.objects.filter(worker=self.worker)
        self.assertEqual(stored.count(), 2)
        self.assertEqual({(p.source, p.device) for p in stored}, {('etimeoffice', '3')})
        row = AttendanceDay.objects.get(worker=self.worker, date=datetime.date(2001, 3, 5))
        self.assertEqual((row.status, row.worked_minutes), (AttendanceDay.PRESENT, 570))

    def test_running_it_twice_adds_nothing(self):
        self.run_sync(self.eto_payload())
        again = self.run_sync(self.eto_payload())
        self.assertEqual((again['created'], again['duplicates']), (0, 3))
        self.assertEqual(PunchLog.objects.filter(worker=self.worker).count(), 2)

    def test_a_dry_run_fetches_but_saves_nothing(self):
        before = PunchLog.objects.filter(source='etimeoffice').count()
        result = self.run_sync(self.eto_payload(), save=False)
        self.assertEqual(result, {'received': 3})
        self.assertEqual(PunchLog.objects.filter(source='etimeoffice').count(), before)

    def test_a_backwards_range_is_refused(self):
        with self.assertRaises(etimeoffice.EtimeofficeError):
            etimeoffice.sync(datetime.datetime(2001, 3, 6), datetime.datetime(2001, 3, 5))

    def test_a_long_range_makes_one_request_per_week(self):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(punches())) as get:
            etimeoffice.sync(datetime.datetime(2001, 3, 1), datetime.datetime(2001, 3, 20))
        self.assertEqual(get.call_count, 3)


@mock.patch.dict(os.environ, FAKE)
class CommandTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.worker = Worker.objects.create(worker_name='ETO WORKER', emp_code='5701', date_of_join=datetime.date(2000, 1, 1))

    def run_command(self, *args, payload=None):
        out, err = StringIO(), StringIO()
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(payload or punches())):
            call_command('sync_etimeoffice', *args, stdout=out, stderr=err)
        return out.getvalue()

    def test_it_reports_what_it_stored(self):
        now = datetime.datetime.now().replace(microsecond=0)
        when = (now - datetime.timedelta(hours=3)).strftime('%d/%m/%Y %H:%M:%S')
        text = self.run_command(payload=punches(('5701', when, '1')))
        self.assertIn('1 fetched, 1 new', text)
        self.assertTrue(PunchLog.objects.filter(worker=self.worker, source='etimeoffice').exists())

    def test_dry_run_saves_nothing(self):
        before = PunchLog.objects.filter(source='etimeoffice').count()
        text = self.run_command('--dry-run', payload=punches(('5701', '05/03/2001 08:00:00', '1')))
        self.assertIn('Dry run', text)
        self.assertEqual(PunchLog.objects.filter(source='etimeoffice').count(), before)

    def test_a_date_range_is_read_as_day_month_year(self):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(punches())) as get:
            call_command('sync_etimeoffice', '--from', '01/11/2026', '--to', '03/11/2026', stdout=StringIO())
        params = get.call_args.kwargs['params']
        self.assertEqual((params['FromDate'], params['ToDate']), ('01/11/2026_00:00', '03/11/2026_23:59'))

    def test_a_bad_date_is_refused(self):
        with self.assertRaisesRegex(CommandError, 'dd/mm/yyyy'):
            self.run_command('--from', '2026-11-01')

    def test_an_error_from_the_service_becomes_a_command_error(self):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(status=401)):
            with self.assertRaisesRegex(CommandError, 'refused the login'):
                call_command('sync_etimeoffice', stdout=StringIO())

    def test_one_employee_can_be_asked_for(self):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(punches())) as get:
            call_command('sync_etimeoffice', '--empcode', '5701', stdout=StringIO())
        self.assertEqual(get.call_args.kwargs['params']['Empcode'], '5701')


@mock.patch.dict(os.environ, FAKE)
class FetchNowTests(TestCase):
    """The "Fetch now" button: POST punches/fetch-now/."""
    URL = '/api/attendance/punches/fetch-now/'

    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('fnstaff', 'a@example.com', 'x', is_staff=True)
        cls.plain = User.objects.create_user('fnplain', 'b@example.com', 'x')
        cls.worker = Worker.objects.create(worker_name='FN WORKER', emp_code='5801', date_of_join=datetime.date(2000, 1, 1))

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def post(self, body=None, payload=None, api=None):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply(payload or punches())) as get:
            response = (api or self.api).post(self.URL, body or {}, format='json')
        return response, get

    def test_it_fetches_stores_and_reports_the_counts(self):
        when = (datetime.datetime.now() - datetime.timedelta(hours=2)).strftime('%d/%m/%Y %H:%M:%S')
        response, _ = self.post(payload=punches(('5801', when, '2')))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.data['received'], response.data['created']), (1, 1))
        self.assertTrue(PunchLog.objects.filter(worker=self.worker, source='etimeoffice', device='2').exists())

    def test_with_no_dates_it_asks_for_the_last_two_days_up_to_now(self):
        response, get = self.post()
        params = get.call_args.kwargs['params']
        today = datetime.date.today()
        self.assertEqual(params['FromDate'], (today - datetime.timedelta(days=2)).strftime('%d/%m/%Y') + '_00:00')
        self.assertEqual((response.data['date_from'], response.data['date_to']),
                         ((today - datetime.timedelta(days=2)).isoformat(), today.isoformat()))

    def test_dates_can_be_given(self):
        response, get = self.post({'date_from': '2026-11-01', 'date_to': '2026-11-03'})
        params = get.call_args.kwargs['params']
        self.assertEqual((params['FromDate'], params['ToDate']), ('01/11/2026_00:00', '03/11/2026_23:59'))
        self.assertEqual(response.status_code, 200)

    def test_a_range_longer_than_the_limit_is_refused_before_anything_is_fetched(self):
        response, get = self.post({'date_from': '2026-10-01', 'date_to': '2026-11-01'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('at most', str(response.data).lower())
        get.assert_not_called()

    def test_the_limit_itself_is_allowed(self):
        response, _ = self.post({'date_from': '2026-11-01', 'date_to': '2026-11-14'})
        self.assertEqual(response.status_code, 200)

    def test_a_backwards_or_unreadable_range_is_refused(self):
        self.assertEqual(self.post({'date_from': '2026-11-05', 'date_to': '2026-11-01'})[0].status_code, 400)
        self.assertEqual(self.post({'date_from': 'soon'})[0].status_code, 400)

    def test_a_problem_at_eTimeOffice_is_passed_on_as_a_message(self):
        with mock.patch.object(etimeoffice.requests, 'get', return_value=reply({'Error': True, 'Msg': 'Your subscription has been expired.'})):
            response = self.api.post(self.URL, {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('subscription', response.data['detail'])

    def test_a_missing_login_says_what_to_set_up(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(etimeoffice, 'ENV_FILE', Path(tempfile.gettempdir()) / 'no-such-file.env'):
            response = self.api.post(self.URL, {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('ETIMEOFFICE_PASSWORD', response.data['detail'])
        self.assertNotIn('pa:ss word', str(response.data))

    def test_only_staff_can_fetch(self):
        other = APIClient()
        other.force_authenticate(self.plain)
        response, get = self.post(api=other)
        self.assertIn(response.status_code, (403, 404))
        get.assert_not_called()
