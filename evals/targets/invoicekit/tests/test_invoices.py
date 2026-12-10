from datetime import date

import pytest

from invoicekit.invoices import list_invoices, subtotal, total
from invoicekit.models import Invoice, LineItem


class FakeStore:
    def __init__(self, invoices):
        self._invoices = invoices

    def load_invoices(self):
        return list(self._invoices)


def make(number, items=None, tax_rate=0.0):
    return Invoice(number, "c1", date(2025, 1, 1), date(2025, 1, 31), items or [], tax_rate)


def test_subtotal_and_total():
    inv = make("0001", [LineItem("a", 2, 1000), LineItem("b", 1, 550)], 0.1)
    assert subtotal(inv) == 2550
    assert total(inv) == 2550 + 255


def test_total_rounds_tax_half_up():
    inv = make("0001", [LineItem("a", 1, 25)], 0.1)
    assert total(inv) == 28


def test_empty_invoice():
    assert total(make("0001")) == 0


def test_list_invoices_pagination():
    store = FakeStore([make(f"{n:04d}") for n in range(5, 0, -1)])
    assert [i.number for i in list_invoices(store, page=1, page_size=2)] == ["0001", "0002"]
    assert [i.number for i in list_invoices(store, page=3, page_size=2)] == ["0005"]
    assert list_invoices(store, page=4, page_size=2) == []
    assert len(list_invoices(store)) == 5


def test_list_invoices_bad_args():
    with pytest.raises(ValueError):
        list_invoices(FakeStore([]), page=0)
