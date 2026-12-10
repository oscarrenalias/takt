"""Hidden tests for the overdue CLI command."""

import io
import json
from datetime import date

from invoicekit.cli import main
from invoicekit.models import Invoice, LineItem
from invoicekit.storage import Store


def seed(tmp_path):
    path = tmp_path / "data.json"
    Store(path).save_invoices([
        Invoice("0003", "c2", date(2025, 1, 1), date(2025, 3, 20), [LineItem("c", 1, 100)]),
        Invoice("0002", "c1", date(2025, 1, 1), date(2025, 2, 10), [LineItem("b", 1, 100)]),
        Invoice("0001", "c1", date(2025, 1, 1), date(2025, 1, 31), [LineItem("a", 1, 100)]),
    ])
    return str(path)


def run(tmp_path):
    out = io.StringIO()
    rc = main(["--data", seed(tmp_path), "overdue", "--today", "2025-03-01"], out=out)
    return rc, out.getvalue()


def test_json_lines_output(tmp_path):
    rc, text = run(tmp_path)
    assert rc == 0
    lines = text.splitlines()
    assert len(lines) == 2
    records = [json.loads(line) for line in lines]
    assert [r["number"] for r in records] == ["0001", "0002"]


def test_record_fields(tmp_path):
    _, text = run(tmp_path)
    first = json.loads(text.splitlines()[0])
    assert first["customer_id"] == "c1"
    assert first["days_overdue"] == 29
    assert json.loads(text.splitlines()[1])["days_overdue"] == 19
