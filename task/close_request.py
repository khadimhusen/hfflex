"""Turning down a request to close a task -- the rule, used by the old page and the API.

The assignee asks to close a task; its creator either approves (closes it) or rejects: the task
is open again, the reason goes into the task chat and the assignee is told. A reason is required,
the assignee has to know what is still to be done."""
from .date_change import REASON_MIN, Outcome, clean_reason, person
from .models import Notification, TaskMsg


def reject_close(task, user, reason):
    if user != task.createdby:
        return Outcome(False, 'error', 'Only the person who allotted this task can reject a close request.', 'forbidden')
    if task.is_closed:
        return Outcome(False, 'error', 'This task is already closed.', 'closed')
    if not task.request_to_close:
        return Outcome(False, 'error', 'There is no close request to reject.', 'none')
    reason = clean_reason(reason)
    if len(reason) < REASON_MIN:
        return Outcome(False, 'error', 'Please say what is not done yet.', 'reason')
    task.request_to_close = False
    task.request_date = None
    task.editedby = user
    task.save()
    TaskMsg.objects.create(task=task, createdby=user, msg_text=f'Close request rejected. Not done yet: {reason}')
    told = f'{person(user)} rejected your request to close "{task.taskname}". Not done yet: '
    Notification.objects.create(user=task.task_alloted_to, task=task,
                                message=(told + reason)[:Notification._meta.get_field('message').max_length])
    return Outcome(True, 'success', 'The close request was rejected; the task is open again.', 'ok')
