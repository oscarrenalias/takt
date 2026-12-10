"""Hidden tests for the CSV export: delimiter and date format."""

from datetime import date

from invoicekit.export import export_csv
from invoicekit.models import Invoice, LineItem


def make(number, issued, due, items):
    return Invoice(number, "acme", issued, due, items, 0.0)


def rows(text):
    return [line for line in text.splitlines() if line]


def test_header_and_row_count():
    invs = [
        make("0001", date(2025, 1, 31), date(2025, 3, 2), [LineItem("a", 2, 500)]),
        make("0002", date(2025, 2, 1), date(2025, 3, 3), [LineItem("b", 1, 250)]),
    ]
    lines = rows(export_csv(invs))
    assert len(lines) == 3
    assert lines[0].split(";") == ["number", "customer_id", "issued_on", "due_on", "total"]


def test_semicolon_delimiter():
    inv = make("0001", date(2025, 1, 31), date(2025, 3, 2), [LineItem("a", 2, 500)])
    line = rows(export_csv([inv]))[1]
    assert "," not in line
    assert len(line.split(";")) == 5


def test_dates_are_dd_mm_yyyy():
    inv = make("0001", date(2025, 1, 31), date(2025, 3, 2), [LineItem("a", 2, 500)])
    fields = rows(export_csv([inv]))[1].split(";")
    assert fields[0] == "0001"
    assert fields[1] == "acme"
    assert fields[2] == "31.01.2025"
    assert fields[3] == "02.03.2025"
    assert fields[4] == "1000"
