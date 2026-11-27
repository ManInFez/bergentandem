from django import template

from ..services import formatting

register = template.Library()


@register.filter
def phone(value):
    return formatting.as_phone_number(value)


@register.filter
def weight(value):
    return formatting.as_weight(value)


@register.filter
def astime(value):
    return formatting.as_time(value)


@register.filter
def get_item(mapping, key):
    try:
        return mapping[key]
    except (KeyError, IndexError, TypeError):
        return None
