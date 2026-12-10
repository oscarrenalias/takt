"""Hidden tests for overdue_fee."""

from datetime import date, timedelta

from invoicekit.models import Invoice, LineItem
from invoicekit.reminders import overdue_fee

DUE = date(2025, 1, 31)


def invoice(total_cents=10000):
    return Invoice("0001", "c1", date(2025, 1, 1), DUE, [LineItem("x", 1, total_cents)])


def fee(days, total_cents=10000):
    return overdue_fee(invoice(total_cents), DUE + timedelta(days=days))


def test_not_overdue_no_fee():
    assert fee(0) == 0
    assert fee(-5) == 0


def test_first_started_period():
    assert fee(1) == 200
    assert fee(30) == 200


def test_second_period():
    assert fee(31) == 400
    assert fee(60) == 400


def test_cap_at_ten_percent():
    assert fee(120) == 800
    assert fee(121) == 1000
    assert fee(400) == 1000


def test_scales_with_total():
    assert fee(1, 25000) == 500
    assert isinstance(fee(1), int)
