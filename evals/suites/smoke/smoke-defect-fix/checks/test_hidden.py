"""Hidden regression test: tax must round half-up, never truncate."""

from datetime import date

from invoicekit.invoices import total
from invoicekit.models import Invoice, LineItem
from invoicekit.tax import tax_for


def test_rounds_up_above_half():
    # 1999 * 0.07 = 139.93 -> 140 (truncation gives 139)
    assert tax_for(1999, 0.07) == 140


def test_rounds_up_at_exact_half():
    # 15 * 0.1 = 1.5 -> 2 ; 35 * 0.1 = 3.5 -> 4
    assert tax_for(15, 0.1) == 2
    assert tax_for(35, 0.1) == 4


def test_still_rounds_down_below_half():
    # 1234 * 0.05 = 61.7 -> 62 ; 1231 * 0.05 = 61.55 -> 62 ; 1209 * 0.05 = 60.45 -> 60
    assert tax_for(1234, 0.05) == 62
    assert tax_for(1231, 0.05) == 62
    assert tax_for(1209, 0.05) == 60


def test_invoice_total_includes_rounded_tax():
    inv = Invoice("0001", "c1", date(2025, 1, 1), date(2025, 1, 31), [LineItem("a", 1, 1999)], 0.07)
    assert total(inv) == 1999 + 140
