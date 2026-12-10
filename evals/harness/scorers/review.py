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

from ..extensions import esc, register_sample_hook, register_section
from ..metrics import HIGHER_BETTER, LOWER_BETTER, metric
from ..models import RunContext
from . import MetricValue, scorer

NEEDS_CHANGES = "needs_changes"

FLAGGED = [metric("review.flagged_planted", "Caught the planted bug",
                  "The review asked for changes and named the bug the fixture planted.", "bool", HIGHER_BETTER,
                  phrase="caught the planted bug")]
FALSE_ALARM = [metric("review.false_alarm", "False alarm",
                      "The review asked for changes on code that was actually clean.", "bool", LOWER_BETTER,
                      phrase="raised a false alarm", inverted=True, outcome_label="No false alarm")]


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


@scorer("review.flagged_planted", metrics=FLAGGED)
def review_flagged_planted(ctx: RunContext) -> dict[str, MetricValue]:
    markers = _markers(ctx)
    for r in _review_results(ctx):
        if r["verdict"] != NEEDS_CHANGES:
            continue
        haystack = f"{_text(r['block_reason'])}\n{_text(r['risks'])}".lower()
        if any(m in haystack for m in markers):
            return {"review.flagged_planted": True}
    return {"review.flagged_planted": False}


@scorer("review.false_alarm", metrics=FALSE_ALARM)
def review_false_alarm(ctx: RunContext) -> dict[str, MetricValue]:
    if (ctx.fixture.planted or {}).get("clean") is not True:
        return {"review.false_alarm": None}
    return {
        "review.false_alarm": any(r["verdict"] == NEEDS_CHANGES for r in _review_results(ctx))
    }


# --------------------------------------------------------------------------
# Run-detail section: verdict_findings
# --------------------------------------------------------------------------


def _reviews(detail: dict[str, Any]) -> list[dict[str, Any]]:
    return [h for h in detail.get("handoffs") or [] if h.get("verdict") or h.get("risks")]


def _render_verdict_findings(detail: dict[str, Any]) -> str:
    rows = _reviews(detail)
    if not rows:
        return '<p class="muted"><em>no verdict recorded</em></p>'
    out = []
    for h in rows:
        verdict = h.get("verdict") or "(none)"
        cls = "pass" if verdict == "approved" else "fail"
        parts = [f'<p><b>Verdict</b> <span class="{cls}">{esc(verdict)}</span></p>']
        if h.get("block_reason"):
            parts.append(f'<p class="fail">Blocked: {esc(h["block_reason"])}</p>')
        if h.get("risks"):
            parts.append(f'<p>Risks: {esc(h["risks"])}</p>')
        out.append("".join(parts))
    return "".join(out)


def _text_verdict_findings(detail: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for h in _reviews(detail):
        lines.append(f"- verdict: {h.get('verdict') or '(none)'}; blocked: {h.get('block_reason') or '-'}; "
                     f"risks: {h.get('risks') or '-'}")
    return lines or ["_no verdict recorded_"]


register_section("verdict_findings", "Verdict and findings", _render_verdict_findings, _text_verdict_findings)


# --------------------------------------------------------------------------
# Sample data
# --------------------------------------------------------------------------


def _sample_artifacts(ctx: dict[str, Any]) -> None:
    m, handoff = ctx["metrics"], ctx["handoff"]
    flagged = m.get("review.flagged_planted") is True
    alarm = m.get("review.false_alarm") is True
    if flagged or alarm:
        handoff["verdict"] = NEEDS_CHANGES
        handoff["risks"] = "list_invoices page 2 repeats an item (off-by-one in pagination)" if flagged \
            else "Could not confirm the refactor keeps behaviour identical"
        handoff["block_reason"] = "Changes requested"
    else:
        handoff["verdict"] = "approved"


register_sample_hook("review.flagged_planted", artifacts=_sample_artifacts)
register_sample_hook("review.false_alarm", artifacts=_sample_artifacts)
