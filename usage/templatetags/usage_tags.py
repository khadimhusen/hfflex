from django import template

from usage.services import is_tracked

register = template.Library()


@register.simple_tag(takes_context=True)
def usage_tracked(context):
    """True when the person looking at this page is measured by Screen Time."""
    request = context.get('request')
    return bool(request and is_tracked(getattr(request, 'user', None)))
