"""Forms of the old app's attendance pages. They only check the shape of what was typed;
the rules themselves are in services and actions."""
from datetime import datetime

from django import forms
from django.db.models import Case, IntegerField, Q, When

from employee.models import Worker

from . import shifts
from .models import AttendanceDay

DATE = {'type': 'date'}


def people():
    """Who can be picked: everyone active, and anyone with days on record (a worker who has left
    can still be looked up)."""
    return Worker.objects.filter(Q(is_active=True) | Q(attendance_days__isnull=False)).distinct().order_by('worker_name')


def person_label(worker):
    code = f' ({worker.emp_code})' if worker.emp_code else ''
    return f'{worker.worker_name}{code}{"" if worker.is_active else " - left"}'


class WorkerChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return person_label(obj)


class WorkerChoices(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return person_label(obj)


class _Bootstrap:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs.setdefault('class', 'form-check-input')
            elif isinstance(widget, forms.ClearableFileInput):
                widget.attrs.setdefault('class', 'form-control-file')
            else:
                widget.attrs.setdefault('class', 'form-control form-control-sm')


class DateTimeLocal(forms.DateTimeInput):
    input_type = 'datetime-local'

    def __init__(self):
        super().__init__(format='%Y-%m-%dT%H:%M')


class DayForm(_Bootstrap, forms.Form):
    """A person's decision for one worker's day."""
    status = forms.ChoiceField(choices=AttendanceDay.MANUAL_STATUSES)
    shift = forms.ChoiceField(choices=lambda: [('', "The worker's own shift")] + shifts.choices(active_only=False),
                              required=False)
    in_time = forms.DateTimeField(label='In', required=False, widget=DateTimeLocal(),
                                  input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S'])
    out_time = forms.DateTimeField(label='Out (the next day for a night shift)', required=False, widget=DateTimeLocal(),
                                   input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S'])
    remarks = forms.CharField(max_length=200, required=False)


class PunchForm(_Bootstrap, forms.Form):
    """A punch typed in by hand. The time is left blank on purpose and must be given."""
    worker = WorkerChoice(queryset=Worker.objects.none(), empty_label='Choose a worker', label='Person')
    date = forms.DateField(widget=forms.DateInput(attrs=DATE, format='%Y-%m-%d'),
                           help_text="For a night shift's morning punch, pick the next day.")
    time = forms.TimeField(widget=forms.TimeInput(attrs={'type': 'time', 'autofocus': True}))
    note = forms.CharField(max_length=200, required=False, label='Note (why it was added)')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['worker'].queryset = people()

    def when(self):
        return datetime.combine(self.cleaned_data['date'], self.cleaned_data['time'])


class ShiftForm(_Bootstrap, forms.Form):
    """A shift for one or more workers from one date to another."""
    workers = WorkerChoices(queryset=Worker.objects.none(), widget=forms.SelectMultiple(attrs={'size': 12}),
                            help_text='Hold Ctrl to choose several, Shift for a block.')
    from_date = forms.DateField(label='From (this day included)', widget=forms.DateInput(attrs=DATE, format='%Y-%m-%d'))
    to_date = forms.DateField(label='To (this day included)', widget=forms.DateInput(attrs=DATE, format='%Y-%m-%d'))
    shift = forms.ChoiceField(choices=lambda: [('', 'Choose a shift')] + shifts.choices())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['workers'].queryset = people()

    def clean(self):
        data = super().clean()
        if data.get('from_date') and data.get('to_date') and data['to_date'] < data['from_date']:
            self.add_error('to_date', 'The to date must not be before the from date.')
        return data


class ImportForm(_Bootstrap, forms.Form):
    file = forms.FileField(label='CSV file')


class FetchForm(_Bootstrap, forms.Form):
    date_from = forms.DateField(label='From', widget=forms.DateInput(attrs=DATE, format='%Y-%m-%d'))
    date_to = forms.DateField(label='To', widget=forms.DateInput(attrs=DATE, format='%Y-%m-%d'))


class AssignCodeForm(_Bootstrap, forms.Form):
    """Give a code that punched with nobody to own it to a worker."""
    worker = WorkerChoice(queryset=Worker.objects.none(), empty_label='Choose a worker')
    replace = forms.BooleanField(required=False, label='Replace the code the worker already has')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # active workers, those with no code yet first: the likely owners
        no_code = Case(When(Q(emp_code__isnull=True) | Q(emp_code=''), then=0), default=1, output_field=IntegerField())
        self.fields['worker'].queryset = (Worker.objects.filter(is_active=True).annotate(has_code=no_code)
                                          .order_by('has_code', 'worker_name'))
