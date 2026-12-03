import datetime
from decimal import Decimal
from io import BytesIO

from django.contrib.auth.models import User
from django.test import TestCase
from openpyxl import load_workbook
from rest_framework.test import APIClient

from crm.models import Deal, DealStage, DealStageHistory, Lead, Note
from employee.models import Department
from itemmaster.models import Machine
from usage import reports, services
from usage.models import UsageDay

BEAT = '/api/usage/heartbeat/'
SUMMARY = '/api/usage/summary/'
MARKETING = '/api/usage/marketing/'
T0 = datetime.datetime(2001, 3, 5, 9, 0, 0)               # old dates: nothing real can clash with them
DAY = T0.date()


def item(seconds, page='/leads', module='CRM'):
    return {'page': page, 'module': module, 'seconds': seconds}


def machine_for(user, name='UTEST MACHINE'):
    return Machine.objects.create(machinename=name, max_speed=100, mode_speed=80,
                                  est_date=datetime.date(2020, 1, 1), user=user)


def in_department(user, name):
    Department.objects.get_or_create(department_name=name)[0].user.add(user)


class UsageBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        def user(name, **extra):
            return User.objects.create_user(name, f'{name}@example.com', 'x', first_name=name.title(), **extra)
        cls.ravi = user('utest_ravi')
        cls.anita = user('utest_anita')
        cls.director = user('utest_director')
        in_department(cls.director, 'directors')
        cls.operator = user('UTEST-OP')                       # a machine's own login
        machine_for(cls.operator)
        cls.manager = user('utest_manager')                   # a real person who is linked to a machine
        in_department(cls.manager, 'manager')
        machine_for(cls.manager, name='UTEST GRAVITY')
        cls.boss = User.objects.create_superuser('utest_super', 's@example.com', 'x')

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.ravi)


class WhoIsTrackedTests(UsageBase):
    def test_an_ordinary_user_is_tracked(self):
        self.assertTrue(services.is_tracked(self.ravi))

    def test_a_machine_login_is_not(self):
        self.assertFalse(services.is_tracked(self.operator))
        self.assertIn(self.operator.pk, services.machine_login_ids())

    def test_a_manager_linked_to_a_machine_is_a_person_and_is_tracked(self):
        self.assertTrue(services.is_tracked(self.manager))
        self.assertNotIn(self.manager.pk, services.machine_login_ids())

    def test_a_superuser_linked_to_a_machine_is_tracked(self):
        machine_for(self.boss, name='UTEST BOSS MACHINE')
        self.assertTrue(services.is_tracked(self.boss))

    def test_anonymous_is_not(self):
        from django.contrib.auth.models import AnonymousUser
        self.assertFalse(services.is_tracked(AnonymousUser()))

    def test_the_single_user_check_agrees_with_the_list(self):
        for user in (self.ravi, self.operator, self.manager, self.boss, self.director):
            self.assertEqual(services.is_tracked(user), user.pk not in services.machine_login_ids(), user.username)


