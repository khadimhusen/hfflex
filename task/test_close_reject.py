"""The creator can turn down a request to close a task, saying what is not done."""
import datetime

from django.contrib.auth.models import User
from django.test import Client, TestCase
from rest_framework.test import APIClient

from task.models import Notification, Task, TaskMsg

REASON = 'The nozzle is still leaking and no photo was added'


def when(days_from_today):
    return datetime.datetime.combine(datetime.date.today() + datetime.timedelta(days=days_from_today),
                                     datetime.time(12, 0))


class RejectBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.boss = User.objects.create_user('rejboss', 'a@example.com', 'x', first_name='Bossy')
        cls.worker = User.objects.create_user('rejworker', 'b@example.com', 'x')
        cls.other = User.objects.create_user('rejother', 'c@example.com', 'x')

    def make(self, requested=True, days=2, **extra):
        return Task.objects.create(taskname='REJTEST task', description='x', priority='NORMAL', target_date=when(days),
                                   task_alloted_to=self.worker, createdby=self.boss, request_to_close=requested,
                                   request_date=datetime.datetime.now() if requested else None, **extra)

    def reject(self, user, task, reason=REASON):
        client = Client()
        client.force_login(user)
        data = {} if reason is None else {'reason': reason}
        return client.post(f'/task/rejectclose/{task.pk}/', data)


class OldPageTests(RejectBase):
    def test_the_creator_rejects_and_the_task_is_open_again(self):
        task = self.make()
        response = self.reject(self.boss, task)
        self.assertEqual(response.status_code, 302)
        task.refresh_from_db()
        self.assertFalse(task.request_to_close)
        self.assertFalse(task.is_closed)
        self.assertIsNone(task.request_date)

    def test_the_reason_reaches_the_assignee_in_the_chat_and_the_notification(self):
        task = self.make()
        self.reject(self.boss, task)
        message = TaskMsg.objects.get(task=task)
        self.assertEqual(message.createdby, self.boss)
        self.assertTrue(message.msg_text.endswith(f'Not done yet: {REASON}'))
        told = Notification.objects.get(user=self.worker, task=task)
        self.assertIn('rejected your request to close', told.message)
        self.assertTrue(told.message.endswith(f'Not done yet: {REASON}'))

    def test_without_a_reason_nothing_changes(self):
        task = self.make()
        for reason in (None, '', '   ', 'no'):
            self.reject(self.boss, task, reason)
        task.refresh_from_db()
        self.assertTrue(task.request_to_close)
        self.assertFalse(TaskMsg.objects.filter(task=task).exists())
        self.assertFalse(Notification.objects.filter(task=task).exists())

    def test_only_the_creator_can(self):
        task = self.make()
        for user in (self.worker, self.other):
            self.reject(user, task)
        task.refresh_from_db()
        self.assertTrue(task.request_to_close)
        self.assertFalse(TaskMsg.objects.filter(task=task).exists())

    def test_nothing_to_reject_when_no_close_was_requested_or_it_is_closed(self):
        open_task = self.make(requested=False)
        self.reject(self.boss, open_task)
        self.assertFalse(TaskMsg.objects.filter(task=open_task).exists())
        done = self.make(requested=False, is_closed=True)
        self.reject(self.boss, done)
        self.assertFalse(TaskMsg.objects.filter(task=done).exists())

    def test_after_a_rejection_the_assignee_can_ask_again(self):
        task = self.make()
        self.reject(self.boss, task)
        client = Client()
        client.force_login(self.worker)
        client.post(f'/task/requesttoclose/{task.pk}/', {'request_to_close': 'on'})
        task.refresh_from_db()
        self.assertTrue(task.request_to_close)

    def test_a_long_reason_still_fits_the_notification(self):
        task = self.make()
        Task.objects.filter(pk=task.pk).update(taskname='T' * 250)
        self.reject(self.boss, task, 'word ' * 300)
        self.assertLessEqual(len(Notification.objects.get(user=self.worker, task=task).message), 512)

    def test_the_button_is_for_the_creator_while_a_close_is_requested(self):
        task = self.make()
        mine = Client()
        mine.force_login(self.boss)
        html = mine.get(f'/task/detail/{task.pk}/').content.decode()
        form = html[html.index('reject-close-form'):]
        form = form[:form.index('</form>')]
        self.assertIn('name="reason"', form)
        self.assertIn('required', form)
        theirs = Client()
        theirs.force_login(self.worker)
        self.assertNotIn('reject-close-form', theirs.get(f'/task/detail/{task.pk}/').content.decode())
        pending = self.make(requested=False)
        self.assertNotIn('reject-close-form', mine.get(f'/task/detail/{pending.pk}/').content.decode())

    def test_a_locked_creator_can_still_reject(self):
        # the boss is locked by a task of their own that is long overdue
        Task.objects.create(taskname='REJTEST own', description='x', priority='HIGH', target_date=when(-9),
                            task_alloted_to=self.boss, createdby=self.other)
        task = self.make()
        client = Client()
        client.force_login(self.boss)
        self.assertEqual(client.get('/order/joblist/').status_code, 302)           # really locked
        client.post(f'/task/rejectclose/{task.pk}/', {'reason': REASON})
        task.refresh_from_db()
        self.assertFalse(task.request_to_close)


class ApiTests(RejectBase):
    def post(self, user, task, data):
        client = APIClient()
        client.force_login(user)
        return client.post(f'/api/task/tasks/{task.pk}/reject-close/', data, format='json')

    def test_the_creator_rejects_through_the_api(self):
        task = self.make()
        response = self.post(self.boss, task, {'reason': REASON})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()['request_to_close'])
        self.assertTrue(TaskMsg.objects.get(task=task).msg_text.endswith(REASON))
        self.assertTrue(Notification.objects.filter(user=self.worker, task=task).exists())

    def test_a_reason_is_required(self):
        task = self.make()
        for data in ({}, {'reason': ''}, {'reason': '  '}, {'reason': 'x'}):
            response = self.post(self.boss, task, data)
            self.assertEqual(response.status_code, 400, data)
            self.assertEqual(response.json()['code'], 'reason')
        task.refresh_from_db()
        self.assertTrue(task.request_to_close)

    def test_the_assignee_cannot(self):
        task = self.make()
        response = self.post(self.worker, task, {'reason': REASON})
        self.assertEqual(response.status_code, 403)
        task.refresh_from_db()
        self.assertTrue(task.request_to_close)

    def test_not_when_nothing_was_requested(self):
        task = self.make(requested=False)
        response = self.post(self.boss, task, {'reason': REASON})
        self.assertEqual((response.status_code, response.json()['code']), (400, 'none'))
