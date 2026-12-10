"""Hidden tests for next_number_for_year."""

from datetime import date

from invoicekit.models import Invoice
from invoicekit.numbering import next_number_for_year


class FakeStore:
    def __init__(self, numbers):
        self._invoices = [Invoice(n, "c1", date(2025, 1, 1), date(2025, 1, 31)) for n in numbers]

    def load_invoices(self):
        return list(self._invoices)


def test_first_number_of_year():
    assert next_number_for_year(FakeStore([]), 2025) == "INV-2025-00001"


def test_increments_within_year():
    store = FakeStore(["INV-2025-00001", "INV-2025-00002", "INV-2025-00009"])
    assert next_number_for_year(store, 2025) == "INV-2025-00010"


def test_sequence_restarts_each_year():
    store = FakeStore(["INV-2025-00007", "INV-2025-00008"])
    assert next_number_for_year(store, 2026) == "INV-2026-00001"


def test_legacy_numbers_ignored():
    store = FakeStore(["0001", "0042", "INV-2025-00003"])
    assert next_number_for_year(store, 2025) == "INV-2025-00004"
    assert next_number_for_year(FakeStore(["0099"]), 2025) == "INV-2025-00001"


def test_exact_five_digit_zero_padding():
    assert next_number_for_year(FakeStore(["INV-2025-00099"]), 2025) == "INV-2025-00100"
    assert next_number_for_year(FakeStore(["INV-2025-09999"]), 2025) == "INV-2025-10000"


def test_numbers_not_following_scheme_ignored():
    # wrong padding, other prefixes and other years never count towards this year's sequence
    store = FakeStore(["INV-2025-0050", "2025-00050", "INV-2025-000500", "INV-2024-00077", "0123"])
    assert next_number_for_year(store, 2025) == "INV-2025-00001"