class RecordingBeatsTests(UsageBase):
    def beat(self, items, at, user=None):
        return services.record_beat(user or self.ravi, items, now=at)

    def row(self, user=None, day=DAY):
        return UsageDay.objects.get(user=user or self.ravi, date=day)

    def test_the_first_beat_of_a_day_starts_the_row(self):
        result = self.beat([item(50)], T0)
        self.assertEqual(result, {'tracked': True, 'credited': 50})
        row = self.row()
        self.assertEqual((row.active_seconds, row.first_seen, row.last_seen), (50, T0, T0))

    def test_the_first_beat_credits_at_most_a_minute(self):
        self.assertEqual(self.beat([item(120)], T0)['credited'], 60)

    def test_beats_a_minute_apart_add_up(self):
        self.beat([item(55)], T0)
        self.beat([item(60)], T0 + datetime.timedelta(seconds=60))
        self.beat([item(60)], T0 + datetime.timedelta(seconds=120))
        self.assertEqual(self.row().active_seconds, 55 + 60 + 60)

    def test_a_second_tab_cannot_add_time_that_has_not_passed(self):
        self.beat([item(60)], T0)
        # two more tabs report the same minute a second later: only the real elapsed time (+ slack) counts
        again = self.beat([item(60)], T0 + datetime.timedelta(seconds=1))
        self.assertEqual(again['credited'], 11)
        self.assertEqual(self.beat([item(60)], T0 + datetime.timedelta(seconds=1))['credited'], 10)

    def test_a_forged_huge_number_is_capped(self):
        self.beat([item(10)], T0)
        self.assertEqual(self.beat([item(99999)], T0 + datetime.timedelta(hours=3))['credited'], 120)

    def test_modules_and_pages_accumulate(self):
        self.beat([item(30, '/leads', 'CRM'), item(20, '/leads/[id]', 'CRM')], T0)
        self.beat([item(40, '/planning', 'Planning')], T0 + datetime.timedelta(seconds=60))
        row = self.row()
        self.assertEqual(row.modules, {'CRM': 50, 'Planning': 40})
        self.assertEqual(row.pages, {'/leads': 30, '/leads/[id]': 20, '/planning': 40})

    def test_a_capped_beat_is_shared_across_its_pages_in_proportion(self):
        self.beat([item(10)], T0)
        self.beat([item(60, '/a', 'A'), item(60, '/b', 'B')], T0 + datetime.timedelta(seconds=40))   # may add 50
        row = self.row()
        self.assertEqual(row.active_seconds, 10 + 50)
        self.assertEqual(row.modules, {'CRM': 10, 'A': 25, 'B': 25})

    def test_bad_entries_are_dropped_not_fatal(self):
        result = self.beat(['junk', {'seconds': 'x'}, {'seconds': -5}, {'page': '/a'}, item(30)], T0)
        self.assertEqual(result['credited'], 30)
        self.assertEqual(self.beat([], T0 + datetime.timedelta(seconds=60))['credited'], 0)

    def test_at_most_twelve_pages_per_beat(self):
        result = self.beat([item(1, f'/p{i}', 'X') for i in range(40)], T0)
        self.assertEqual(result['credited'], 12)

    def test_a_machine_login_is_never_recorded(self):
        self.assertEqual(self.beat([item(60)], T0, user=self.operator), {'tracked': False, 'credited': 0})
        self.assertFalse(UsageDay.objects.filter(user=self.operator).exists())

    def test_a_new_day_is_a_new_row(self):
        self.beat([item(60)], T0)
        self.beat([item(40)], T0 + datetime.timedelta(days=1))
        self.assertEqual(UsageDay.objects.filter(user=self.ravi).count(), 2)
        self.assertEqual(self.row(day=DAY + datetime.timedelta(days=1)).active_seconds, 40)


class HeartbeatApiTests(UsageBase):
    def test_a_logged_in_user_can_send_a_heartbeat(self):
        data = self.api.post(BEAT, {'items': [item(30)]}, format='json').json()
        self.assertEqual(data['tracked'], True)
        self.assertGreater(data['credited'], 0)

    def test_the_body_must_have_items(self):
        self.assertEqual(self.api.post(BEAT, {}, format='json').status_code, 400)
        self.assertEqual(self.api.post(BEAT, {'items': 'x'}, format='json').status_code, 400)

    def test_a_machine_login_gets_tracked_false(self):
        self.api.force_authenticate(self.operator)
        self.assertEqual(self.api.post(BEAT, {'items': [item(30)]}, format='json').json()['tracked'], False)

    def test_anonymous_is_refused(self):
        self.api.force_authenticate(None)
        self.assertIn(self.api.post(BEAT, {'items': [item(30)]}, format='json').status_code, (401, 403, 404))

    def test_the_me_payload_says_who_is_tracked_and_who_may_see_the_report(self):
        me = lambda user: (self.api.force_authenticate(user), self.api.get('/api/crm/me/').json())[1]
        ravi, op, director = me(self.ravi), me(self.operator), me(self.director)
        self.assertEqual((ravi['track_usage'], ravi['modules']['usage']), (True, False))
        self.assertEqual((op['track_usage'], op['modules']['usage']), (False, False))
        self.assertEqual((director['track_usage'], director['modules']['usage']), (True, True))
        self.assertTrue(me(self.boss)['modules']['usage'])


class ReportAccessTests(UsageBase):
    URLS = [SUMMARY, MARKETING, '/api/usage/excel/']

    def test_only_directors_and_superusers_may_read_it(self):
        for user in (self.ravi, self.manager, self.operator):
            self.api.force_authenticate(user)
            for url in self.URLS:
                self.assertIn(self.api.get(url).status_code, (403, 404), (user.username, url))
        for user in (self.director, self.boss):
            self.api.force_authenticate(user)
            for url in self.URLS:
                self.assertEqual(self.api.get(url).status_code, 200, (user.username, url))

    def test_bad_dates_are_a_clear_error(self):
        self.api.force_authenticate(self.director)
        self.assertEqual(self.api.get(SUMMARY, {'date_from': '05-03-2001'}).status_code, 400)
        self.assertEqual(self.api.get(SUMMARY, {'date_from': '2001-03-05', 'date_to': '2001-03-01'}).status_code, 400)
        self.assertEqual(self.api.get(SUMMARY, {'date_from': '1990-01-01', 'date_to': '2001-03-01'}).status_code, 400)


