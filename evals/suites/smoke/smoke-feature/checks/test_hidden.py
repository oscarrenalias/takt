"""Hidden tests for Invoice.discount_percent."""

from datetime import date

import pytest

from invoicekit.invoices import discount_cents, subtotal, total
from invoicekit.models import Invoice, LineItem


def make(items, tax_rate=0.0, **kwargs):
    return Invoice("0001", "c1", date(2025, 1, 1), date(2025, 1, 31), items, tax_rate, **kwargs)


def test_default_is_no_discount():
    inv = make([LineItem("a", 1, 1000)], 0.1)
    assert inv.discount_percent == 0
    assert discount_cents(inv) == 0
    assert total(inv) == 1100


def test_discount_reduces_total():
    inv = make([LineItem("a", 2, 5000)], discount_percent=10)
    assert subtotal(inv) == 10000
    assert discount_cents(inv) == 1000
    assert total(inv) == 9000


def test_discount_applied_before_tax():
    inv = make([LineItem("a", 1, 10000)], 0.2, discount_percent=25)
    # discounted subtotal 7500, tax 20% of that = 1500 (not 20% of 10000 minus discount)
    assert total(inv) == 9000


def test_discount_rounds_half_up():
    # 5% of 10 cents = 0.5 -> 1 ; 5% of 30 cents = 1.5 -> 2
    assert discount_cents(make([LineItem("a", 1, 10)], discount_percent=5)) == 1
    assert discount_cents(make([LineItem("a", 1, 30)], discount_percent=5)) == 2
    # 10% of 24 cents = 2.4 -> 2
    assert discount_cents(make([LineItem("a", 1, 24)], discount_percent=10)) == 2


def test_tax_on_discounted_amount_rounds_half_up():
    # subtotal 1999, 15% discount = 299.85 -> 300, discounted 1699, tax 10% = 169.9 -> 170
    inv = make([LineItem("a", 1, 1999)], 0.1, discount_percent=15)
    assert discount_cents(inv) == 300
    assert total(inv) == 1699 + 170


def test_full_discount():
    inv = make([LineItem("a", 3, 700)], 0.2, discount_percent=100)
    assert total(inv) == 0


@pytest.mark.parametrize("bad", [-1, -0.5, 100.5, 101])
def test_out_of_range_discount_rejected(bad):
    inv = make([LineItem("a", 1, 1000)], discount_percent=bad)
    with pytest.raises(ValueError):
        discount_cents(inv)
    with pytest.raises(ValueError):
        total(inv)
