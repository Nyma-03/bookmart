import re
from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()


def _group(whole):
    if len(whole) <= 3:
        return whole
    head, tail = whole[:-3], whole[-3:]
    return re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head) + "," + tail


@register.filter
def money(value):
    """৳1,23,456.00 (Bangladeshi lakh/crore grouping)."""
    try:
        n = Decimal(value or 0).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return value
    whole, frac = f"{abs(n):.2f}".split(".")
    return f"{'-' if n < 0 else ''}৳{_group(whole)}.{frac}"


@register.filter
def num(value):
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        return value
    return f"{'-' if n < 0 else ''}{_group(str(abs(n)))}"


@register.filter
def status_class(status):
    return {"Paid": "ok", "Partial": "warn", "Unpaid": "bad", "Draft": "muted",
            "Confirmed": "ok", "Cancelled": "bad"}.get(str(status), "muted")


@register.filter
def mul(a, b):
    try:
        return Decimal(a) * Decimal(b)
    except (InvalidOperation, TypeError, ValueError):
        return 0