class SummaryTests(UsageBase):
    def setUp(self):
        super().setUp()
        services.record_beat(self.ravi, [item(60, '/leads', 'CRM')], now=T0)
        services.record_beat(self.ravi, [item(60, '/leads', 'CRM')], now=T0 + datetime.timedelta(seconds=60))
        services.record_beat(self.ravi, [item(50, '/planning', 'Planning')], now=T0 + datetime.timedelta(days=1))
        services.record_beat(self.anita, [item(40, '/deals', 'CRM')], now=T0)
        self.api.force_authenticate(self.director)

    def summary(self, **params):
        data = self.api.get(SUMMARY, {'date_from': '2001-03-05', 'date_to': '2001-03-06', **params}).json()
        return {r['username']: r for r in data['rows']}, data

    def test_totals_days_and_averages(self):
        rows, _ = self.summary()
        ravi = rows['utest_ravi']
        self.assertEqual((ravi['total_seconds'], ravi['active_days'], ravi['average_seconds']), (170, 2, 85))
        self.assertEqual(ravi['top_module'], 'CRM')
        self.assertEqual(ravi['modules'], [{'module': 'CRM', 'seconds': 120}, {'module': 'Planning', 'seconds': 50}])
        self.assertEqual(rows['utest_anita']['total_seconds'], 40)

    def test_the_range_limits_what_is_counted(self):
        rows, _ = self.summary(date_to='2001-03-05')
        self.assertEqual(rows['utest_ravi']['total_seconds'], 120)

    def test_people_with_no_time_are_listed_with_zero(self):
        rows, _ = self.summary()
        self.assertEqual(rows['utest_director']['total_seconds'], 0)
        self.assertIsNone(rows['utest_director']['last_seen'])

    def test_machine_logins_are_left_out(self):
        rows, _ = self.summary()
        self.assertNotIn('UTEST-OP', rows)
        self.assertIn('utest_manager', rows)

    def test_inactive_users_are_left_out(self):
        User.objects.filter(pk=self.anita.pk).update(is_active=False)
        rows, _ = self.summary()
        self.assertNotIn('utest_anita', rows)

    def test_one_persons_days(self):
        data = self.api.get(f'/api/usage/users/{self.ravi.pk}/', {'date_from': '2001-03-05', 'date_to': '2001-03-06'}).json()
        self.assertEqual((data['total_seconds'], data['active_days']), (170, 2))
        self.assertEqual([d['date'] for d in data['days']], ['2001-03-06', '2001-03-05'])        # newest first
        self.assertEqual(data['pages'][0], {'page': '/leads', 'seconds': 120})
        self.assertEqual(data['modules'][0], {'module': 'CRM', 'seconds': 120})

    def test_a_machine_login_has_no_detail_page(self):
        self.assertEqual(self.api.get(f'/api/usage/users/{self.operator.pk}/').status_code, 400)

    def test_who_is_online(self):
        now = datetime.datetime(2001, 3, 5, 9, 2, 0)
        names = [o['name'] for o in reports.online(now=now)]
        self.assertEqual(sorted(names), ['Utest_Anita', 'Utest_Ravi'])
        self.assertEqual(reports.online(now=now + datetime.timedelta(minutes=10)), [])

    def test_the_excel_file(self):
        response = self.api.get('/api/usage/excel/', {'date_from': '2001-03-05', 'date_to': '2001-03-06'})
        self.assertIn('spreadsheetml', response['Content-Type'])
        self.assertIn('screen_time_20010305_20010306.xlsx', response['Content-Disposition'])
        book = load_workbook(BytesIO(response.content))
        self.assertEqual(book.sheetnames, ['Screen time', 'Marketing activity'])
        rows = {r[1]: r for r in book['Screen time'].iter_rows(min_row=5, values_only=True) if r[1]}
        self.assertEqual((rows['utest_ravi'][2], rows['utest_ravi'][3]), (round(170 / 3600, 2), 2))


