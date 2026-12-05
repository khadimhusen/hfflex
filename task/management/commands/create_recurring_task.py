from datetime import date, datetime, time

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from task.models import Notification, RecurringTask, Task
from task.recurring import due_dates


class Command(BaseCommand):
    help = 'Create tasks from recurring task templates (run once a day; see task/recurring.py)'

    def handle(self, *args, **kwargs):
        today = date.today()
        recurring = RecurringTask.objects.filter(is_active=True).select_related(
            'task_alloted_to', 'createdby'
        ).order_by('id')

        broken = []
        for r in recurring:
            try:                                 # one bad record must not stop all the others
                for due in due_dates(r, today):
                    with transaction.atomic():
                        self.create(r, due)
            except Exception as problem:
                broken.append(r.id)
                self.stderr.write(f'Recurring task #{r.id} "{r.taskname}" skipped: {problem}')

        if broken:
            raise CommandError(f'Recurring task(s) {", ".join(map(str, broken))} could not be processed.')

    def create(self, r, due):
        # avoid duplicate -- check if a task was already created for this due date
        if Task.objects.filter(taskname=r.taskname, target_date__date=due, createdby=r.createdby).exists():
            self.stdout.write(f'Skipping duplicate: {r.taskname} for {due}')
        else:
            task = Task.objects.create(
                taskname=r.taskname,
                description=r.description,
                priority=r.priority,
                task_alloted_to=r.task_alloted_to,
                createdby=r.createdby,
                target_date=datetime.combine(due, time.min),
            )
            if r.task_alloted_to != r.createdby:
                Notification.objects.create(
                    user=r.task_alloted_to,
                    task=task,
                    message=f'Recurring task due: "{r.taskname}" \u2014 due on {due}'
                )
            self.stdout.write(self.style.SUCCESS(f'Created: {r.taskname} due {due}'))

        # remember the due date handled: the next interval counts from it, and a task whose
        # date has since been changed by hand is not created a second time
        r.last_created_date = due
        r.save(update_fields=['last_created_date'])
