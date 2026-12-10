---
id: ADR-5e1c7a42
title: Monetary values are integer cents and averages use banker's rounding
status: approved
created_at: '2026-03-02T09:00:00+00:00'
authors:
- Eval Fixture
description: All derived monetary values are integer cents; any division that must be rounded uses banker's rounding (round half to even).
accepted_at: '2026-03-02T10:00:00+00:00'
superseded_at: null
superseded_by: null
supersedes: []
tags:
- money
- reporting
related_specs: []
related_beads: []
review_after: null
---

# Monetary values are integer cents and averages use banker's rounding

## Summary

> In the context of reporting on invoice amounts, facing accumulated rounding bias and float drift, we decided that every derived monetary value is an integer number of cents and that any rounding of a division uses banker's rounding (round half to even), to achieve unbiased totals across large reports, accepting that results differ from half-up rounding on exact halves.

## Context

Half-up rounding systematically inflates averages over many invoices. Floats introduce drift. Finance asked for reports that reconcile with the ledger, which rounds half to even.

## Decision

**Reports return integer cents, never floats or decimal strings. Whenever a report divides cents (averages, shares), the quotient is rounded half to even (`decimal.ROUND_HALF_EVEN`).**

## Consequences

### Positive

* Reports reconcile with the ledger.

### Negative

* Exact halves round differently from what users expect from half-up.
