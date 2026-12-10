"""Command line interface: list and show invoices."""

import argparse
import sys

from invoicekit.invoices import list_invoices, total
from invoicekit.money import format_cents
from invoicekit.storage import Store


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="invoicekit")
    parser.add_argument("--data", default="invoices.json", help="path to the JSON data file")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list invoices")
    show = sub.add_parser("show", help="show one invoice")
    show.add_argument("number")
    return parser


def main(argv=None, out=None) -> int:
    out = out or sys.stdout
    args = build_parser().parse_args(argv)
    store = Store(args.data)
    if args.command == "list":
        for inv in list_invoices(store, page_size=10**9):
            print(f"{inv.number}  {inv.customer_id}  due {inv.due_on}  {format_cents(total(inv))}", file=out)
        return 0
    for inv in store.load_invoices():
        if inv.number == args.number:
            print(f"Invoice {inv.number}", file=out)
            print(f"Customer: {inv.customer_id}", file=out)
            print(f"Issued: {inv.issued_on}  Due: {inv.due_on}", file=out)
            for item in inv.items:
                line = item.quantity * item.unit_price_cents
                print(f"  {item.description} x{item.quantity} @ {format_cents(item.unit_price_cents)} = {format_cents(line)}", file=out)
            print(f"Total: {format_cents(total(inv))}", file=out)
            return 0
    print(f"invoice not found: {args.number}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
