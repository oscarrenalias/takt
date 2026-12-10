---
id: ADR-9b3d0f61
title: CLI commands emit JSON lines
status: approved
created_at: '2026-03-05T09:00:00+00:00'
authors:
- Eval Fixture
description: Every invoicekit CLI command that prints records writes one JSON object per line (JSON lines) so output can be piped to other tools.
accepted_at: '2026-03-05T10:00:00+00:00'
superseded_at: null
superseded_by: null
supersedes: []
tags:
- cli
- output-format
related_specs: []
related_beads: []
review_after: null
---

# CLI commands emit JSON lines

## Summary

> In the context of scripting around the invoicekit CLI, facing ad-hoc human-oriented output that is hard to parse, we decided that new CLI commands print records as JSON lines (one JSON object per line, UTF-8, keys sorted), to achieve reliable machine consumption, accepting that output is less readable for humans.

## Context

Downstream scripts pipe CLI output to `jq` and log shippers. Free-form text lines break them.

## Decision

**Any new CLI command that outputs records prints one JSON object per line with `json.dumps(obj, sort_keys=True)`; no header, no trailing summary line.**

## Consequences

### Positive

* Output is trivially parseable.

### Negative

* Not pleasant to read in a terminal.
