from datetime import date

from invoicekit.models import Customer, Invoice, LineItem
from invoicekit.storage import Store


def test_missing_file_is_empty(tmp_path):
    store = Store(tmp_path / "data.json")
    assert store.load_customers() == []
    assert store.load_invoices() == []


def test_roundtrip(tmp_path):
    store = Store(tmp_path / "data.json")
    customers = [Customer("c1", "Acme", "a@example.com")]
    invoices = [Invoice("0001", "c1", date(2025, 1, 1), date(2025, 1, 31), [LineItem("x", 2, 500)], 0.1)]
    store.save_customers(customers)
    store.save_invoices(invoices)
    assert store.load_customers() == customers
    assert store.load_invoices() == invoices


def test_saving_one_kind_keeps_the_other(tmp_path):
    store = Store(tmp_path / "data.json")
    store.save_customers([Customer("c1", "Acme")])
    store.save_invoices([])
    assert store.load_customers() == [Customer("c1", "Acme")]
