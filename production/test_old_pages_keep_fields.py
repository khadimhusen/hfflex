"""Saving an old Django production page must not blank what the page does not show.

Each POST below sends only the inputs the template renders, as a browser would."""
import datetime

from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.forms.models import inlineformset_factory
from django.test import Client, TestCase

from employee.models import Department
from material.models import Material
from order.models import JobProcess
from production.models import ProblemTag, ProdInput, ProdReport, Stockdetail

DETAIL = '/production/productionedit/detail/{}/'
EDIT = '/production/productionedit/edit/{}/'
OUTPUT = '/production/outputedit/{}/'


class OldPageBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.maker = User.objects.create_user('opmaker', 'm@example.com', 'x')
        cls.editor = User.objects.create_superuser('opeditor', 'e@example.com', 'x')
        cls.supervisor = User.objects.create_user('opsuper', 's@example.com', 'x')
        department = Department.objects.filter(department_name='supervisor').first() or \
            Department.objects.create(department_name='supervisor')
        department.user.add(cls.supervisor)
        cls.process = JobProcess.objects.order_by('-id').first()
        cls.material = Material.objects.order_by('id').first()

    def setUp(self):
        if self.process is None or self.material is None:
            self.skipTest('needs an existing job process and material')
        self.web = Client()
        self.web.force_login(self.editor)
        self.report = self.make_report(supervisor=self.supervisor, checked=True, approved=True, remark='keep me')

    def make_report(self, **extra):
        return ProdReport.objects.create(prodprocess=self.process, processdate=datetime.datetime(2001, 3, 5, 10, 0),
                                         createdby=self.maker, **extra)

    def make_stock(self, report):
        return Stockdetail.objects.create(
            materialname=self.material, content_type=ContentType.objects.get_for_model(ProdReport),
            object_id=report.pk, size=500, micron=12, gsm=17, rate=99, remark='roll note', gross_wt=110, tare_wt=10,
            recieved=100, nos=1, qc_status='Ok', createdby=self.maker)

    def output_fields(self, stock, prefix=''):
        """The output-roll inputs the old pages render."""
        values = {'materialname': stock.materialname_id, 'item_mat_type': stock.item_mat_type_id,
                  'item_grade': stock.item_grade_id, 'size': 500, 'micron': '12', 'qc_status': 'Ok',
                  'gross_wt': '120', 'tare_wt': '10', 'recieved': '110', 'nos': '1'}
        return {prefix + name: value for name, value in values.items()}


class DetailPageTests(OldPageBase):
    def post(self, **extra):
        data = {'processdate': '05/03/2001 10:00', 'qty': '5', 'checked': 'on', 'approved': 'on', 'remark': 'keep me',
                'supervisor': self.supervisor.pk, 'statusform-status': self.process.status, **extra}
        response = self.web.post(DETAIL.format(self.report.pk), data)
        self.assertEqual(response.status_code, 302, response.content[:200])
        self.report.refresh_from_db()

    def test_saving_keeps_who_created_the_report_and_records_who_edited_it(self):
        self.post()
        self.assertEqual(self.report.createdby, self.maker)
        self.assertEqual(self.report.editedby, self.editor)
        self.assertEqual(self.report.qty, 5)

    def test_saving_keeps_what_the_page_shows(self):
        self.post()
        self.assertEqual((self.report.supervisor, self.report.checked, self.report.approved, self.report.remark),
                         (self.supervisor, True, True, 'keep me'))

    def test_the_page_can_still_untick_checked_and_approved(self):
        data = {'processdate': '05/03/2001 10:00', 'supervisor': self.supervisor.pk,
                'statusform-status': self.process.status}
        self.assertEqual(self.web.post(DETAIL.format(self.report.pk), data).status_code, 302)
        self.report.refresh_from_db()
        self.assertEqual((self.report.checked, self.report.approved), (False, False))


