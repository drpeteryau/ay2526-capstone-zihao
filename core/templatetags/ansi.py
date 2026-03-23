from ansi2html import Ansi2HTMLConverter
from django import template
from django.utils.safestring import mark_safe

register = template.Library()
converter = Ansi2HTMLConverter(inline=True, scheme="xterm")


@register.filter
def ansi_to_html(value):
    if value is None:
        return ""
    return mark_safe(converter.convert(str(value), full=False))
