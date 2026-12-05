"""Recurring tasks: the daily command, and the schedule checks on the forms."""
import datetime
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase

from task.api_serializers import RecurringTaskSerializer
from task.forms import RecurringTaskForm
from task.models import Notification, RecurringTask, Task
from task.recurring import next_due_date, parse_months

ALL = '1,2,3,4,5,6,7,8,9,10,11,12'
D = datetime.date


def on(day):
    """Run the command as if today were `day`."""
    class Today(datetime.date):
        @classmethod
        def today(cls):
            return day
    with mock.patch('task.management.commands.create_recurring_task.date', Today):
        out, err = StringIO(), StringIO()
        call_command('create_recurring_task', stdout=out, stderr=err)
    return out.getvalue() + err.getvalue()


class RecurringBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.boss = User.objects.create_user('recboss', 'a@example.com', 'x')
        cls.worker = User.objects.create_user('recworker', 'b@example.com', 'x')

    def setUp(self):
        RecurringTask.objects.update(is_active=False)          # leave the real rows out of these runs

    def monthly(self, day, months=ALL, advance=1, name='RECTEST monthly', **extra):
        return RecurringTask.objects.create(taskname=name, description='x', task_alloted_to=self.worker,
                                            createdby=self.boss, recur_type='monthly', day_of_month=day,
                                            months=months, advance_days=advance, **extra)

    def interval(self, days, advance=1, name='RECTEST interval', **extra):
        return RecurringTask.objects.create(taskname=name, description='x', task_alloted_to=self.worker,
                                            createdby=self.boss, recur_type='interval', interval_days=days,
                                            advance_days=advance, **extra)

    def due(self, name):
        return [t.target_date.date() for t in Task.objects.filter(taskname=name).order_by('target_date')]


class MonthsTests(RecurringBase):
    def test_a_trailing_comma_and_spaces_are_fine(self):
        self.assertEqual(parse_months('1,2, 3,'), [1, 2, 3])
        self.assertEqual(parse_months(',,12'), [12])

    def test_rubbish_is_refused(self):
        for bad in ('13', '0', 'jan', '1;2'):
            with self.assertRaises(ValueError):
                parse_months(bad)


class MonthlyCommandTests(RecurringBase):
    def test_the_row_that_broke_the_server_now_works(self):
        self.monthly(6, months=ALL + ',')                       # the trailing comma
        on(D(2030, 3, 5))
        self.assertEqual(self.due('RECTEST monthly'), [D(2030, 3, 6)])
        self.assertTrue(Notification.objects.filter(user=self.worker, message__startswith='Recurring task due').exists())

    def test_one_bad_record_does_not_stop_the_others(self):
        self.monthly(6, months='jan', name='RECTEST bad')
        self.monthly(6, name='RECTEST good')
        with self.assertRaises(CommandError):                    # and the log says so
            on(D(2030, 3, 5))
        self.assertEqual(self.due('RECTEST good'), [D(2030, 3, 6)])
        self.assertEqual(self.due('RECTEST bad'), [])

    def test_running_every_day_makes_one_task_per_month(self):
        self.monthly(10, advance=3)
        day = D(2030, 1, 1)
        while day <= D(2030, 3, 31):
            on(day)
            day += datetime.timedelta(days=1)
        self.assertEqual(self.due('RECTEST monthly'), [D(2030, 1, 10), D(2030, 2, 10), D(2030, 3, 10)])

    def test_a_missed_day_is_made_up_while_the_task_is_not_yet_due(self):
        self.monthly(20, advance=5)
        on(D(2030, 4, 18))                                       # the 15th was missed
        self.assertEqual(self.due('RECTEST monthly'), [D(2030, 4, 20)])

    def test_nothing_is_created_already_overdue(self):
        self.monthly(10, advance=2)
        on(D(2030, 4, 11))
        self.assertEqual(self.due('RECTEST monthly'), [])

    def test_advance_days_may_reach_into_the_next_month_and_year(self):
        self.monthly(2, advance=5)
        on(D(2030, 12, 28))
        self.assertEqual(self.due('RECTEST monthly'), [D(2031, 1, 2)])

    def test_a_task_whose_date_was_changed_by_hand_is_not_made_again(self):
        self.monthly(20, advance=5)
        on(D(2030, 4, 15))
        Task.objects.filter(taskname='RECTEST monthly').update(target_date=datetime.datetime(2030, 4, 25))
        on(D(2030, 4, 16))
        self.assertEqual(Task.objects.filter(taskname='RECTEST monthly').count(), 1)

    def test_only_the_listed_months_and_only_days_that_exist(self):
        self.monthly(31, months='4,5', advance=1)
        on(D(2030, 4, 30))                                       # April has no 31st
        on(D(2030, 5, 30))
        on(D(2030, 6, 30))
        self.assertEqual(self.due('RECTEST monthly'), [D(2030, 5, 31)])

    def test_a_paused_one_makes_nothing(self):
        self.monthly(6, is_active=False)
        on(D(2030, 3, 5))
        self.assertEqual(self.due('RECTEST monthly'), [])


