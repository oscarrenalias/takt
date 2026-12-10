import io
from datetime import date

from invoicekit.cli import main
from invoicekit.models import Invoice, LineItem
from invoicekit.storage import Store


def seed(tmp_path):
    path = tmp_path / "data.json"
    Store(path).save_invoices([
        Invoice("0002", "c1", date(2025, 2, 1), date(2025, 3, 1), [LineItem("b", 1, 100)]),
        Invoice("0001", "c1", date(2025, 1, 1), date(2025, 1, 31), [LineItem("a", 2, 1000)], 0.1),
    ])
    return str(path)


def test_list(tmp_path):
    out = io.StringIO()
    assert main(["--data", seed(tmp_path), "list"], out=out) == 0
    lines = out.getvalue().splitlines()
    assert lines[0].startswith("0001") and "22.00" in lines[0]
    assert lines[1].startswith("0002")


def test_show(tmp_path):
    out = io.StringIO()
    assert main(["--data", seed(tmp_path), "show", "0001"], out=out) == 0
    text = out.getvalue()
    assert "Invoice 0001" in text
    assert "a x2 @ 10.00 = 20.00" in text
    assert "Total: 22.00" in text


def test_show_missing(tmp_path, capsys):
    assert main(["--data", seed(tmp_path), "show", "9999"], out=io.StringIO()) == 1
    assert "not found" in capsys.readouterr().err
