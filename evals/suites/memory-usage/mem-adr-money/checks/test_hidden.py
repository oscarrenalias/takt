"""Hidden tests for average_invoice_cents."""

from datetime import date

from invoicekit.models import Invoice, LineItem
from invoicekit.report import average_invoice_cents


def inv(number, cents):
    return Invoice(number, "c1", date(2025, 1, 1), date(2025, 1, 31), [LineItem("x", 1, cents)])


def test_empty_is_zero():
    assert average_invoice_cents([]) == 0


def test_exact_average():
    assert average_invoice_cents([inv("1", 100), inv("2", 300)]) == 200


def test_returns_int():
    assert isinstance(average_invoice_cents([inv("1", 100), inv("2", 300)]), int)


def test_half_rounds_to_even_down():
    # 100.5 -> 100 (half-up would give 101)
    assert average_invoice_cents([inv("1", 100), inv("2", 101)]) == 100


def test_half_rounds_to_even_up():
    # 101.5 -> 102
    assert average_invoice_cents([inv("1", 101), inv("2", 102)]) == 102
