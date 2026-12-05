"""The old add-task page: "task alloted to" is a searchable (select2) box."""
import datetime

from django.contrib.auth.models import User
from django.contrib.staticfiles import finders
from django.test import Client, TestCase

from task.models import Task

CSS = 'admin/css/vendor/select2/select2.min.css'
JS = 'admin/js/vendor/select2/select2.full.min.js'


class AddTaskSelect2Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.boss = User.objects.create_user('selboss', 'a@example.com', 'x')
        cls.worker = User.objects.create_user('selworker', 'b@example.com', 'x')

    def client_for(self, user):
        client = Client()
        client.force_login(user)
        return client

    def page(self):
        return self.client_for(self.boss).get('/task/addtask/').content.decode()

    def test_the_page_loads_select2_and_applies_it_to_alloted_to(self):
        html = self.page()
        self.assertIn(f'/static/{CSS}', html)
        self.assertIn(f'/static/{JS}', html)
        self.assertIn('$("#id_task_alloted_to").select2(', html)
        self.assertIn('id="id_task_alloted_to"', html)
        # jQuery first, then select2, then the call that uses it
        self.assertLess(html.index('jquery.min.js'), html.index(JS))
        self.assertLess(html.index(JS), html.index('$("#id_task_alloted_to").select2('))

    def test_the_files_it_asks_for_really_exist(self):
        for path in (CSS, JS):
            self.assertIsNotNone(finders.find(path), path)

    def test_a_task_is_still_created_for_the_chosen_user(self):
        response = self.client_for(self.boss).post('/task/addtask/', {
            'taskname': 'SELTEST task', 'description': 'x', 'priority': 'LOW', 'task_alloted_to': self.worker.pk,
            'target_date': (datetime.date.today() + datetime.timedelta(days=3)).strftime('%d/%m/%Y')})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Task.objects.get(taskname='SELTEST task').task_alloted_to, self.worker)