class IntervalCommandTests(RecurringBase):
    def run_days(self, first, last):
        day = first
        while day <= last:
            on(day)
            day += datetime.timedelta(days=1)

    def test_the_period_is_the_number_of_days_asked_for(self):
        self.interval(7, advance=2)
        self.run_days(D(2030, 1, 1), D(2030, 1, 22))
        self.assertEqual(self.due('RECTEST interval'),
                         [D(2030, 1, 3), D(2030, 1, 10), D(2030, 1, 17), D(2030, 1, 24)])

    def test_after_a_long_gap_it_starts_again_with_one_task_due_today(self):
        r = self.interval(7, advance=1, last_created_date=D(2030, 1, 1))
        on(D(2030, 3, 15))                                       # the server did not run for weeks
        self.assertEqual(self.due('RECTEST interval'), [D(2030, 3, 15)])
        on(D(2030, 3, 16))
        self.assertEqual(len(self.due('RECTEST interval')), 1)
        r.refresh_from_db()
        self.assertEqual(r.last_created_date, D(2030, 3, 15))

    def test_not_before_its_time(self):
        self.interval(30, advance=2, last_created_date=D(2030, 1, 1))
        on(D(2030, 1, 20))
        self.assertEqual(self.due('RECTEST interval'), [])


class StartDateTests(RecurringBase):
    def data(self, **changes):
        data = {'taskname': 'RECTEST start', 'description': 'x', 'priority': 'LOW', 'task_alloted_to': self.worker.pk,
                'recur_type': 'interval', 'interval_days': 7, 'advance_days': 2, 'is_active': True}
        data.update(changes)
        return data

    def later(self, days):
        return datetime.date.today() + datetime.timedelta(days=days)

    def saved(self, **changes):
        form = RecurringTaskForm(self.data(**changes))
        self.assertTrue(form.is_valid(), form.errors)
        r = form.save(commit=False)                              # as the add view does
        r.createdby = self.boss
        r.save()
        return r

    def test_the_chosen_date_is_the_first_due_date_and_the_rest_follow(self):
        start = self.later(10)
        r = self.saved(start_date=start.isoformat())
        self.assertEqual(next_due_date(r), start)
        day = datetime.date.today()
        while day <= start + datetime.timedelta(days=14):
            on(day)
            day += datetime.timedelta(days=1)
        self.assertEqual(self.due('RECTEST start'),
                         [start, start + datetime.timedelta(days=7), start + datetime.timedelta(days=14)])

    def test_nothing_is_made_before_the_advance_days(self):
        start = self.later(10)
        self.saved(start_date=start.isoformat())
        on(start - datetime.timedelta(days=3))
        self.assertEqual(self.due('RECTEST start'), [])
        on(start - datetime.timedelta(days=2))
        self.assertEqual(self.due('RECTEST start'), [start])

    def test_left_empty_it_starts_as_before(self):
        r = self.saved()
        self.assertIsNone(r.last_created_date)
        on(datetime.date.today())
        self.assertEqual(self.due('RECTEST start'), [self.later(2)])

    def test_today_or_earlier_is_refused(self):
        for bad in (self.later(0), self.later(-3)):
            form = RecurringTaskForm(self.data(start_date=bad.isoformat()))
            self.assertFalse(form.is_valid())
            self.assertIn('start_date', form.errors)

    def test_editing_shows_the_next_due_date_and_can_move_it(self):
        r = self.saved(start_date=self.later(10).isoformat())
        self.assertEqual(RecurringTaskForm(instance=r).initial['start_date'], self.later(10))
        form = RecurringTaskForm(self.data(start_date=self.later(20).isoformat()), instance=r)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(next_due_date(form.save()), self.later(20))

    def test_changing_the_period_keeps_the_date_shown(self):
        r = self.saved(start_date=self.later(10).isoformat())
        form = RecurringTaskForm(self.data(interval_days=30, start_date=self.later(10).isoformat()), instance=r)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(next_due_date(form.save()), self.later(10))

    def test_an_old_date_left_in_the_form_does_not_block_saving_or_rewind(self):
        r = self.interval(7, name='RECTEST old', last_created_date=self.later(-30))
        shown = next_due_date(r)
        form = RecurringTaskForm(self.data(taskname='RECTEST old', start_date=shown.isoformat()), instance=r)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().last_created_date, self.later(-30))

    def test_switching_to_monthly_forgets_the_interval_start(self):
        r = self.saved(start_date=self.later(60).isoformat())
        form = RecurringTaskForm(self.data(recur_type='monthly', day_of_month=6, months=ALL), instance=r)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.save().last_created_date)

    def test_the_old_pages_offer_it_and_show_the_next_date(self):
        self.client.force_login(self.boss)
        html = self.client.get('/task/recurring/add/').content.decode()
        self.assertIn('name="start_date"', html)
        self.assertIn('type="date"', html)
        start = self.later(10)
        response = self.client.post('/task/recurring/add/', dict(self.data(start_date=start.isoformat()), is_active='on'))
        self.assertEqual(response.status_code, 302)
        r = RecurringTask.objects.get(taskname='RECTEST start')
        self.assertIn(f'next due {start:%d/%m/%Y}', self.client.get('/task/recurring/').content.decode())
        self.assertIn(f'value="{start.isoformat()}"', self.client.get(f'/task/recurring/edit/{r.pk}/').content.decode())

    def test_the_api_takes_it_and_gives_the_next_date_back(self):
        start = self.later(10)
        serializer = RecurringTaskSerializer(data=self.data(start_date=start.isoformat()))
        self.assertTrue(serializer.is_valid(), serializer.errors)
        r = serializer.save(createdby=self.boss)
        shown = RecurringTaskSerializer(r).data
        self.assertEqual(shown['next_due_date'], start.isoformat())
        self.assertNotIn('start_date', shown)
        move = RecurringTaskSerializer(r, data={'start_date': self.later(25).isoformat()}, partial=True)
        self.assertTrue(move.is_valid(), move.errors)
        self.assertEqual(next_due_date(move.save()), self.later(25))
        bad = RecurringTaskSerializer(r, data={'start_date': self.later(0).isoformat()}, partial=True)
        self.assertFalse(bad.is_valid())
        self.assertIn('start_date', bad.errors)


