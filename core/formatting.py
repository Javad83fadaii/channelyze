"""Shared Persian number and Jalali date formatting helpers.

All user-facing numbers in the panel go through ``format_fa_number`` (and the
matching JavaScript helper in ``static/js/fa-format.js``) so that digits are
Persian and thousands/decimal separators are the Persian characters.  Dates
are stored as Gregorian in the database and only converted to Jalali when
displayed.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.utils import timezone

FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
_EN_TO_FA = str.maketrans("0123456789", FA_DIGITS)
THOUSANDS_SEPARATOR = "٬"
DECIMAL_SEPARATOR = "٫"
MINUS_SIGN = "−"


def to_fa_digits(value) -> str:
    """Replace ASCII digits with Persian digits, leaving other text alone."""

    if value is None:
        return ""
    return str(value).translate(_EN_TO_FA)


def format_fa_number(value, maximum_fraction_digits: int = 2) -> str:
    """Format ``value`` using Persian digits and Persian separators.

    ``None`` and empty values become an em dash.  There is deliberately no
    K/M abbreviation: every number is shown in full with an explicit Persian
    thousands separator.
    """

    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "بله" if value else "خیر"
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return to_fa_digits(value)
    if not number.is_finite():
        return str(value)

    digits = max(0, int(maximum_fraction_digits))
    quantum = Decimal(1).scaleb(-digits)
    try:
        rounded = number.quantize(quantum, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return str(value)

    negative = rounded < 0
    text = format(abs(rounded), "f")
    if "." in text:
        whole, fraction = text.split(".", 1)
        fraction = fraction.rstrip("0")
    else:
        whole, fraction = text, ""
    whole = f"{int(whole):,}".replace(",", THOUSANDS_SEPARATOR)
    result = whole + (DECIMAL_SEPARATOR + fraction if fraction else "")
    if negative and result.strip("۰٬٫") != "":
        result = MINUS_SIGN + result
    return to_fa_digits(result)


def format_fa_percent(value, maximum_fraction_digits: int = 2) -> str:
    if value is None or value == "":
        return "—"
    return format_fa_number(value, maximum_fraction_digits) + "٪"


# --- Jalali (Solar Hijri) calendar ------------------------------------------
# Conversion algorithm from the well-known jalaali-js implementation.


def _div(a: int, b: int) -> int:
    return int(a / b)


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Convert a Gregorian date to a Jalali ``(year, month, day)`` tuple."""

    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        355666
        + (365 * gy)
        + _div(gy2 + 3, 4)
        - _div(gy2 + 99, 100)
        + _div(gy2 + 399, 400)
        + gd
        + g_d_m[gm - 1]
    )
    jy = -1595 + (33 * _div(days, 12053))
    days %= 12053
    jy += 4 * _div(days, 1461)
    days %= 1461
    if days > 365:
        jy += _div(days - 1, 365)
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + _div(days, 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + _div(days - 186, 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def _coerce_local_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value
    if isinstance(value, date):
        return value
    return None


def format_jalali(value, pattern: str = "%Y/%m/%d %H:%M") -> str:
    """Return a Jalali-formatted date/time string with Persian digits."""

    local = _coerce_local_date(value)
    if local is None:
        if value in (None, ""):
            return "—"
        return to_fa_digits(value)
    jy, jm, jd = gregorian_to_jalali(local.year, local.month, local.day)
    replacements = {
        "%Y": f"{jy:04d}",
        "%m": f"{jm:02d}",
        "%d": f"{jd:02d}",
        "%H": f"{local.hour:02d}",
        "%M": f"{local.minute:02d}",
        "%S": f"{local.second:02d}",
    }
    output = pattern
    for token, replacement in replacements.items():
        output = output.replace(token, replacement)
    return to_fa_digits(output)


def format_jalali_date(value) -> str:
    return format_jalali(value, "%Y/%m/%d")


def format_jalali_datetime(value) -> str:
    return format_jalali(value, "%Y/%m/%d %H:%M")
