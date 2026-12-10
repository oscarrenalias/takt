"""Tax calculation."""

from decimal import Decimal, ROUND_HALF_UP


def tax_for(subtotal_cents: int, rate: float) -> int:
    """Tax in cents on a subtotal, rounded half-up to the nearest cent."""
    raw = Decimal(subtotal_cents) * Decimal(str(rate))
    return int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
