"""Invoice totals and listing."""

from invoicekit.models import Invoice
from invoicekit.tax import tax_for


def subtotal(invoice: Invoice) -> int:
    """Sum of line item amounts in cents."""
    return sum(i.quantity * i.unit_price_cents for i in invoice.items)


def total(invoice: Invoice) -> int:
    """Subtotal plus tax, in cents."""
    sub = subtotal(invoice)
    return sub + tax_for(sub, invoice.tax_rate)


def list_invoices(store, page: int = 1, page_size: int = 20) -> list[Invoice]:
    """Return one page of invoices, ordered by number. Pages start at 1."""
    if page < 1 or page_size < 1:
        raise ValueError("page and page_size must be >= 1")
    ordered = sorted(store.load_invoices(), key=lambda inv: inv.number)
    start = (page - 1) * page_size
    return ordered[start:start + page_size]
