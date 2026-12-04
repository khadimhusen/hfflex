from datetime import date

from django import template

from crm.querysets import is_hr

from ..api_serializers import hours_text

register = template.Library()


@register.filter
def can_see_attendance(user):
    return is_hr(user)


@register.filter
def clock(value, day=None):
    """'08:00', with the date added when it is not the row's own day (a night shift's out)."""
    if not value:
        return ''
    if isinstance(day, date) and value.date() != day:
        return value.strftime('%H:%M (%d/%m)')
    return value.strftime('%H:%M')


@register.filter
def hours(minutes):
    return hours_text(minutes or 0)