class ScheduleFormTests(RecurringBase):
    def data(self, **changes):
        data = {'taskname': 'RECTEST form', 'description': 'x', 'priority': 'LOW', 'task_alloted_to': self.worker.pk,
                'recur_type': 'monthly', 'day_of_month': 6, 'months': ALL + ',', 'advance_days': 1, 'is_active': 'on'}
        data.update(changes)
        return data

    def test_the_form_tidies_the_months(self):
        form = RecurringTaskForm(self.data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['months'], ALL)

    def test_the_form_refuses_a_schedule_that_could_never_run(self):
        for changes, field in (({'months': ''}, 'months'), ({'months': '1,13'}, 'months'),
                               ({'day_of_month': ''}, 'day_of_month'), ({'day_of_month': 40}, 'day_of_month'),
                               ({'recur_type': 'interval', 'interval_days': ''}, 'interval_days'),
                               ({'recur_type': 'interval', 'interval_days': 0}, 'interval_days')):
            form = RecurringTaskForm(self.data(**changes))
            self.assertFalse(form.is_valid(), changes)
            self.assertIn(field, form.errors, changes)

    def test_the_api_does_the_same(self):
        good = RecurringTaskSerializer(data=self.data(is_active=True))
        self.assertTrue(good.is_valid(), good.errors)
        self.assertEqual(good.validated_data['months'], ALL)
        bad = RecurringTaskSerializer(data=self.data(months='jan', is_active=True))
        self.assertFalse(bad.is_valid())
        self.assertIn('months', bad.errors)

    def test_pausing_an_old_row_through_the_api_checks_its_schedule_without_changing_it(self):
        r = self.monthly(6, months=ALL + ',')
        serializer = RecurringTaskSerializer(r, data={'is_active': False}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
