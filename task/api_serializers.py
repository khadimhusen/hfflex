from datetime import date

from django.contrib.auth.models import User
from rest_framework import serializers

from meetings.richtext import rich_html
from .models import Task, TaskMsg, Notification, RecurringTask
from .recurring import apply_start_date, next_due_date, schedule_errors, start_date_error, tidy_months


class RichDescriptionMixin:
    """The description is written in a rich-text editor: keep only safe formatting when it comes in,
    and give out safe HTML (text typed before the editor existed is turned into lines)."""

    def validate_description(self, value):
        html = rich_html(value)
        if not html:
            raise serializers.ValidationError('This field may not be blank.')
        return html

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['description'] = rich_html(instance.description)
        return data


class UserLookupSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'name']

    def get_name(self, obj):
        return obj.get_full_name() or obj.username


class TaskSerializer(RichDescriptionMixin, serializers.ModelSerializer):
    """Mirrors TaskForm -- is_closed/close_date/request_to_close/
    request_date are all set only through the close/request_close actions
    below (toclosetask/requesttoclosetask in the old app), never directly
    through a plain PATCH."""
    task_alloted_to_name = serializers.CharField(source='task_alloted_to.get_full_name', read_only=True, default=None)
    createdby_name = serializers.CharField(source='createdby.get_full_name', read_only=True, default=None)

    def validate_target_date(self, value):
        # A new task cannot start already late. (Changing the date of an existing task is separate: the
        # creator does that from the task page, and there the same rule applies.)
        if self.instance is None and value.date() < date.today():
            raise serializers.ValidationError('The target date cannot be before today.')
        return value

    class Meta:
        model = Task
        fields = [
            'id', 'taskname', 'description', 'target_date', 'priority',
            'task_alloted_to', 'task_alloted_to_name',
            'is_closed', 'close_date', 'request_to_close', 'request_date',
            'created', 'createdby', 'createdby_name', 'edited', 'editedby',
        ]
        read_only_fields = [
            'is_closed', 'close_date', 'request_to_close', 'request_date',
            'created', 'createdby', 'edited', 'editedby',
        ]


class NotificationSerializer(serializers.ModelSerializer):
    task_name = serializers.CharField(source='task.taskname', read_only=True)

    class Meta:
        model = Notification
        fields = ['id', 'task', 'task_name', 'message', 'is_read', 'created']
        read_only_fields = fields


class TaskMsgSerializer(serializers.ModelSerializer):
    """Mirrors TaskMsgForm + post_task_message -- `task` is written by the
    viewset (from ?task=/the posted task id, both access-checked there),
    never trusted straight off validated_data."""
    createdby_name = serializers.CharField(source='createdby.get_full_name', read_only=True, default=None)

    class Meta:
        model = TaskMsg
        fields = [
            'id', 'task', 'msg_text', 'msg_image', 'thumbnail', 'msg_file',
            'created', 'createdby', 'createdby_name',
        ]
        read_only_fields = ['task', 'thumbnail', 'created', 'createdby']

    def validate(self, attrs):
        if not attrs.get('msg_text') and not attrs.get('msg_image') and not attrs.get('msg_file'):
            raise serializers.ValidationError('Enter a message, image, or file.')
        return attrs


class RecurringTaskSerializer(RichDescriptionMixin, serializers.ModelSerializer):
    task_alloted_to_name = serializers.CharField(
        source='task_alloted_to.get_full_name', read_only=True, default=None
    )

    # "Every N days" only: send start_date to set the first (or next) due date; read next_due_date
    start_date = serializers.DateField(write_only=True, required=False, allow_null=True)
    next_due_date = serializers.SerializerMethodField()

    def get_next_due_date(self, obj):
        when = next_due_date(obj)
        return when.isoformat() if when else None

    def create(self, validated_data):
        start = validated_data.pop('start_date', None)
        r = super().create(validated_data)
        apply_start_date(r, start)
        r.save()
        return r

    def update(self, instance, validated_data):
        start = validated_data.pop('start_date', None)
        was_type = instance.recur_type
        r = super().update(instance, validated_data)
        if was_type != r.recur_type:
            r.last_created_date = None                      # a different kind of schedule starts afresh
        apply_start_date(r, start)
        r.save()
        return r

    class Meta:
        model = RecurringTask
        fields = [
            'id', 'taskname', 'description', 'priority',
            'task_alloted_to', 'task_alloted_to_name',
            'recur_type', 'day_of_month', 'months', 'interval_days',
            'last_created_date', 'advance_days', 'is_active', 'created', 'createdby',
            'start_date', 'next_due_date',
        ]
        read_only_fields = ['last_created_date', 'created', 'createdby']

    def validate(self, attrs):
        attrs = super().validate(attrs)
        current = lambda name: attrs[name] if name in attrs else getattr(self.instance, name, None)
        recur_type = current('recur_type') or 'monthly'
        problems = schedule_errors(recur_type, current('day_of_month'), current('months'), current('interval_days'))
        if recur_type == 'interval':
            problem = start_date_error(attrs.get('start_date'), next_due_date(self.instance))
            if problem:
                problems['start_date'] = problem
        if problems:
            raise serializers.ValidationError(problems)
        if recur_type == 'monthly' and 'months' in attrs:
            attrs['months'] = tidy_months(attrs['months'])
        return attrs
