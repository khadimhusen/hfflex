"""The old app's meeting form. These forms only collect and re-display what was typed; the saving
rules are the API's (MeetingSerializer), so both apps behave the same."""
from django import forms
from django.contrib.auth.models import User
from django.db.models import Q
from django.utils import timezone

from task.choices import PRIORITY

from .api_serializers import full_name
from .models import MEETING_TYPES

PRIORITY_CHOICES = [(value, label.title()) for value, label in PRIORITY]


def user_choices(also=()):
    """(id, name) for every active user, plus the ids in `also` (people already on a meeting)."""
    users = User.objects.filter(Q(is_active=True) | Q(pk__in=list(also))).order_by('first_name', 'username')
    return [(user.pk, full_name(user)) for user in users]


def _input(widget=forms.TextInput, **attrs):
    attrs.setdefault('class', 'form-control form-control-sm')
    return widget(attrs=attrs)


class MeetingForm(forms.Form):
    title = forms.CharField(max_length=300, widget=_input())
    meeting_type = forms.ChoiceField(label='Type', choices=MEETING_TYPES, widget=_input(forms.Select))
    meeting_date = forms.DateField(label='Date', widget=forms.DateInput(
        format='%Y-%m-%d', attrs={'type': 'date', 'class': 'form-control form-control-sm'}))
    meeting_time = forms.TimeField(label='Time', required=False, widget=forms.TimeInput(
        format='%H:%M', attrs={'type': 'time', 'class': 'form-control form-control-sm'}))
    location = forms.CharField(required=False, max_length=300, widget=_input())
    agenda = forms.CharField(required=False)
    minutes = forms.CharField(required=False)
    next_meeting_at = forms.DateTimeField(
        label='Next meeting', required=False, input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S'],
        widget=forms.DateTimeInput(format='%Y-%m-%dT%H:%M',
                                   attrs={'type': 'datetime-local', 'class': 'form-control form-control-sm'}))
    attendees = forms.TypedMultipleChoiceField(coerce=int, required=False, widget=forms.CheckboxSelectMultiple)

    def __init__(self, *args, users, **kwargs):
        super().__init__(*args, **kwargs)
        # people already ticked come first, so they are seen without scrolling or searching
        ticked = {str(pk) for pk in (self['attendees'].value() or [])}
        self.fields['attendees'].choices = sorted(users, key=lambda row: str(row[0]) not in ticked)
        if not self.is_bound:
            self.fields['meeting_date'].initial = timezone.now().date()


class OutsidePersonForm(forms.Form):
    name = forms.CharField(max_length=200, required=False, widget=_input(placeholder='Name'))
    organisation = forms.CharField(max_length=200, required=False, widget=_input(placeholder='Organisation'))

    def clean(self):
        data = super().clean()
        if data.get('organisation') and not data.get('name'):
            self.add_error('name', "Type the person's name.")
        return data


class ActionItemForm(forms.Form):
    id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    description = forms.CharField(max_length=500, required=False, widget=_input(placeholder='What needs to be done'))
    owner = forms.TypedChoiceField(coerce=int, required=False, empty_value=None, widget=_input(forms.Select))
    due_date = forms.DateField(required=False, widget=forms.DateInput(
        format='%Y-%m-%d', attrs={'type': 'date', 'class': 'form-control form-control-sm'}))
    priority = forms.ChoiceField(choices=PRIORITY_CHOICES, required=False, initial='NORMAL',
                                 widget=_input(forms.Select))

    def __init__(self, *args, users, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['owner'].choices = [('', '- owner -')] + users

    def clean(self):
        data = super().clean()
        # A row nobody filled in is simply dropped; a started row needs all three.
        data['blank'] = not (data.get('description') or data.get('owner') or data.get('due_date') or self.errors)
        if not data['blank']:
            for field, message in (('description', 'Describe what needs to be done.'),
                                   ('owner', 'Choose who owns it.'), ('due_date', 'Set a due date.')):
                if not data.get(field) and field not in self.errors:
                    self.add_error(field, message)
        return data


OutsideFormSet = forms.formset_factory(OutsidePersonForm, extra=0, can_delete=True)
ActionItemFormSet = forms.formset_factory(ActionItemForm, extra=0, can_delete=True)


def kept_rows(formset):
    """The cleaned data of the rows that were not removed and not left empty."""
    return [form.cleaned_data for form in formset.forms
            if form.cleaned_data and not form.cleaned_data.get('DELETE')]
