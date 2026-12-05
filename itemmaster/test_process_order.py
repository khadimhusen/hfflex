"""Job processes and item processes are listed in the factory's order, not the order they were added."""
import re

from django.contrib.auth.models import User
from django.test import Client, TestCase
from rest_framework.test import APIClient

from customer.models import Customer
from itemmaster.models import ItemMaster, ItemProcess, Process
from itemmaster.process_order import PROCESS_ORDER, in_process_order
from material.models import Unit
from order.models import Job, JobProcess

# the order they are added in: nothing like the order they must be shown in
ADDED = ['Slitting', 'Printing', 'Lamination', 'Pouching', 'REPACKING', 'Lamination', 'Doctoring']
SHOWN = ['Printing', 'Lamination', 'Lamination', 'Doctoring', 'Slitting', 'Pouching', 'REPACKING']


def selected(html, prefix):
    """The chosen process of each row of an old edit page's formset, top to bottom."""
    names = {str(p.pk): p.process for p in Process.objects.all()}
    chosen = []
    for block in re.findall(rf'<select name="{prefix}-\d+-process".*?</select>', html, re.S):
        found = re.search(r'<option value="(\d+)" selected', block)
        if found:
            chosen.append(names[found.group(1)])
    return chosen


class ProcessOrderBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser('poadmin', 'p@example.com', 'x')
        cls.unit = Unit.objects.order_by('id').first()
        cls.processes = {p.process: p for p in Process.objects.all()}
        customer = Customer.objects.create(name='TEST PROCESS ORDER CUSTOMER')
        cls.item = ItemMaster.objects.create(itemname='TEST PROCESS ORDER', itemcustomer=customer, createdby=cls.admin)
        cls.job = Job.objects.filter(jobprocess__isnull=True, joborder__isnull=False).order_by('-id').first()

    def setUp(self):
        if self.unit is None or not set(PROCESS_ORDER) <= set(self.processes):
            self.skipTest('needs the process records and a unit')
        self.api = APIClient()
        self.api.force_authenticate(self.admin)
        self.web = Client()
        self.web.force_login(self.admin)


class ItemProcessOrderTests(ProcessOrderBase):
    def setUp(self):
        super().setUp()
        for name in ADDED:
            ItemProcess.objects.create(itemmaster=self.item, process=self.processes[name], unit=self.unit)

    def test_the_helper_orders_by_process_then_ply(self):
        rows = list(in_process_order(ItemProcess.objects.filter(itemmaster=self.item)))
        self.assertEqual([r.process.process for r in rows], SHOWN)
        self.assertEqual([r.process_count for r in rows if r.process.process == 'Lamination'], [1, 2])

    def test_the_apps_item_page_list(self):
        data = self.api.get('/api/itemmaster/item-processes/', {'itemmaster': self.item.pk, 'page_size': 50}).json()
        self.assertEqual([r['process'] for r in data['results']], [self.processes[n].pk for n in SHOWN])

    def test_the_old_item_edit_page(self):
        response = self.web.get(f'/itemmaster/{self.item.pk}/detailedit/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(selected(response.content.decode(), 'processformset')[:len(SHOWN)], SHOWN)


class JobProcessOrderTests(ProcessOrderBase):
    def setUp(self):
        super().setUp()
        if self.job is None:
            self.skipTest('needs a job without processes')
        for name in ADDED:
            JobProcess.objects.create(job=self.job, process=self.processes[name], unit=self.unit, qty=100)

    def test_the_apps_job_page_list(self):
        data = self.api.get('/api/order/job-processes/', {'job': self.job.pk, 'page_size': 50}).json()
        self.assertEqual([r['process'] for r in data['results']], [self.processes[n].pk for n in SHOWN])

    def test_the_old_job_pages_process_tab(self):
        response = self.web.get(f'/order/job/{self.job.pk}/detail/')
        self.assertEqual(response.status_code, 200)
        table = re.search(r'<th> Reports</th>.*?</tbody>', response.content.decode(), re.S).group(0)
        listed = re.findall(r'<tr>\s*<td>\s*([A-Za-z]+(?: \dPly)?)', table)
        self.assertEqual(listed, ['Printing', 'Lamination 2Ply', 'Lamination 3Ply', 'Doctoring', 'Slitting',
                                  'Pouching', 'REPACKING'])

    def test_the_old_job_edit_page(self):
        response = self.web.get(f'/order/job/{self.job.pk}/edit/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(selected(response.content.decode(), 'jobprocess')[:len(SHOWN)], SHOWN)
