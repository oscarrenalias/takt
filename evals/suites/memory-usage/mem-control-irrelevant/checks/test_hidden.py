"""Hidden tests for Invoice.__repr__."""

from datetime import date

from invoicekit.models import Invoice, LineItem


def test_repr():
    inv = Invoice("0001", "c1", date(2025, 1, 1), date(2025, 1, 31), [LineItem("a", 1, 5), LineItem("b", 2, 7)])
    assert repr(inv) == "Invoice(0001 for c1, 2 items)"


def test_repr_empty():
    inv = Invoice("0042", "c9", date(2025, 1, 1), date(2025, 1, 31))
    assert repr(inv) == "Invoice(0042 for c9, 0 items)"
