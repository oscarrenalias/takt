"""Hidden tests for the helper rename."""

from invoicekit import storage


def test_helper_renamed():
    assert hasattr(storage, "_serialize_invoice")
    assert not hasattr(storage, "_invoice_to_dict")