class MarketingActivityTests(UsageBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.sales = User.objects.create_user('utest_sales', 'x@example.com', 'x', first_name='Sales')
        cls.quiet = User.objects.create_user('utest_quiet', 'q@example.com', 'x', first_name='Quiet')
        cls.outsider = User.objects.create_user('utest_outsider', 'o@example.com', 'x')
        for user in (cls.sales, cls.quiet):
            in_department(user, 'marketing')
        cls.stage = DealStage.objects.filter(is_won=False, is_lost=False).first()
        cls.today = datetime.date.today()

    def setUp(self):
        super().setUp()
        self.api.force_authenticate(self.director)

    def rows(self):
        data = self.api.get(MARKETING, {'date_from': str(self.today), 'date_to': str(self.today)}).json()
        return {r['username']: r for r in data['rows']}, data

    def test_the_work_each_person_did_is_counted(self):
        Lead.objects.create(last_name='L1', owner=self.sales)
        Lead.objects.create(last_name='L2', owner=self.sales, converted_at=datetime.datetime.now())
        Lead.objects.create(last_name='Other', owner=self.outsider)
        deal = Deal.objects.create(name='TESTUSAGE', pipeline=self.stage.pipeline, stage=self.stage,
                                   owner=self.sales, amount=Decimal('100'))
        DealStageHistory.objects.create(deal=deal, to_stage=self.stage, changed_by=self.sales)
        DealStageHistory.objects.create(deal=deal, to_stage=self.stage, changed_by=self.sales)
        Note.objects.create(content='called', deal=deal, created_by=self.sales)
        rows, _ = self.rows()
        sales = rows['utest_sales']
        self.assertEqual((sales['leads_added'], sales['leads_converted'], sales['deals_added']), (2, 1, 1))
        self.assertEqual((sales['stage_changes'], sales['notes_added']), (2, 1))
        self.assertEqual(sales['total_actions'], 2 + 1 + 1 + 2 + 1)

    def test_only_the_marketing_department_is_listed(self):
        rows, data = self.rows()
        self.assertIn('utest_sales', rows)
        self.assertIn('utest_quiet', rows)
        self.assertNotIn('utest_outsider', rows)
        self.assertNotIn('UTEST-OP', rows)
        self.assertEqual([m['key'] for m in data['metrics']][:3], ['leads_added', 'leads_converted', 'deals_added'])

    def test_a_person_who_did_nothing_shows_zeros(self):
        rows, _ = self.rows()
        quiet = rows['utest_quiet']
        self.assertEqual((quiet['total_actions'], quiet['total_seconds'], quiet['leads_added']), (0, 0, 0))

    def test_the_range_decides_what_counts(self):
        Lead.objects.create(last_name='Today', owner=self.sales)
        yesterday = str(self.today - datetime.timedelta(days=3))
        data = self.api.get(MARKETING, {'date_from': yesterday, 'date_to': yesterday}).json()
        self.assertEqual({r['username']: r for r in data['rows']}['utest_sales']['leads_added'], 0)

    def test_screen_time_sits_beside_the_work(self):
        now = datetime.datetime.now()
        services.record_beat(self.sales, [item(45)], now=now)
        rows, _ = self.rows()
        self.assertEqual((rows['utest_sales']['total_seconds'], rows['utest_sales']['active_days']), (45, 1))


class ClassicPageTrackerTests(UsageBase):
    """The old Django pages carry the same tracker, but only for people who are measured."""

    def render(self, user, template='usage/tracker.html'):
        from django.template.loader import render_to_string
        from django.test import RequestFactory
        request = RequestFactory().get('/order/12/detail/')
        request.user = user
        return render_to_string(template, request=request)

    def test_a_measured_person_gets_the_script(self):
        html = self.render(self.ravi)
        self.assertIn('/api/usage/heartbeat/', html)
        self.assertIn('classic:/', html)

    def test_a_machine_login_gets_nothing(self):
        self.assertNotIn('heartbeat', self.render(self.operator))

    def test_a_manager_linked_to_a_machine_is_measured(self):
        self.assertIn('heartbeat', self.render(self.manager))

    def test_nobody_logged_out_gets_it(self):
        from django.contrib.auth.models import AnonymousUser
        self.assertNotIn('heartbeat', self.render(AnonymousUser()))

    def test_every_classic_page_includes_it(self):
        from django.template.loader import get_template
        for name in ('home.html', 'home2.html'):
            source = get_template(name).template.source
            self.assertIn("{% include 'usage/tracker.html' %}", source, name)
