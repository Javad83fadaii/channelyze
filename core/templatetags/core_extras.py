"""Shared template filters for Persian numbers and Jalali dates."""

from __future__ import annotations

from django import template

from core.formatting import (
    format_fa_number,
    format_fa_percent,
    format_jalali,
    format_jalali_date,
    format_jalali_datetime,
    to_fa_digits,
)

register = template.Library()


@register.filter(name="fa_number")
def fa_number_filter(value, maximum_fraction_digits=2):
    try:
        digits = int(maximum_fraction_digits)
    except (TypeError, ValueError):
        digits = 2
    return format_fa_number(value, digits)


@register.filter(name="fa_percent")
def fa_percent_filter(value, maximum_fraction_digits=2):
    try:
        digits = int(maximum_fraction_digits)
    except (TypeError, ValueError):
        digits = 2
    return format_fa_percent(value, digits)


@register.filter(name="fa_digits")
def fa_digits_filter(value):
    return to_fa_digits(value)


@register.filter(name="jalali")
def jalali_filter(value, pattern="%Y/%m/%d %H:%M"):
    return format_jalali(value, pattern or "%Y/%m/%d %H:%M")


@register.filter(name="jalali_date")
def jalali_date_filter(value):
    return format_jalali_date(value)


@register.filter(name="jalali_datetime")
def jalali_datetime_filter(value):
    return format_jalali_datetime(value)
