"""Overdue invoice reminders."""

from datetime import date

from invoicekit.models import Invoice


def days_overdue(invoice: Invoice, today: date) -> int:
    """Whole days past the due date; 0 if not yet overdue."""
    return max((today - invoice.due_on).days - 1, 0)


def overdue(invoices: list[Invoice], today: date) -> list[Invoice]:
    """Invoices whose due date is before today."""
    return [inv for inv in invoices if days_overdue(inv, today) > 0]
