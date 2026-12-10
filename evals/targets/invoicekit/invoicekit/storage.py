"""JSON-file storage for customers and invoices."""

import json
from datetime import date
from pathlib import Path

from invoicekit.models import Customer, Invoice, LineItem


def _invoice_to_dict(inv: Invoice) -> dict:
    return {
        "number": inv.number,
        "customer_id": inv.customer_id,
        "issued_on": inv.issued_on.isoformat(),
        "due_on": inv.due_on.isoformat(),
        "tax_rate": inv.tax_rate,
        "items": [
            {
                "description": i.description,
                "quantity": i.quantity,
                "unit_price_cents": i.unit_price_cents,
            }
            for i in inv.items
        ],
    }


def _invoice_from_dict(data: dict) -> Invoice:
    return Invoice(
        number=data["number"],
        customer_id=data["customer_id"],
        issued_on=date.fromisoformat(data["issued_on"]),
        due_on=date.fromisoformat(data["due_on"]),
        items=[LineItem(**i) for i in data.get("items", [])],
        tax_rate=data.get("tax_rate", 0.0),
    )


class Store:
    """Keeps customers and invoices in a single JSON file."""

    def __init__(self, path):
        self.path = Path(path)

    def _read(self) -> dict:
        if not self.path.exists():
            return {"customers": [], "invoices": []}
        with self.path.open() as fh:
            return json.load(fh)

    def _write(self, data: dict) -> None:
        with self.path.open("w") as fh:
            json.dump(data, fh, indent=2)

    def load_customers(self) -> list[Customer]:
        return [Customer(**c) for c in self._read().get("customers", [])]

    def load_invoices(self) -> list[Invoice]:
        return [_invoice_from_dict(i) for i in self._read().get("invoices", [])]

    def save_customers(self, customers: list[Customer]) -> None:
        data = self._read()
        data["customers"] = [
            {"id": c.id, "name": c.name, "email": c.email} for c in customers
        ]
        self._write(data)

    def save_invoices(self, invoices: list[Invoice]) -> None:
        data = self._read()
        data["invoices"] = [_invoice_to_dict(i) for i in invoices]
        self._write(data)