class EditPageTests(OldPageBase):
    def setUp(self):
        super().setUp()
        self.output = self.make_stock(self.report)
        source = self.make_stock(self.make_report())
        self.input = ProdInput.objects.create(prodreport=self.report, material=source, grossinput=10, returned=0,
                                              inputqty=10, wtgain=10, createdby=self.maker)

    def post(self):
        data = {'processdate': '05/03/2001 10:00', 'qty': '7', 'statusform-status': self.process.status,
                'prodformset-TOTAL_FORMS': '1', 'prodformset-INITIAL_FORMS': '1',
                'prodformset-MIN_NUM_FORMS': '0', 'prodformset-MAX_NUM_FORMS': '1000',
                'prodformset-0-id': self.output.pk,
                **self.output_fields(self.output, 'prodformset-0-'),
                'inputformset-TOTAL_FORMS': '1', 'inputformset-INITIAL_FORMS': '1',
                'inputformset-MIN_NUM_FORMS': '0', 'inputformset-MAX_NUM_FORMS': '1000',
                'inputformset-0-id': self.input.pk, 'inputformset-0-material': self.input.material_id,
                'inputformset-0-grossinput': '12', 'inputformset-0-returned': '0',
                'inputformset-0-inputqty': '12', 'inputformset-0-wtgain': '12'}
        response = self.web.post(EDIT.format(self.report.pk), data)
        self.assertEqual(response.status_code, 302, response.content[:300])
        for row in (self.report, self.output, self.input):
            row.refresh_from_db()

    def test_saving_keeps_the_report_fields_this_page_does_not_show(self):
        self.post()
        self.assertEqual((self.report.createdby, self.report.supervisor, self.report.checked, self.report.approved,
                          self.report.remark),
                         (self.maker, self.supervisor, True, True, 'keep me'))
        self.assertEqual((self.report.qty, self.report.editedby), (7, self.editor))

    def test_saving_keeps_the_output_roll_fields_this_page_does_not_show(self):
        self.post()
        self.assertEqual((self.output.createdby, self.output.gsm, self.output.rate, self.output.remark),
                         (self.maker, 17, 99, 'roll note'))
        self.assertEqual((self.output.recieved, self.output.editedby), (110, self.editor))

    def test_saving_keeps_who_created_the_input_roll(self):
        self.post()
        self.assertEqual((self.input.createdby, self.input.editedby, self.input.inputqty),
                         (self.maker, self.editor, 12))


class OutputRollPageTests(OldPageBase):
    def test_editing_an_output_roll_keeps_what_the_page_does_not_show(self):
        stock = self.make_stock(self.report)
        tags = inlineformset_factory(Stockdetail, ProblemTag, fields='__all__')(instance=stock).prefix
        data = {'content_type': stock.content_type_id, 'object_id': stock.object_id, 'remark': 'new note',
                **self.output_fields(stock),
                f'{tags}-TOTAL_FORMS': '0', f'{tags}-INITIAL_FORMS': '0',
                f'{tags}-MIN_NUM_FORMS': '0', f'{tags}-MAX_NUM_FORMS': '1000'}
        response = self.web.post(OUTPUT.format(stock.pk), data)
        self.assertEqual(response.status_code, 302, response.content[:300])
        stock.refresh_from_db()
        self.assertEqual((stock.createdby, stock.gsm, stock.rate), (self.maker, 17, 99))
        self.assertEqual((stock.recieved, stock.remark, stock.editedby), (110, 'new note', self.editor))

    def test_adding_an_output_roll_records_who_added_it(self):
        ct = ContentType.objects.get_for_model(ProdReport)
        stock = self.make_stock(self.report)
        data = {'content_type': ct.pk, 'object_id': self.report.pk, 'remark': 'added here',
                **self.output_fields(stock)}
        response = self.web.post(f'/production/productionedit/edit/{self.report.pk}/addoutput/', data)
        self.assertEqual(response.status_code, 302, response.content[:300])
        added = Stockdetail.objects.get(content_type=ct, object_id=self.report.pk, remark='added here')
        self.assertEqual(added.createdby, self.editor)
