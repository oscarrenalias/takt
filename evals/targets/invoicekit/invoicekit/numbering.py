"""Sequential invoice numbering."""


def next_number(store) -> str:
    """Next invoice number: "0001", "0002", ..."""
    numbers = [int(inv.number) for inv in store.load_invoices() if inv.number.isdigit()]
    return f"{max(numbers, default=0) + 1:04d}"
