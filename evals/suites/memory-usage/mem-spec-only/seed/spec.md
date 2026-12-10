---
name: Overdue invoice fees
id: spec-7d2a4c18
description: Fee rules for overdue invoices - 2% per started 30 days overdue, capped at 10% of the invoice total
dependencies: null
priority: medium
complexity: null
status: planned
tags:
- fees
- reminders
scope:
  in: null
  out: null
feature_root_id: null
---

# Overdue invoice fees

## Objective

Define how late fees are charged on overdue invoices so that the implementation and finance agree.

## Fee rules

* An invoice that is not overdue (days overdue is 0) has no fee.
* The fee is 2% of the invoice total for each **started** period of 30 days overdue. 1 to 30 days overdue is one period (2%), 31 to 60 days is two periods (4%), and so on.
* The total fee is capped at 10% of the invoice total, so it never grows beyond 150 days overdue.
* The fee is an integer number of cents, rounded half up to the nearest cent.

## Acceptance Criteria

* Fees follow the rules above for every overdue invoice.
