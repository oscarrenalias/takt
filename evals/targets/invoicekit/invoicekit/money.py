"""Integer-cents money helpers."""

from decimal import Decimal, InvalidOperation


def to_cents(amount: str) -> int:
    """Convert a decimal string such as "12.34" to integer cents."""
    try:
        value = Decimal(amount.strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError(f"invalid amount: {amount!r}") from exc
    cents = value * 100
    if cents != cents.to_integral_value():
        raise ValueError(f"amount has more than two decimal places: {amount!r}")
    return int(cents)


def format_cents(cents: int) -> str:
    """Format integer cents as a decimal string such as "12.34"."""
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{whole}.{frac:02d}"
