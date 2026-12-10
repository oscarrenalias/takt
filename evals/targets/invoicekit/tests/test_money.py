import pytest

from invoicekit.money import format_cents, to_cents


def test_to_cents():
    assert to_cents("12.34") == 1234
    assert to_cents("5") == 500
    assert to_cents("0.07") == 7


def test_to_cents_rejects_garbage():
    with pytest.raises(ValueError):
        to_cents("abc")
    with pytest.raises(ValueError):
        to_cents("1.234")


def test_format_cents():
    assert format_cents(1234) == "12.34"
    assert format_cents(7) == "0.07"
    assert format_cents(0) == "0.00"
    assert format_cents(-250) == "-2.50"
