from datetime import date

from invoicekit.models import Invoice
from invoicekit.numbering import next_number


class FakeStore:
    def __init__(self, numbers):
        self._invoices = [Invoice(n, "c1", date(2025, 1, 1), date(2025, 1, 31)) for n in numbers]

    def load_invoices(self):
        return list(self._invoices)


def test_first_number():
    assert next_number(FakeStore([])) == "0001"


def test_increments():
    assert next_number(FakeStore(["0001"])) == "0002"
    assert next_number(FakeStore(["0001", "0002", "0009"])) == "0010"
