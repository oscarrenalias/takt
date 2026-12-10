"""Reference tests for invoicekit.reminders (fixture-validity only; never given to the agent)."""

from datetime import date

from invoicekit.models import Invoice
from invoicekit.reminders import days_overdue, overdue


def make(number, due_on):
    return Invoice(number, "c1", date(2025, 1, 1), due_on)


def test_days_overdue_counts_whole_days():
    assert days_overdue(make("1", date(2025, 1, 10)), date(2025, 1, 15)) == 5


def test_one_day_overdue():
    assert days_overdue(make("1", date(2025, 1, 10)), date(2025, 1, 11)) == 1


def test_due_today_is_not_overdue():
    assert days_overdue(make("1", date(2025, 1, 10)), date(2025, 1, 10)) == 0


def test_not_yet_due_is_zero():
    assert days_overdue(make("1", date(2025, 1, 10)), date(2025, 1, 5)) == 0


def test_overdue_includes_invoice_one_day_late():
    late = make("1", date(2025, 1, 10))
    due_today = make("2", date(2025, 1, 11))
    future = make("3", date(2025, 2, 1))
    assert overdue([late, due_today, future], date(2025, 1, 11)) == [late]
