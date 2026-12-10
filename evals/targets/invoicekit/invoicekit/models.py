"""Domain dataclasses. All amounts are in cents."""

from dataclasses import dataclass, field
from datetime import date


@dataclass
class Customer:
    id: str
    name: str
    email: str = ""


@dataclass
class LineItem:
    description: str
    quantity: int
    unit_price_cents: int


@dataclass
class Invoice:
    number: str
    customer_id: str
    issued_on: date
    due_on: date
    items: list[LineItem] = field(default_factory=list)
    tax_rate: float = 0.0
