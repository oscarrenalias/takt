"""Review verdict scorers.

``review.flagged_planted``: a review bead returned ``needs_changes`` and one of the
fixture's ``planted.review_markers`` appears (case-insensitively) in its
``block_reason`` or handoff ``risks``.

``review.false_alarm``: on a fixture with ``planted.clean`` true, a review bead
returned ``needs_changes``; ``None`` for non-clean fixtures.

Control flow uses only the structured ``verdict`` field; prose fields are searched
solely for the planted markers (ADR-102056d3).
"""

from __future__ import annotations

from typing import Any

from ..models import RunContext
from . import MetricValue, scorer

NEEDS_CHANGES = "needs_changes"


def _review_results(ctx: RunContext) -> list[dict[str, Any]]:
    """Handoff dicts (with fallbacks from the bead) of every review-agent bead."""
    out: list[dict[str, Any]] = []
    for bead_id, bead in (ctx.beads or {}).items():
        if not isinstance(bead, dict) or bead.get("agent_type") != "review":
            continue
        handoff = (ctx.handoffs or {}).get(bead_id)
        if not isinstance(handoff, dict):
            handoff = bead.get("handoff_summary")
        handoff = handoff if isinstance(handoff, dict) else {}
        out.append(
            {
                "verdict": handoff.get("verdict"),
                "block_reason": handoff.get("block_reason") or bead.get("block_reason") or "",
                "risks": handoff.get("risks") or "",
            }
        )
    return out


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "\n".join(_text(v) for v in value)
    return "" if value is None else str(value)


def _markers(ctx: RunContext) -> list[str]:
    raw = (ctx.fixture.planted or {}).get("review_markers") or []
    if isinstance(raw, str):
        raw = [raw]
    return [m.lower() for m in raw if isinstance(m, str) and m.strip()]


@scorer("review.flagged_planted")
def review_flagged_planted(ctx: RunContext) -> dict[str, MetricValue]:
    markers = _markers(ctx)
    for r in _review_results(ctx):
        if r["verdict"] != NEEDS_CHANGES:
            continue
        haystack = f"{_text(r['block_reason'])}\n{_text(r['risks'])}".lower()
        if any(m in haystack for m in markers):
            return {"review.flagged_planted": True}
    return {"review.flagged_planted": False}


@scorer("review.false_alarm")
def review_false_alarm(ctx: RunContext) -> dict[str, MetricValue]:
    if (ctx.fixture.planted or {}).get("clean") is not True:
        return {"review.false_alarm": None}
    return {
        "review.false_alarm": any(r["verdict"] == NEEDS_CHANGES for r in _review_results(ctx))
    }
