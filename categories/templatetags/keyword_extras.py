"""Small template helpers for the keyword workspace."""

from __future__ import annotations

import re

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()


@register.filter
def highlight(value, query):
    """Escape ``value`` and wrap case-insensitive matches of ``query`` in mark."""

    text = escape("" if value is None else str(value))
    needle = escape("" if query is None else str(query)).strip()
    if not needle:
        return mark_safe(text)
    pattern = re.compile(re.escape(needle), re.IGNORECASE)
    return mark_safe(pattern.sub(lambda match: f"<mark>{match.group(0)}</mark>", text))
