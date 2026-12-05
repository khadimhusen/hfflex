"""The machine on a production report."""
import datetime

from django.contrib.auth.models import User
from django.test import Client, TestCase
from rest_framework.test import APIClient

from itemmaster.models import Machine
from order.models import JobProcess
from production.forms import NewProdReportForm, ProdReportForm
from production.models import ProdReport

API = '/api/production/prodreports/'


def machine(name, active=True):
    return Machine.objects.create(machinename=name, max_speed=100, mode_speed=80, est_date=datetime.date(2020, 1, 1),
                                  active=active)


class ReportMachineBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_superuser('rmstaff', 'r@example.com', 'x')
        cls.plain = User.objects.create_user('rmplain', 's@example.com', 'x')
        cls.process = JobProcess.objects.order_by('-id').first()
        cls.press = machine('RMTEST PRESS')
        cls.other = machine('RMTEST OTHER')
        cls.retired = machine('RMTEST RETIRED', active=False)

    def setUp(self):
        if self.process is None:
            self.skipTest('needs an existing job process')
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def report(self, **extra):
        return ProdReport.objects.create(prodprocess=self.process, processdate=datetime.datetime(2001, 3, 5, 10, 0),
                                         **extra)


class ApiMachineTests(ReportMachineBase):
    def create(self, **extra):
        return self.api.post(API, {'prodprocess': self.process.pk, 'processdate': '2001-03-05T10:00:00', **extra},
                             format='json')

    def test_a_report_can_be_made_with_a_machine(self):
        response = self.create(machine=self.press.pk)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual((response.json()['machine'], response.json()['machine_name']), (self.press.pk, 'RMTEST PRESS'))

    def test_a_new_report_must_name_its_machine(self):
        for extra in ({}, {'machine': None}):
            response = self.create(**extra)
            self.assertEqual(response.status_code, 400, response.content)
            self.assertIn('machine', response.json())

    def test_the_machine_can_be_changed_but_not_removed(self):
        report = self.report(machine=self.press)
        data = self.api.patch(f'{API}{report.pk}/', {'machine': self.other.pk}, format='json').json()
        self.assertEqual(data['machine_name'], 'RMTEST OTHER')
        response = self.api.patch(f'{API}{report.pk}/', {'machine': None}, format='json')
        self.assertEqual(response.status_code, 400)
        report.refresh_from_db()
        self.assertEqual(report.machine, self.other)

    def test_an_old_report_without_a_machine_can_still_be_edited(self):
        report = self.report()
        response = self.api.patch(f'{API}{report.pk}/', {'remark': 'checked'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.api.patch(f'{API}{report.pk}/', {'machine': None}, format='json').status_code, 200)

    def test_a_retired_machine_is_not_offered_for_a_new_report(self):
        self.assertEqual(self.create(machine=self.retired.pk).status_code, 400)

    def test_an_old_report_keeps_its_retired_machine(self):
        report = self.report(machine=self.retired)
        response = self.api.patch(f'{API}{report.pk}/', {'machine': self.retired.pk, 'remark': 'checked'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['machine_name'], 'RMTEST RETIRED')

    def test_the_list_shows_and_filters_by_machine(self):
        mine, theirs = self.report(machine=self.press), self.report(machine=self.other)
        rows = self.api.get(API, {'machine': self.press.pk}).json()['results']
        self.assertEqual([(r['id'], r['machine_name']) for r in rows], [(mine.pk, 'RMTEST PRESS')])
        self.assertNotIn(theirs.pk, [r['id'] for r in rows])

    def test_the_machine_lookup_lists_active_machines_to_report_users_only(self):
        names = [m['machinename'] for m in
                 self.api.get('/api/production/machine-lookup/', {'page_size': 200}).json()['results']]
        self.assertIn('RMTEST PRESS', names)
        self.assertNotIn('RMTEST RETIRED', names)
        self.api.force_authenticate(self.plain)
        self.assertIn(self.api.get('/api/production/machine-lookup/').status_code, (403, 404))


class OldPagesMachineTests(ReportMachineBase):
    def setUp(self):
        super().setUp()
        self.web = Client()
        self.web.force_login(self.staff)

    def test_the_forms_offer_active_machines(self):
        offered = set(NewProdReportForm().fields['machine'].queryset)
        self.assertIn(self.press, offered)
        self.assertNotIn(self.retired, offered)
        kept = set(ProdReportForm(instance=self.report(machine=self.retired)).fields['machine'].queryset)
        self.assertIn(self.retired, kept)

    def test_the_new_report_page_saves_the_machine(self):
        url = f'/production/newreport/add/?q={self.process.pk}'
        self.assertContains(self.web.get(url), 'name="machine"')
        response = self.web.post(url, {'processdate': '05/03/2001 10:00', 'machine': self.press.pk})
        self.assertEqual(response.status_code, 302, response.content[:300])
        self.assertTrue(ProdReport.objects.filter(prodprocess=self.process, machine=self.press).exists())

    def test_the_detail_page_shows_the_machine_and_saving_it_keeps_it(self):
        report = self.report(machine=self.press)
        url = f'/production/productionedit/detail/{report.pk}/'
        self.assertContains(self.web.get(url), 'name="machine"')
        response = self.web.post(url, {'processdate': '05/03/2001 10:00', 'machine': self.press.pk,
                                       'statusform-status': self.process.status})
        self.assertEqual(response.status_code, 302, response.content[:300])
        report.refresh_from_db()
        self.assertEqual(report.machine, self.press)

    def test_the_new_report_page_refuses_a_report_without_a_machine(self):
        before = ProdReport.objects.count()
        response = self.web.post(f'/production/newreport/add/?q={self.process.pk}', {'processdate': '05/03/2001 10:00'})
        self.assertContains(response, 'This field is required')
        self.assertEqual(ProdReport.objects.count(), before)

    def test_the_detail_page_cannot_remove_a_machine_but_leaves_old_blank_reports_alone(self):
        data = {'processdate': '05/03/2001 10:00', 'remark': 'x', 'statusform-status': self.process.status}
        with_machine, without = self.report(machine=self.press), self.report()
        response = self.web.post(f'/production/productionedit/detail/{with_machine.pk}/', data)
        self.assertEqual(response.status_code, 200)                     # shown again with the error
        with_machine.refresh_from_db()
        self.assertEqual(with_machine.machine, self.press)
        self.assertEqual(self.web.post(f'/production/productionedit/detail/{without.pk}/', data).status_code, 302)

    def test_the_old_edit_page_has_the_field(self):
        report = self.report(machine=self.press)
        self.assertContains(self.web.get(f'/production/productionedit/edit/{report.pk}/'), 'name="machine"')

    def test_the_report_list_has_the_machine_column_and_filter(self):
        self.report(machine=self.press)
        self.report(machine=self.other)
        response = self.web.get('/production/prodreportlist/All/', {'machine': self.press.pk})
        self.assertContains(response, '<th>Machine</th>')
        self.assertContains(response, '<td>RMTEST PRESS</td>', count=1)
        self.assertNotContains(response, '<td>RMTEST OTHER</td>')
