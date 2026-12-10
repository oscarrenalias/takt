# invoicekit

A small invoicing library. It models customers, invoices and line items,
computes subtotals and sales tax, numbers invoices sequentially and lists
them page by page.

All money is held as integer cents. Tax is rounded half-up to the nearest cent.

Run the tests from this directory with `python -m pytest -q`.
