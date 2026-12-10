"""Markdown rendering for eval results and history comparison.

``render_report(results_dir)`` turns ``runs.jsonl`` (+ ``eval.json``) into a
report; ``render_compare(a, b)`` diffs two history summaries. ``harness_error``
runs never contribute to rates; they are listed in their own section. Metrics
with no usable values (e.g. trace metrics on codex runs) render as ``n/a``.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from evals.harness import extensions
from evals.harness import metrics as metrics_mod
from evals.harness.history import load_summary, read_runs
from evals.harness.models import RUN_STATUSES, RunResult
from evals.harness.scorers import declared_metrics
from evals.harness.stats import aggregate_runs, intervals_overlap

NA = "n/a"
BASELINE_NAME = "baseline"
BEAD_DONE = "common.bead_done"
COST = "common.cost_usd"
TURNS = "common.turns"
MAX_TOOL_CALLS = 10
MAX_EXCERPT = 200


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------


def _num(x: float) -> str:
    """Counts, turns and other plain means: one decimal (``15.1``), no decimals from 1,000 up."""
    if abs(x) >= 1000:
        return f"{x:,.0f}"
    if abs(x) >= 1:
        return f"{x:.1f}".removesuffix(".0")
    return f"{x:.3g}"


def fmt_mean(metric: str | None, x: float) -> str:
    """Format a mean for ``metric``: money to cents, everything else via ``_num``."""
    if metric is not None and metrics_mod.info(metric).kind == "money":
        return _fmt_money(x)
    return _num(x)


def _fmt_agg(agg: dict[str, Any] | None, metric: str | None = None) -> str:
    if not agg or not agg.get("n"):
        return NA
    if agg.get("kind") == "bool":
        lo, hi = agg["interval"]
        return f"{agg['rate'] * 100:.1f}% [{lo * 100:.0f}–{hi * 100:.0f}] (n={agg['n']})"
    if agg.get("mean") is None:
        return NA
    return f"{fmt_mean(metric, agg['mean'])} (n={agg['n']})"


def _value(agg: dict[str, Any] | None) -> float | None:
    if not agg or not agg.get("n"):
        return None
    v = agg.get("rate") if agg.get("kind") == "bool" else agg.get("mean")
    return None if v is None else float(v)


def _fmt_delta(a: dict[str, Any] | None, b: dict[str, Any] | None) -> str:
    """Delta of ``b`` relative to ``a`` (b - a)."""
    va, vb = _value(a), _value(b)
    if va is None or vb is None:
        return NA
    if (a or {}).get("kind") == "bool" and (b or {}).get("kind") == "bool":
        return f"{(vb - va) * 100:+.1f}pp"
    return f"{vb - va:+.1f}" if abs(vb - va) >= 1 else f"{vb - va:+.3g}"


def _overlap(a: dict[str, Any] | None, b: dict[str, Any] | None) -> str:
    if not a or not b or a.get("kind") != "bool" or b.get("kind") != "bool":
        return NA
    if not a.get("n") or not b.get("n"):
        return NA
    return "yes" if intervals_overlap(tuple(a["interval"]), tuple(b["interval"])) else "no"


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    out = ["| " + " | ".join(_cell(h) for h in headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out


def _excerpt(text: Any, limit: int = MAX_EXCERPT) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


# --------------------------------------------------------------------------
# Fixture metadata
# --------------------------------------------------------------------------


def _fixture_scorers(suite: str, suites_dir: Path | None) -> dict[str, list[str]]:
    """Map fixture name -> listed scorers; empty when fixtures cannot be loaded."""
    try:
        from evals.harness.fixtures import load_suite

        return {f.name: list(f.scorers) for f in load_suite(suite, suites_dir)}
    except Exception:  # noqa: BLE001 - reports must render without fixture sources
        return {}


def _key_metrics(scorers: list[str] | None, observed: set[str]) -> list[str]:
    """Metrics for a fixture: those of its listed scorers plus common.bead_done.

    With no scorer information every observed metric is a key metric.
    """
    if scorers is None:
        return sorted(observed)
    declared = {m for s in scorers for m in declared_metrics(s)}
    keys = {m for m in observed
            if m in declared or any(m == s or m.startswith(s + "_") or m.startswith(s + ".") for s in scorers)}
    if BEAD_DONE in observed:
        keys.add(BEAD_DONE)
    return sorted(keys)


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------


def _config_order(runs: list[RunResult], info: dict[str, Any]) -> list[str]:
    seen: list[str] = []
    raw_matrix = info.get("matrix")
    matrix: dict[str, Any] = raw_matrix if isinstance(raw_matrix, dict) else {}
    declared = matrix.get("configs") or info.get("configs") or []
    for name in declared:
        if isinstance(name, str) and name not in seen:
            seen.append(name)
    for r in runs:
        if r.config_name not in seen:
            seen.append(r.config_name)
    return [n for n in seen if any(r.config_name == n for r in runs)]


def _baseline(configs: list[str]) -> str | None:
    if not configs:
        return None
    return BASELINE_NAME if BASELINE_NAME in configs else configs[0]


def build_header_data(runs: list[RunResult], info: dict[str, Any], configs: list[str]) -> dict[str, Any]:
    """Plain-data header: eval id, commits, configurations, models, runner, status counts, cost."""
    eval_id = runs[0].eval_id if runs else info.get("eval_id", "unknown")
    counts = Counter(r.status for r in runs)
    cost = 0.0
    any_cost = False
    for r in runs:
        c = r.metrics.get(COST)
        if isinstance(c, (int, float)) and not isinstance(c, bool):
            cost += float(c)
            any_cost = True
    ordered = [s for s in RUN_STATUSES] + sorted(s for s in counts if s not in RUN_STATUSES)
    return {
        "eval_id": eval_id,
        "commits": sorted({r.takt_commit for r in runs if r.takt_commit}),
        "date": info.get("started_at"),
        "configs": [
            {"name": n, "fingerprints": sorted({r.config_fingerprint for r in runs if r.config_name == n})}
            for n in configs
        ],
        "models": sorted({m for r in runs for m in r.models.values() if m}),
        "runners": sorted({r.runner for r in runs if r.runner}),
        "total_runs": len(runs),
        "status_counts": [(s, counts.get(s, 0)) for s in ordered],
        "total_cost": cost if any_cost else None,
    }


def _header(h: dict[str, Any], baseline: str | None) -> list[str]:
    lines = [f"# Eval report {h['eval_id']}", ""]
    lines.append(f"- **Eval id**: {h['eval_id']}")
    lines.append(f"- **takt commit**: {', '.join(h['commits']) or NA}")
    lines.append("- **Configurations**:")
    for c in h["configs"]:
        lines.append(f"  - {c['name']} (fingerprint {', '.join(c['fingerprints']) or NA})")
    lines.append(f"- **Models**: {', '.join(h['models']) or NA}")
    lines.append(
        f"- **Runs**: {h['total_runs']} total — " + ", ".join(f"{s}={n}" for s, n in h["status_counts"])
    )
    cost = h["total_cost"]
    lines.append(f"- **Total cost**: {'$' + format(cost, '.2f') if cost is not None else NA}")
    if baseline:
        lines.append(f"- **Baseline configuration**: {baseline}")
    return lines


def delta_tone(a: dict[str, Any] | None, b: dict[str, Any] | None, metric: str) -> str:
    """``better`` / ``worse`` / ``neutral`` for b relative to a (lower is better for metrics declared so)."""
    va, vb = _value(a), _value(b)
    if va is None or vb is None or va == vb:
        return "neutral"
    lower = metrics_mod.direction(metric) == metrics_mod.LOWER_BETTER
    is_bool = (a or {}).get("kind") == "bool" and (b or {}).get("kind") == "bool"
    if not is_bool and not lower:
        return "neutral"
    up = vb > va
    if lower:
        up = not up
    return "better" if up else "worse"


def headline_metrics(observed: set[str]) -> list[str]:
    """Key metrics in display order; bead_done first, cost and turns always last."""
    middle = sorted(observed - {BEAD_DONE, COST, TURNS})
    return [BEAD_DONE] + middle + [COST, TURNS]


def build_suite_data(suite: str, runs: list[RunResult], configs: list[str], baseline: str | None,
                     fixture_scorers: dict[str, list[str]]) -> dict[str, Any]:
    """Headline rows (configs as rows) and the per-fixture breakdown for one suite.

    ``runs`` must already exclude harness_error runs.
    """
    agg = aggregate_runs(runs)
    by_fx = aggregate_runs(runs, by_fixture=True)
    observed: dict[str, set[str]] = {}
    for r in runs:
        observed.setdefault(r.fixture, set()).update(r.metrics)
    keys: set[str] = set()
    for fixture, obs in observed.items():
        scorers = fixture_scorers.get(fixture) if fixture_scorers else None
        keys.update(_key_metrics(scorers, obs))
    metrics = headline_metrics(keys)
    suite_configs = [c for c in configs if any(r.config_name == c for r in runs)]
    rows = []
    for c in suite_configs:
        cells = {}
        for m in metrics:
            a = agg.get((suite, c), {}).get(m)
            cell: dict[str, Any] = {"agg": a, "delta": None, "tone": "neutral"}
            if baseline and c != baseline:
                base = agg.get((suite, baseline), {}).get(m)
                cell["delta"] = _fmt_delta(base, a)
                cell["tone"] = delta_tone(base, a, m)
            cells[m] = cell
        rows.append({"config": c, "is_baseline": c == baseline, "cells": cells})
    breakdown = []
    for fx in sorted({r.fixture for r in runs}):
        for m in _key_metrics(fixture_scorers.get(fx) if fixture_scorers else None, observed.get(fx, set())):
            breakdown.append({"fixture": fx, "metric": m,
                              "cells": {c: by_fx.get((suite, c, fx), {}).get(m) for c in suite_configs}})
    return {"suite": suite, "metrics": metrics, "configs": suite_configs, "rows": rows, "breakdown": breakdown}


def _headline_md(sd: dict[str, Any]) -> list[str]:
    rows = []
    for row in sd["rows"]:
        out: list[Any] = [row["config"]]
        for m in sd["metrics"]:
            cell = row["cells"][m]
            text = _fmt_agg(cell["agg"], m)
            if cell["delta"] is not None:
                text += f" (Δ {cell['delta']})"
            out.append(text)
        rows.append(out)
    return _table(["Configuration"] + sd["metrics"], rows) if rows else ["_No runs._"]


def _breakdown_md(sd: dict[str, Any]) -> list[str]:
    rows = [[b["fixture"], b["metric"]] + [_fmt_agg(b["cells"][c], b["metric"]) for c in sd["configs"]] for b in sd["breakdown"]]
    return _table(["Fixture", "Metric"] + sd["configs"], rows) if rows else ["_No runs._"]


def _run_dir(results_dir: Path, run: RunResult) -> Path | None:
    if not run.artifact_path:
        return None
    p = Path(run.artifact_path)
    if not p.is_absolute():
        p = results_dir / p
    return p


def _read_events(run_dir: Path | None) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if run_dir is None or not run_dir.is_dir():
        return events
    for root in (run_dir / "traces", run_dir / ".takt" / "traces"):
        for path in sorted(root.glob("*/*events.jsonl")) if root.is_dir() else []:
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict) and ev.get("kind") == "tool_call":
                    events.append(ev)
    return events


def _call_target(ev: dict[str, Any]) -> str:
    inp = ev.get("input")
    if isinstance(inp, dict):
        for key in ("command", "file_path", "path", "pattern", "query", "url"):
            if isinstance(inp.get(key), str):
                return inp[key]
        return json.dumps(inp, sort_keys=True)
    return str(inp or "")


def _failed_metrics(run: RunResult, keys: list[str]) -> list[str]:
    return [m for m in keys if run.metrics.get(m) is False]


def _section_text(desc: Any, detail: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """Plain-text lines of the suite's extra (scorer-contributed) sections for one run."""
    out: list[tuple[str, list[str]]] = []
    for name in (desc.panel_sections if desc is not None else ()):
        section = extensions.get_section(name)
        if section is not None and section.render_text is not None:
            out.append((section.title, section.render_text(detail)))
    return out


def build_failures(results_dir: Path, runs: list[RunResult], fixture_scorers: dict[str, list[str]],
                   fixtures: dict[str, Any] | None = None, desc: Any = None) -> list[dict[str, Any]]:
    """One plain-data entry per run with at least one failed key metric."""
    out: list[dict[str, Any]] = []
    for r in runs:
        scorers = fixture_scorers.get(r.fixture) if fixture_scorers else None
        failed = _failed_metrics(r, _key_metrics(scorers, set(r.metrics)))
        if not failed:
            continue
        run_dir = _run_dir(results_dir, r)
        events = _read_events(run_dir)
        detail = {"run": r, "fixture": (fixtures or {}).get(r.fixture), "run_dir": run_dir, "events": events,
                  "codex": r.runner == "codex", "metrics": r.metrics, "handoffs": _read_handoffs(run_dir)}
        out.append({
            "suite": r.suite, "fixture": r.fixture, "config": r.config_name, "rep": r.rep,
            "status": r.status, "failed": failed, "artifact_path": r.artifact_path, "run_dir": run_dir,
            "codex": r.runner == "codex", "has_events": bool(events),
            "tool_calls": [(str(ev.get("tool", "?")), _excerpt(_call_target(ev))) for ev in events[:MAX_TOOL_CALLS]],
            "extra": _section_text(desc, detail),
        })
    return out


def _drilldown(failures: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for f in failures:
        lines += [f"#### {f['suite']} / {f['fixture']} / {f['config']} / rep {f['rep']}", ""]
        lines.append(f"- **Status**: {f['status']}")
        lines.append(f"- **Failed metrics**: {', '.join(f['failed'])}")
        lines.append(f"- **Artifact path**: {f['artifact_path'] or NA}")
        lines += ["", f"**First {MAX_TOOL_CALLS} tool calls**", ""]
        if f["codex"] or not f["has_events"]:
            lines.append(NA if f["codex"] else "_no trace events available_")
        else:
            for i, (tool, target) in enumerate(f["tool_calls"], 1):
                lines.append(f"{i}. `{tool}` {target}")
        for title, body in f["extra"]:
            lines += ["", f"**{title}**", ""] + body
        lines.append("")
    return lines or ["_No failing runs._"]


def _read_handoffs(run_dir: Path | None) -> list[dict[str, Any]]:
    """Handoff facts of the run's beads (``<run_dir>/beads/*.json``)."""
    handoffs: list[dict[str, Any]] = []
    if run_dir is not None and (run_dir / "beads").is_dir():
        for path in sorted((run_dir / "beads").glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            hs = data.get("handoff_summary") if isinstance(data, dict) else None
            hs = hs if isinstance(hs, dict) else {}
            risks = hs.get("risks")
            handoffs.append({"bead_id": path.stem, "status": str((data or {}).get("status") or ""),
                             "completed": str(hs.get("completed") or ""),
                             "verdict": str(hs.get("verdict") or ""),
                             "block_reason": str(hs.get("block_reason") or ""),
                             "risks": "\n".join(str(x) for x in risks) if isinstance(risks, list) else str(risks or "")})
        # Out-of-scope problems the agent reported (beads/discovered/): show their titles.
        for path in sorted((run_dir / "beads" / "discovered").glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                handoffs.append({"bead_id": path.stem, "status": str(data.get("status") or ""),
                                 "completed": f"Issue reported: {data.get('title') or path.stem}",
                                 "verdict": "", "block_reason": "", "risks": str(data.get("description") or "")})
    return handoffs


# --------------------------------------------------------------------------
# Plain-language view: answer, scoreboard, fixtures x configurations matrix
# --------------------------------------------------------------------------

CONFIDENCE_CLEAR = "Clear difference"
CONFIDENCE_POSSIBLE = "Possible difference - run more repetitions to confirm"
CONFIDENCE_NONE = "No meaningful difference"
CONFIDENCE_FEW = "Too few runs to tell"
MIN_RUNS = 5  # fewer runs than this per configuration: too few to tell
POSSIBLE_GAP = 0.20  # point estimates this far apart (20 points) count as a possible difference
MAX_TOOL_CALLS_PANEL = 15
MAX_DIFF_LINES = 200


def _fmt_money(x: float) -> str:
    return f"${x:.2f}" if abs(x) >= 0.1 or x == 0 else f"${x:.3f}"


def _fmt_plain(metric: str, agg: dict[str, Any] | None) -> str:
    """Value text of an aggregate: ``5 of 8`` for booleans, money/number otherwise."""
    if not _usable_agg(agg):
        return NA
    assert agg is not None
    if agg.get("kind") == "bool":
        return f"{agg['successes']} of {agg['n']}"
    kind = metrics_mod.info(metric).kind
    return fmt_mean(metric, agg["mean"])


def _usable_agg(agg: dict[str, Any] | None) -> bool:
    return bool(agg and agg.get("n") and (agg.get("kind") == "bool" or agg.get("mean") is not None))


def _tone(metric: str, a: dict[str, Any] | None, b: dict[str, Any] | None) -> str:
    """``better`` / ``worse`` / ``neutral`` for b relative to a using the registry direction."""
    va, vb = _value(a), _value(b)
    direction = metrics_mod.direction(metric)
    if va is None or vb is None or va == vb or direction == metrics_mod.NEUTRAL:
        return "neutral"
    up = vb > va
    if direction == metrics_mod.LOWER_BETTER:
        up = not up
    return "better" if up else "worse"


def confidence_phrase(cfg_agg: dict[str, dict[str, Any]], base_agg: dict[str, dict[str, Any]],
                      metrics: list[str], n_cfg: int, n_base: int) -> str:
    """Plain confidence phrase from Wilson intervals over the boolean headline metrics."""
    if min(n_cfg, n_base) < MIN_RUNS:
        return CONFIDENCE_FEW
    possible = False
    for m in metrics:
        a, b = base_agg.get(m), cfg_agg.get(m)
        if not (_usable_agg(a) and _usable_agg(b)) or a["kind"] != "bool" or b["kind"] != "bool":  # type: ignore[index]
            continue
        assert a is not None and b is not None
        if not intervals_overlap(tuple(a["interval"]), tuple(b["interval"])):
            return CONFIDENCE_CLEAR
        if abs(a["rate"] - b["rate"]) >= POSSIBLE_GAP - 1e-9:  # epsilon: 0.6 - 0.4 < 0.20 in floats
            possible = True
    return CONFIDENCE_POSSIBLE if possible else CONFIDENCE_NONE


def _change_text(a: float | None, b: float | None) -> str:
    if not a or b is None:
        return ""
    return f" ({(b - a) / a * 100:+.0f}%)"


RATE_ARROW_MIN = 0.10  # scoreboard arrow: at least 10 percentage points for rates
REL_ARROW_MIN = 0.10  # ... or 10% relative for money and numbers
DIFFER_MIN = 1 / 3  # matrix row highlight: pass rates at least a third of runs apart
EPS = 1e-9
APPROX = "≈"


def _primary_result(headline: list[str], cfg_agg: dict[str, dict[str, Any]],
                    order: tuple[str, ...] | list[str] = ()) -> str | None:
    """The headline metric the answer leads with: the suite's primary-outcome metric, else the first yes/no one."""
    usable = [m for m in headline if _usable_agg(cfg_agg.get(m))]
    for m in (*order, BEAD_DONE):
        if m in usable:
            return m
    return next((m for m in usable if (cfg_agg[m] or {}).get("kind") == "bool"), usable[0] if usable else None)


def _vs(metric: str, a: dict[str, Any], b: dict[str, Any] | None, base_label: str = "") -> str:
    text = _fmt_plain(metric, a)
    if b is not None and _usable_agg(b):
        text += f" vs {_fmt_plain(metric, b)}{base_label}"
        if a.get("kind") != "bool":
            text += _change_text(_value(b), _value(a))
    return text


def _sentence(config: str, metrics: list[str], cfg_agg: dict[str, dict[str, Any]],
              base_agg: dict[str, dict[str, Any]] | None, noun: str = "runs",
              order: tuple[str, ...] | list[str] = (), has_control: bool = False) -> tuple[str, str]:
    """``(lead, support)`` for one variant: the primary result first, other metrics as supporting facts.

    With a control block in the suite, non-boolean metrics are marked ``(all runs)``: they cover
    control fixtures too, unlike the rates of the control's excluded metrics.
    """
    primary = _primary_result(metrics, cfg_agg, order)
    if primary is None:
        return f"{config}: no usable results.", ""
    a = cfg_agg[primary]
    b = base_agg.get(primary) if base_agg is not None else None
    have_base = b is not None and _usable_agg(b)
    if a["kind"] == "bool":
        lead = f"{config}: agents {metrics_mod.phrase(primary)} in {a['successes']} of {a['n']} {noun}"
        if have_base:
            lead += f" vs {b['successes']} of {b['n']} for baseline"  # type: ignore[index]
    else:
        lead = f"{config}: {metrics_mod.label(primary)} {_vs(primary, a, b if have_base else None)}"
    support = []
    for m in metrics:
        if m == primary or not _usable_agg(cfg_agg.get(m)):
            continue
        am = cfg_agg[m]
        lab = metrics_mod.label(m) + (" (all runs)" if has_control and am.get("kind") != "bool" else "")
        support.append(f"{lab} {_vs(m, am, base_agg.get(m) if base_agg is not None else None)}")
    return lead + ".", " · ".join(support)


def build_answer(suite: str, headline: list[str], agg: dict[tuple[str, ...], dict[str, dict[str, Any]]],
                 configs: list[str], baseline: str | None, runs_per_config: dict[str, int],
                 order: tuple[str, ...] | list[str] = (), has_control: bool = False) -> list[dict[str, str]]:
    """One ``{config, text, support, confidence}`` entry per non-baseline variant, or one per variant
    when there is only one. ``text`` is the lead sentence (primary result first)."""
    out: list[dict[str, str]] = []
    base_agg = agg.get((suite, baseline), {}) if baseline else {}
    if len(configs) <= 1:
        for c in configs:
            lead, support = _sentence(c, headline, agg.get((suite, c), {}), None, order=order, has_control=has_control)
            out.append({"config": c, "confidence": "", "text": lead, "support": support})
        return out
    for c in configs:
        if c == baseline:
            continue
        cfg_agg = agg.get((suite, c), {})
        conf = confidence_phrase(cfg_agg, base_agg, headline, runs_per_config.get(c, 0),
                                 runs_per_config.get(baseline or "", 0))
        lead, support = _sentence(c, headline, cfg_agg, base_agg, order=order, has_control=has_control)
        out.append({"config": c, "confidence": conf, "text": lead, "support": support})
    return out


def build_controls(suite_runs: list[RunResult], control_fixtures: set[str], configs: list[str],
                   control: Any = None, headline: list[str] | None = None) -> dict[str, Any] | None:
    """Control summary per variant (counts of the control's boolean headline metrics, and cost) with a
    one-sentence text; None when the suite declares no control block or has no control runs."""
    if control is None:
        return None
    rows = []
    summarised = [m for m in (headline or []) if m in control.excluded_metrics and metrics_mod.kind(m) == "bool"]
    for c in configs:
        runs = [r for r in suite_runs if r.config_name == c and r.fixture in control_fixtures]
        if runs:
            rows.append({"config": c, "runs": len(runs), "counts": {m: _bool_count(runs, m) for m in summarised},
                         "cost": _cost_mean(runs)})
    if not rows:
        return None
    parts = []
    for m in summarised:
        counts = [f"{r['counts'][m][0]} of {r['counts'][m][1]} runs for {r['config']}" for r in rows if r["counts"][m]]
        if counts:
            parts.append(f"agents {metrics_mod.phrase(m)} in " + ", ".join(counts))
    cost = [f"{_fmt_money(r['cost'])} for {r['config']}" for r in rows if r["cost"] is not None]
    if cost:
        parts.append("cost per run " + ", ".join(cost))
    desc = f" ({control.description})" if control.description and any(
        r["counts"][m] for r in rows for m in summarised) else ""
    text = f"On {control.label} tasks{desc} " + "; ".join(parts) + "." if parts else ""
    return {"rows": rows, "text": text, "label": control.label}


def _arrow(metric: str, base: dict[str, Any] | None, agg: dict[str, Any] | None) -> tuple[str, str]:
    """``(arrow, tone)``: an arrow only past 10 points (rates) or 10% relative (money, numbers), else ``≈``."""
    va, vb = _value(base), _value(agg)
    if va is None or vb is None or metrics_mod.direction(metric) == metrics_mod.NEUTRAL:
        return "", "neutral"
    diff = vb - va
    if (agg or {}).get("kind") == "bool":
        big = abs(diff) >= RATE_ARROW_MIN - EPS
    else:
        big = abs(diff) >= REL_ARROW_MIN * abs(va) - EPS if va else diff != 0
    if not big:
        return APPROX, "neutral"
    return ("▲" if diff > 0 else "▼"), _tone(metric, base, agg)


def _scoreboard(suite: str, headline: list[str], agg: dict[tuple[str, ...], dict[str, dict[str, Any]]],
                configs: list[str], baseline: str | None, runs_per_config: dict[str, int]) -> list[dict[str, Any]]:
    rows = []
    for c in configs:
        cells = {}
        for m in headline:
            a = agg.get((suite, c), {}).get(m)
            cell: dict[str, Any] = {"agg": a, "text": _fmt_plain(m, a), "pct": None, "arrow": "", "tone": "neutral"}
            if _usable_agg(a) and a is not None and a["kind"] == "bool":
                cell["pct"] = f"{a['rate'] * 100:.0f}%"
            if baseline and c != baseline:
                b = agg.get((suite, baseline), {}).get(m)
                cell["arrow"], cell["tone"] = _arrow(m, b, a)
            cells[m] = cell
        rows.append({"config": c, "is_baseline": c == baseline, "cells": cells,
                     "low_n": runs_per_config.get(c, 0) < MIN_RUNS, "runs": runs_per_config.get(c, 0)})
    return rows


def _fixture_map(suite: str, sdir: Path | None) -> dict[str, Any]:
    try:
        from evals.harness.fixtures import load_suite

        return {f.name: f for f in load_suite(suite, sdir)}
    except Exception:  # noqa: BLE001 - reports must render without fixture sources
        return {}


def _bool_count(runs: list[RunResult], metric: str) -> tuple[int, int] | None:
    vals = [r.metrics.get(metric) for r in runs if isinstance(r.metrics.get(metric), bool)]
    return (sum(1 for v in vals if v), len(vals)) if vals else None


def _cost_mean(runs: list[RunResult]) -> float | None:
    vals = [float(r.metrics[COST]) for r in runs
            if isinstance(r.metrics.get(COST), (int, float)) and not isinstance(r.metrics.get(COST), bool)]
    return sum(vals) / len(vals) if vals else None


def _primary_label(pmetric: str) -> str:
    return metrics_mod.outcome_label(pmetric)


def _square_meaning(pmetric: str, control_label: str = "") -> str:
    """What a green check means in a row, e.g. ``✓ = correct result`` or ``✓ = task completed (control)``."""
    return f"✓ = {_primary_label(pmetric).lower()}" + (f" ({control_label})" if control_label else "")


def build_matrix(suite_runs: list[RunResult], all_runs: list[RunResult], configs: list[str],
                 fixtures: dict[str, Any], desc: Any = None) -> list[dict[str, Any]]:
    """One row per fixture with one cell per configuration (one result square per repetition)."""
    from evals.harness import fixtures as fx_mod

    order = tuple(desc.primary_outcome) if desc is not None else ()
    badges = tuple(desc.badges) if desc is not None else ()
    control = desc.control if desc is not None else None
    rows = []
    for name in sorted({r.fixture for r in all_runs}):
        fx = fixtures.get(name)
        fx_runs = [r for r in all_runs if r.fixture == name]
        primary = fx.primary if fx is not None else None
        observed: set[str] = set()
        for r in fx_runs:
            observed.update(k for k, v in r.metrics.items() if isinstance(v, bool))
        pmetric = fx_mod.primary_metric(observed, primary, order)
        is_ctl = bool(control is not None and fx is not None and fx_mod.is_control(fx))
        cells: dict[str, dict[str, Any]] = {}
        rates: set[float] = set()
        for c in configs:
            cell_runs = sorted((r for r in fx_runs if r.config_name == c), key=lambda r: r.rep)
            scored = [r for r in cell_runs if r.status != "harness_error"]
            reps = []
            for r in cell_runs:
                ok = None if r.status == "harness_error" else fx_mod.primary_outcome(r.metrics, primary, order)
                reps.append({"rep": r.rep, "ok": ok, "status": r.status})
            known = [x["ok"] for x in reps if x["ok"] is not None]
            if known:
                rates.add(round(sum(1 for k in known if k) / len(known), 6))
            cells[c] = {
                "reps": reps,
                "passed": sum(1 for k in known if k), "measured": len(known),
                "badges": [{"metric": m, "label": metrics_mod.label(m), "ratio": _bool_count(scored, m)}
                           for m in badges if _bool_count(scored, m)],
                "cost": _cost_mean(scored),
            }
        rows.append({
            "name": name,
            "title": fx_mod.fixture_title(fx) if fx is not None else name,
            "description": fx.description if fx is not None else "",
            "shows": fx_mod.fixture_shows(fx) if fx is not None else None,
            "control": is_ctl,
            "control_label": control.label if is_ctl and control is not None else "",
            "primary_metric": pmetric,
            "primary_label": _primary_label(pmetric),
            "square_meaning": _square_meaning(pmetric, control.label if is_ctl and control is not None else ""),
            "cells": cells,
            "differs": len(rates) > 1 and max(rates) - min(rates) >= DIFFER_MIN - 1e-5,  # rates are rounded to 6 places
            "has_failure": any(x["ok"] is False for cell in cells.values() for x in cell["reps"]),
        })
    return rows


def _run_summary_dir(info: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = info.get("configurations")
    out: dict[str, dict[str, Any]] = {}
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            out[item["name"]] = item
    return out


def _models_text(models: Any) -> str:
    if isinstance(models, dict):
        vals = sorted({str(v) for v in models.values() if v})
        return ", ".join(vals)
    if isinstance(models, list):
        return ", ".join(str(m) for m in models)
    return str(models or "")


def _date_text(info: dict[str, Any], eval_id: str) -> str:
    started = info.get("started_at")
    if isinstance(started, str) and len(started) >= 10:
        return started[:10]
    m = re.match(r"E-(\d{4})(\d{2})(\d{2})", eval_id or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def _used_models(runs: list[RunResult], agents: set[str], declared: Any) -> str:
    """Model(s) actually used for the given agent types, from the runs (else from the recorded configuration)."""
    vals = {str(r.models[a]) for r in runs for a in (agents or r.models) if r.models.get(a)}
    if vals:
        return ", ".join(sorted(vals))
    if isinstance(declared, dict):
        declared = {a: m for a, m in declared.items() if not agents or a in agents}
    return _models_text(declared)


def scoreboard_note(headline: list[str], control: Any) -> str:
    """Footnote under the scoreboard; control wording appears only when the suite declares a control block."""
    note = "≈ = no meaningful change versus baseline (under 10 points or 10%)."
    if control is None:
        return note
    cols = [metrics_mod.label(m) for m in headline if m in control.excluded_metrics]
    if cols:
        return (f"Rates for {', '.join(cols)} leave out {control.label} tasks, which are summarised separately; "
                f"the other columns cover all runs. {note}")
    return note


def build_views(runs: list[RunResult], info: dict[str, Any], configs: list[str], baseline: str | None,
                sdir: Path | None) -> list[dict[str, Any]]:
    """Per-suite plain-language views: title, question, answer, scoreboard and matrix."""
    from evals.harness import fixtures as fx_mod
    from evals.harness.fixtures import load_suite_descriptor

    details = _run_summary_dir(info)
    eval_id = runs[0].eval_id if runs else str(info.get("eval_id", ""))
    date = _date_text(info, eval_id)
    views = []
    for suite in sorted({r.suite for r in runs}):
        desc = load_suite_descriptor(suite, sdir)
        control = desc.control
        all_runs = [r for r in runs if r.suite == suite]
        scored = [r for r in all_runs if r.status != "harness_error"]
        suite_configs = [c for c in configs if any(r.config_name == c for r in all_runs)]
        fixtures = _fixture_map(suite, sdir)
        control_fx = {n for n, f in fixtures.items() if fx_mod.is_control(f)} if control is not None else set()
        excluded = set(control.excluded_metrics) if control is not None else set()
        agg_all = aggregate_runs(scored)
        main_runs = [r for r in scored if r.fixture not in control_fx] or scored
        agg_main = aggregate_runs(main_runs)
        agg = {key: {m: (agg_main.get(key, {}).get(m, a) if m in excluded else a) for m, a in cell.items()}
               for key, cell in agg_all.items()}
        observed = {m for r in scored for m in r.metrics}
        headline = [m for m in desc.headline_metrics
                    if any(_usable_agg(agg.get((suite, c), {}).get(m)) for c in suite_configs)]
        if not headline:
            headline = [m for m in (BEAD_DONE, COST, TURNS) if m in observed]
        per_config = {c: sum(1 for r in main_runs if r.config_name == c) for c in suite_configs}
        agents = {str(b["agent"]) for f in fixtures.values() for b in f.beads if isinstance(b, dict) and b.get("agent")}
        cfg_views = []
        for c in suite_configs:
            d = details.get(c, {})
            fps = sorted({r.config_fingerprint for r in all_runs if r.config_name == c and r.config_fingerprint})
            cfg_runs = [r for r in all_runs if r.config_name == c]
            cfg_views.append({
                "name": c, "is_baseline": c == baseline,
                "description": str(d.get("description") or ""),
                "models": _used_models(cfg_runs, agents, d.get("models")),
                "guardrail_diff": str(d.get("guardrail_diff") or ""),
                "fingerprints": fps,
            })
        answer = build_answer(suite, headline, agg, suite_configs, baseline, per_config,
                              order=desc.primary_outcome, has_control=control is not None)
        views.append({
            "suite": suite, "title": desc.title, "question": desc.question, "date": date,
            "desc": desc, "headline": headline, "configs": cfg_views, "baseline": baseline,
            "badges": [{"metric": m, "label": metrics_mod.label(m)} for m in desc.badges],
            "explainer": list(desc.explainer), "control": control,
            "answer": answer,
            "scoreboard": _scoreboard(suite, headline, agg, suite_configs, baseline, per_config),
            "scoreboard_note": scoreboard_note(headline, control),
            "controls": build_controls(scored, control_fx, suite_configs, control, headline),
            "matrix": build_matrix(scored, all_runs, suite_configs, fixtures, desc),
            "fixtures": fixtures,
            "runs": all_runs,
        })
    return views


def _read_text(path: Path, limit: int | None = None) -> str | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return text if limit is None else text[:limit]


def _yes_no(v: Any) -> str:
    return NA if not isinstance(v, bool) else ("yes" if v else "no")


def _is_control_run(fixture: Any, desc: Any) -> bool:
    from evals.harness import fixtures as fx_mod

    return bool(desc is not None and desc.control is not None and fixture is not None and fx_mod.is_control(fixture))


def _run_summary(run: RunResult, fixture: Any, ok: bool | None, desc: Any) -> dict[str, Any]:
    """Facts for the one-line result summary at the top of a run's detail."""
    from evals.harness import fixtures as fx_mod

    primary = fixture.primary if fixture is not None else None
    order = desc.primary_outcome if desc is not None else ()
    pmetric = fx_mod.primary_metric({k for k, v in run.metrics.items() if isinstance(v, bool)}, primary, order)
    is_ctl = _is_control_run(fixture, desc)
    badges = []
    for m in (desc.badges if desc is not None else ()):
        if is_ctl and m in desc.control.excluded_metrics:
            text = f"{NA} ({desc.control.label})"
        else:
            text = _yes_no(run.metrics.get(m))
        badges.append((metrics_mod.label(m), text))
    cost, turns = run.metrics.get(COST), run.metrics.get(TURNS)
    return {
        "rep": run.rep, "ok": ok, "status": run.status,
        "mark": "!" if run.status == "harness_error" else "✓" if ok is True else "✗" if ok is False else "·",
        "label": "Harness error (not counted)" if run.status == "harness_error" else _primary_label(pmetric),
        "badges": badges,
        "cost": float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
        "turns": int(turns) if isinstance(turns, (int, float)) and not isinstance(turns, bool) else None,
    }


def run_summary_line(s: dict[str, Any]) -> str:
    """``Run 2: ✓ Correct result · <badge label>: yes · $0.21 · 7 turns``."""
    parts = [f"Run {s['rep']}: {s['mark']} {s['label']}"]
    if s["status"] != "harness_error":
        parts += [f"{label}: {text}" for label, text in s["badges"]]
        parts.append(_fmt_money(s["cost"]) if s["cost"] is not None else NA)
        parts.append(f"{s['turns']} turns" if s["turns"] is not None else NA)
    return " · ".join(parts)


def build_run_detail(results_dir: Path, run: RunResult, fixture: Any, desc: Any = None) -> dict[str, Any]:
    """Everything the expanded panel shows for one run.

    The mapping is also what scorer-contributed sections receive: ``run``, ``fixture``, ``metrics``,
    ``run_dir``, ``events`` (all tool-call events), ``handoffs`` and ``codex``.
    """
    from evals.harness import fixtures as fx_mod

    if desc is None:
        desc = fx_mod.load_suite_descriptor(run.suite)
    run_dir = _run_dir(results_dir, run)
    have_dir = run_dir is not None and run_dir.is_dir()
    events = _read_events(run_dir)
    handoffs = _read_handoffs(run_dir) if have_dir else []
    scorers = list(fixture.scorers) if fixture is not None else None
    is_ctl = _is_control_run(fixture, desc)
    excluded = set(desc.control.excluded_metrics) if is_ctl else set()
    checks = []
    for m in _key_metrics(scorers, set(run.metrics)):
        v = run.metrics.get(m)
        ok = None
        if isinstance(v, bool):
            ok = (not v) if metrics_mod.is_inverted(m) else v
        na = f"{NA} ({desc.control.label})" if m in excluded else ""
        checks.append({"metric": m, "label": metrics_mod.label(m), "value": v, "ok": None if na else ok, "na": na})
    diff_lines: list[str] = []
    diff_total = 0
    diff_path = None
    if have_dir and (run_dir / "final.diff").is_file():  # type: ignore[operator]
        diff_path = run_dir / "final.diff"  # type: ignore[operator]
        text = _read_text(diff_path) or ""
        all_lines = text.splitlines()
        diff_total = len(all_lines)
        diff_lines = all_lines[:MAX_DIFF_LINES]
    prompts = []
    if have_dir and (run_dir / "prompts").is_dir():  # type: ignore[operator]
        names = sorted({p.name.split(".", 1)[0] for p in (run_dir / "prompts").iterdir()})  # type: ignore[operator]
        for bead_id in names:
            prompts.append({"bead_id": bead_id,
                            "prompt": _read_text(run_dir / "prompts" / f"{bead_id}.prompt.txt"),  # type: ignore[operator]
                            "claude_md": _read_text(run_dir / "prompts" / f"{bead_id}.CLAUDE.md")})  # type: ignore[operator]
    primary = fixture.primary if fixture is not None else None
    order = desc.primary_outcome
    ok = None if run.status == "harness_error" else fx_mod.primary_outcome(run.metrics, primary, order)
    summary = _run_summary(run, fixture, ok, desc)
    return {
        "run": run, "fixture": fixture, "desc": desc, "metrics": run.metrics, "events": events,
        "sections": list(desc.panel_sections),
        "summary": summary, "summary_line": run_summary_line(summary),
        "rep": run.rep, "status": run.status, "error": run.error, "run_dir": run_dir if have_dir else None,
        "ok": ok,
        "codex": run.runner == "codex", "has_events": bool(events),
        "handoffs": handoffs,
        "tool_calls": [(str(ev.get("tool", "?")), _excerpt(_call_target(ev))) for ev in events[:MAX_TOOL_CALLS_PANEL]],
        "tool_call_total": len(events),
        "checks": checks,
        "diff_lines": diff_lines, "diff_total": diff_total, "diff_path": diff_path,
        "prompts": prompts,
    }


def _matrix_md(view: dict[str, Any]) -> list[str]:
    names = [c["name"] for c in view["configs"]]
    rows = []
    for row in view["matrix"]:
        out: list[Any] = [row["title"] + (f" ({row['control_label']})" if row["control"] else "")]
        for c in names:
            cell = row["cells"][c]
            if not cell["reps"]:
                out.append(NA)
                continue
            parts = [f"{cell['passed']}/{cell['measured']} passed" if cell["measured"] else NA]
            for b in cell["badges"]:
                parts.append(f"{b['label']} {b['ratio'][0]}/{b['ratio'][1]}")
            out.append(", ".join(parts))
        rows.append(out)
    return _table(["Task"] + names, rows) if rows else ["_No runs._"]


def _view_md(view: dict[str, Any], level: str) -> list[str]:
    from evals.harness.metrics import label

    lines = [f"{level} {view['title']}" + (f" - {view['date']}" if view["date"] else ""), "",
             f"**{view['question']}**", "", f"{level}# The answer", ""]
    for a in view["answer"]:
        lines.append(f"- {a['text']}" + (f" **{a['confidence']}.**" if a["confidence"] else ""))
        if a.get("support"):
            lines.append(f"  - {a['support']}")
    if not view["answer"]:
        lines.append("_No runs._")
    if view.get("controls") and view["controls"]["text"]:
        lines += ["", view["controls"]["text"]]
    lines += ["", f"{level}# Scoreboard", "", f"Each row is a prompt variant. {view['scoreboard_note']}", ""]
    head = ["Prompt variant"] + [label(m) for m in view["headline"]]
    rows = []
    for row in view["scoreboard"]:
        out: list[Any] = [row["config"] + (" (baseline)" if row["is_baseline"] and row["config"] != BASELINE_NAME else "")]
        for m in view["headline"]:
            cell = row["cells"][m]
            text = cell["text"] + (f" ({cell['pct']})" if cell["pct"] else "")
            out.append(text + (f" {cell['arrow']}" if cell["arrow"] else ""))
        rows.append(out)
    lines += _table(head, rows) if rows else ["_No runs._"]
    badge_text = f", then {', '.join(b['label'] for b in view['badges'])} where they apply" if view["badges"] else ""
    lines += ["", f"{level}# Results by task", "", "Rows are tasks, columns are prompt variants. "
              f"Each cell: runs that passed the row's main result{badge_text}.", ""]
    lines += _matrix_md(view)
    return lines


def build_report_data(results_dir: Path | str, suites_dir: Path | str | None = None) -> dict[str, Any]:
    """All numbers of a report as plain data; both renderers format from this."""
    from evals.harness.fixtures import load_suite_descriptor

    results_dir = Path(results_dir)
    runs, info = read_runs(results_dir)
    sdir = Path(suites_dir) if suites_dir is not None else None
    configs = _config_order(runs, info)
    baseline = _baseline(configs)
    scored = [r for r in runs if r.status != "harness_error"]
    suites = []
    failures: list[dict[str, Any]] = []
    for suite in sorted({r.suite for r in runs}):
        fs = _fixture_scorers(suite, sdir)
        suite_runs = [r for r in scored if r.suite == suite]
        suites.append(build_suite_data(suite, suite_runs, configs, baseline, fs))
        failures += build_failures(results_dir, suite_runs, fs, _fixture_map(suite, sdir),
                                   load_suite_descriptor(suite, sdir))
    return {
        "results_dir": results_dir,
        "header": build_header_data(runs, info, configs),
        "baseline": baseline,
        "suites": suites,
        "failures": failures,
        "errors": [r for r in runs if r.status == "harness_error"],
        "views": build_views(runs, info, configs, baseline, sdir),
        "info": info,
    }


def report_title(data: dict[str, Any]) -> str:
    """Page title for a multi-suite report: ``Eval report - <date>``."""
    views = data["views"]
    date = views[0]["date"] if views else ""
    return f"Eval report - {date}" if date else f"Eval report {data['header']['eval_id']}"


def view_summary(view: dict[str, Any]) -> str:
    """One-line answer of a suite (the first answer sentence)."""
    return view["answer"][0]["text"] if view["answer"] else "No runs."


def render_report(results_dir: Path | str, suites_dir: Path | str | None = None) -> str:
    """Render the Markdown report: question, answer, scoreboard, per-task matrix, technical details last."""
    data = build_report_data(results_dir, suites_dir)
    views = data["views"]
    h = data["header"]
    lines: list[str] = []
    if len(views) == 1:
        lines += _view_md(views[0], "#")
    else:
        lines += [f"# {report_title(data)}", ""]
        lines += [f"- **{v['title']}**: {v['question']} {view_summary(v)}" for v in views]
        for v in views:
            lines += [""] + _view_md(v, "##")
    lines += ["", "## Technical details", ""]
    lines += _header(h, data["baseline"])
    for sd in data["suites"]:
        suite = sd["suite"]
        lines += ["", f"### Raw metrics: {suite}", "", "Rates exclude harness_error runs.", ""]
        lines += _headline_md(sd)
        lines += ["", f"#### Per-fixture breakdown ({suite})", ""]
        lines += _breakdown_md(sd)
    lines += ["", "### Failure drill-down", ""]
    lines += _drilldown(data["failures"])
    lines += ["", "### Harness errors", ""]
    errors = data["errors"]
    if errors:
        lines += _table(
            ["Suite", "Fixture", "Config", "Rep", "Error"],
            [[r.suite, r.fixture, r.config_name, r.rep, _excerpt(r.error or NA, 300)] for r in errors],
        )
    else:
        lines.append("_None._")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# Compare
# --------------------------------------------------------------------------


def _summary(x: Path | str | dict[str, Any]) -> dict[str, Any]:
    return x if isinstance(x, dict) else load_summary(x)


NOT_RECORDED = "not recorded"


def _cfg(s: dict[str, Any]) -> dict[str, Any]:
    cfg = s.get("configuration")
    return cfg if isinstance(cfg, dict) else {}


def _short_sha(sha: Any) -> str:
    text = str(sha or "")
    return NA if text in ("", NA) else text[:7]


def _summary_date(s: dict[str, Any]) -> str:
    d = s.get("date")
    if isinstance(d, str) and len(d) >= 10:
        return d[:10]
    return _date_text({}, str(s.get("eval_id") or ""))


def compare_label(s: dict[str, Any]) -> str:
    """``<configuration> · <date> · <model(s)> · commit <short sha>``; parts a summary lacks are left out."""
    commit = _short_sha(s.get("takt_commit"))
    parts = [str(_cfg(s).get("name") or "?"), _summary_date(s), _models_text(s.get("models")),
             f"commit {commit}" if commit != NA else ""]
    return " · ".join(p for p in parts if p)


def compare_short_labels(sa: dict[str, Any], sb: dict[str, Any]) -> tuple[str, str]:
    """Short title labels: the configuration name, or ``<configuration> (<short commit>)`` when the names are equal."""
    na, nb = str(_cfg(sa).get("name") or "?"), str(_cfg(sb).get("name") or "?")
    if na != nb:
        return na, nb
    return tuple(  # type: ignore[return-value]
        f"{n} ({c})" if (c := _short_sha(x.get("takt_commit"))) != NA else n for n, x in ((na, sa), (nb, sb)))


def _what_changed(sa: dict[str, Any], sb: dict[str, Any]) -> dict[str, Any]:
    """Which of configuration, guardrails, models, runner and takt commit differ, in one plain sentence."""
    ca, cb = _cfg(sa), _cfg(sb)
    fields = [  # (key, noun when unchanged, changed text, a, b)
        ("configuration", "configuration", "Configuration changed ({a} -> {b})", ca.get("name"), cb.get("name")),
        ("guardrails", "guardrails", "Guardrails changed", ca.get("fingerprint"), cb.get("fingerprint")),
        ("models", "model", "Model changed ({a} -> {b})", _models_text(sa.get("models")) or None,
         _models_text(sb.get("models")) or None),
        ("runner", "runner", "Runner changed ({a} -> {b})", sa.get("runner"), sb.get("runner")),
        ("commit", "takt commit", "takt commit {a} -> {b}", _short_sha(sa.get("takt_commit")),
         _short_sha(sb.get("takt_commit"))),
    ]
    items: list[dict[str, Any]] = []
    for key, noun, text, a, b in fields:
        a, b = (None if v in (None, "", NA) else str(v) for v in (a, b))
        state = "unknown" if a is None or b is None else ("same" if a == b else "changed")
        items.append({"key": key, "noun": noun, "state": state, "a": a, "b": b,
                      "text": text.format(a=a, b=b) if state == "changed" else ""})
    body = [i for i in items if i["key"] != "commit"]
    commit = next(i for i in items if i["key"] == "commit")
    parts = [i["text"] for i in body if i["state"] == "changed"]
    same = [i["noun"] for i in body if i["state"] == "same"]
    if same:
        parts.append(", ".join(same) + " unchanged")
    unknown = [i["noun"] for i in items if i["state"] == "unknown"]
    if unknown:
        parts.append(", ".join(unknown) + f" {NOT_RECORDED}")
    if commit["state"] == "changed":
        parts.append(commit["text"])
    elif commit["state"] == "same":
        parts.append("takt commit unchanged")
    sentence = "; ".join(parts)
    return {"sentence": sentence[:1].upper() + sentence[1:], "items": items}


def _compare_warnings(sa: dict[str, Any], sb: dict[str, Any], changed: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if sa.get("suite") != sb.get("suite"):
        warnings.append(f"These runs are from different suites ({sa.get('suite')} and {sb.get('suite')}), "
                        "so the numbers measure different things and are not directly comparable.")
    fa, fb = set(sa.get("fixtures") or []), set(sb.get("fixtures") or [])
    if fa != fb:
        only_a, only_b = sorted(fa - fb), sorted(fb - fa)
        detail = "; ".join(x for x in (f"only in A: {', '.join(only_a)}" if only_a else "",
                                       f"only in B: {', '.join(only_b)}" if only_b else "") if x)
        warnings.append(f"The two runs used different tasks ({detail}), so overall numbers are not like for like. "
                        "Use the per-task results to compare the tasks both runs share.")
    guard = next(i for i in changed["items"] if i["key"] == "guardrails")
    if guard["state"] == "same":
        warnings.append(f"Nothing changed between these runs: both used identical guardrails ({guard['a']}). "
                        "Any difference you see is run-to-run variation.")
    reps = [r for r in (sa.get("reps"), sb.get("reps")) if isinstance(r, int) and not isinstance(r, bool)]
    if reps and min(reps) < MIN_RUNS:
        warnings.append(f"Fewer than {MIN_RUNS} runs per task (A: {sa.get('reps', NOT_RECORDED)}, "
                        f"B: {sb.get('reps', NOT_RECORDED)}), so differences may just be chance.")
    return warnings


def _compare_descriptor(suite: Any) -> Any:
    from evals.harness.fixtures import default_suite_descriptor, load_suite_descriptor

    try:
        return load_suite_descriptor(str(suite))
    except Exception:  # noqa: BLE001 - a comparison must render without suite sources
        return default_suite_descriptor(str(suite))


def _count_text(agg: dict[str, Any] | None) -> str:
    if not _usable_agg(agg) or agg is None or agg.get("kind") != "bool":
        return NA
    return f"{agg['successes']} of {agg['n']} ({agg['rate'] * 100:.0f}%)"


def _compare_cell(metric: str, agg: dict[str, Any] | None) -> str:
    if not _usable_agg(agg):
        return NA
    assert agg is not None
    return _count_text(agg) if agg.get("kind") == "bool" else _fmt_plain(metric, agg)


def _confidence(metric: str, a: dict[str, Any] | None, b: dict[str, Any] | None) -> str:
    """Lower-case confidence phrase for B versus A; empty when either side was not measured."""
    if not (_usable_agg(a) and _usable_agg(b)):
        return ""
    assert a is not None and b is not None
    if b.get("kind") == "bool":
        return confidence_phrase({metric: b}, {metric: a}, [metric], b["n"], a["n"]).lower()
    return _numeric_confidence(a, b)


def _meaningful(conf: str) -> str:
    """``""`` (not meaningful), ``"soft"`` (possible difference) or ``"clear"``; colour follows this, not the raw direction."""
    if not conf or conf in (CONFIDENCE_NONE.lower(), CONFIDENCE_FEW.lower()):
        return ""
    return "soft" if conf.startswith("possible difference") else "clear"


def _compare_row(metric: str, a: dict[str, Any] | None, b: dict[str, Any] | None) -> dict[str, Any]:
    arrow, tone = _arrow(metric, a, b)
    strength = _meaningful(_confidence(metric, a, b)) if arrow and arrow != APPROX else ""
    if arrow and arrow != APPROX and not strength and _usable_agg(a) and _usable_agg(b):
        arrow, tone = APPROX, "neutral"  # a real-looking change that is not a meaningful difference
    if not arrow:
        verdict = ""
    elif arrow == APPROX:
        verdict = "no meaningful change"
    else:
        verdict = {"better": "better", "worse": "worse"}.get(tone, "")
        if verdict and strength == "soft":
            verdict = f"possibly {verdict}"
    return {"metric": metric, "label": metrics_mod.label(metric), "explanation": metrics_mod.explanation(metric),
            "a": _compare_cell(metric, a), "b": _compare_cell(metric, b), "arrow": arrow, "tone": tone,
            "soft": strength == "soft", "verdict": verdict, "a_agg": a, "b_agg": b}


def _numeric_confidence(a: dict[str, Any], b: dict[str, Any]) -> str:
    va, vb = _value(a), _value(b)
    if min(a["n"], b["n"]) < MIN_RUNS:
        return CONFIDENCE_FEW.lower()
    assert va is not None and vb is not None
    if va == vb or (va and abs(vb - va) < REL_ARROW_MIN * abs(va) - EPS):
        return CONFIDENCE_NONE.lower()
    if not va:
        return "changed"
    return f"{abs(vb - va) / abs(va) * 100:.0f}% {'higher' if vb > va else 'lower'}"


def _compare_sentence(metric: str, a: dict[str, Any] | None, b: dict[str, Any] | None) -> dict[str, Any]:
    """``{metric, text, confidence, tone}``: one plain sentence about one headline metric, B first, A as 'was'."""
    label = metrics_mod.label(metric)
    ua, ub = _usable_agg(a), _usable_agg(b)
    ref = b if ub else a
    assert ref is not None
    is_bool = ref.get("kind") == "bool"

    def value(agg: dict[str, Any] | None, unit: str = "") -> str:
        return f"{agg['successes']} of {agg['n']}{unit}" if agg and is_bool else _fmt_plain(metric, agg)

    if is_bool:
        phrase = metrics_mod.phrase(metric)
        lead = f"{phrase[:1].upper()}{phrase[1:]} in " if ub else f"{label}: "
        text = lead + (value(b, " runs") if ub else "not measured in B")
    else:
        text = f"{label} " + (value(b) if ub else "not measured in B")
    text += f" (was {value(a)})" if ua else " (not measured in A)"
    if not (ua and ub):
        return {"metric": metric, "text": text + ".", "confidence": "", "tone": "neutral", "soft": False}
    assert a is not None and b is not None
    if is_bool:
        conf = confidence_phrase({metric: b}, {metric: a}, [metric], b["n"], a["n"]).lower()
    else:
        conf = _numeric_confidence(a, b)
    strength = _meaningful(conf)
    return {"metric": metric, "text": f"{text} \u2014 {conf}.", "confidence": conf,
            "tone": _tone(metric, a, b) if strength else "neutral", "soft": strength == "soft"}


def _compare_tasks(sa: dict[str, Any], sb: dict[str, Any], desc: Any, suite: str) -> list[dict[str, Any]]:
    """One row per fixture: its primary outcome A vs B; ``differs`` when rates are at least a third apart."""
    from evals.harness import fixtures as fx_mod

    fa, fb = sa.get("per_fixture") or {}, sb.get("per_fixture") or {}
    fixtures = _fixture_map(suite, None)
    rows = []
    for name in sorted(set(fa) | set(fb)):
        ga, gb = fa.get(name) or {}, fb.get(name) or {}
        fx = fixtures.get(name)
        observed = {m for g in (ga, gb) for m, agg in g.items() if isinstance(agg, dict) and agg.get("kind") == "bool"}
        pm = fx_mod.primary_metric(observed, fx.primary if fx is not None else None, tuple(desc.primary_outcome))

        def count(group: dict[str, Any]) -> tuple[int, int] | None:
            agg = group.get(pm)
            if not _usable_agg(agg) or agg.get("kind") != "bool":
                return None
            s_, n_ = int(agg["successes"]), int(agg["n"])
            return (n_ - s_, n_) if metrics_mod.is_inverted(pm) else (s_, n_)

        ca, cb = count(ga), count(gb)
        differs = bool(ca and cb and abs(ca[0] / ca[1] - cb[0] / cb[1]) >= DIFFER_MIN - 1e-5)
        rows.append({"name": name, "title": fx_mod.fixture_title(fx) if fx is not None else name,
                     "result": _primary_label(pm), "metric": pm,
                     "a": f"{ca[0]} of {ca[1]}" if ca else NA, "b": f"{cb[0]} of {cb[1]}" if cb else NA,
                     "differs": differs})
    return rows


def _technical_rows(ma: dict[str, Any], mb: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"metric": m, "a": _fmt_agg(ma.get(m), m), "b": _fmt_agg(mb.get(m), m), "delta": _fmt_delta(ma.get(m), mb.get(m)),
             "overlap": _overlap(ma.get(m), mb.get(m))} for m in sorted(set(ma) | set(mb))]


def build_compare_data(a: Path | str | dict[str, Any], b: Path | str | dict[str, Any]) -> dict[str, Any]:
    """Plain data for a two-summary comparison (shared by Markdown and HTML)."""
    sa, sb = _summary(a), _summary(b)
    suite = str(sb.get("suite") or sa.get("suite") or "")
    desc = _compare_descriptor(suite)
    ma, mb = sa.get("metrics") or {}, sb.get("metrics") or {}
    changed = _what_changed(sa, sb)
    headline = [m for m in desc.headline_metrics if _usable_agg(ma.get(m)) or _usable_agg(mb.get(m))]
    if not headline:
        headline = [m for m in (BEAD_DONE, COST, TURNS) if m in ma or m in mb]
    others = sorted((m for m in set(ma) | set(mb) if m not in headline), key=lambda m: (metrics_mod.label(m), m))
    title = str(sb.get("suite_title") or sa.get("suite_title") or desc.title or suite)
    label_a, label_b = compare_label(sa), compare_label(sb)
    short_a, short_b = compare_short_labels(sa, sb)
    diffs = {"a": _cfg(sa).get("guardrail_diff"), "b": _cfg(sb).get("guardrail_diff")}
    return {
        "title": f"{title}: {short_a} vs {short_b}",
        "suite": suite, "question": str(sb.get("suite_question") or sa.get("suite_question") or desc.question or ""),
        "label_a": label_a, "label_b": label_b,
        "warnings": _compare_warnings(sa, sb, changed),
        "changed": changed,
        "guardrail_diffs": {k: (v if isinstance(v, str) else None) for k, v in diffs.items()},
        "answers": [_compare_sentence(m, ma.get(m), mb.get(m)) for m in headline],
        "headline": [_compare_row(m, ma.get(m), mb.get(m)) for m in headline],
        "others": [_compare_row(m, ma.get(m), mb.get(m)) for m in others],
        "tasks": _compare_tasks(sa, sb, desc, suite),
        "technical": {
            "a": {"eval_id": sa.get("eval_id", NA), "commit": sa.get("takt_commit", NA),
                  "fingerprint": _cfg(sa).get("fingerprint") or NA, "runner": sa.get("runner") or NOT_RECORDED,
                  "models": _models_text(sa.get("models")) or NOT_RECORDED,
                  "version": sa.get("version", 1)},
            "b": {"eval_id": sb.get("eval_id", NA), "commit": sb.get("takt_commit", NA),
                  "fingerprint": _cfg(sb).get("fingerprint") or NA, "runner": sb.get("runner") or NOT_RECORDED,
                  "models": _models_text(sb.get("models")) or NOT_RECORDED,
                  "version": sb.get("version", 1)},
            "rows": _technical_rows(ma, mb),
        },
    }


def _compare_table_md(rows: list[dict[str, Any]]) -> list[str]:
    body = []
    for r in rows:
        mark = r["arrow"] + (f" {r['verdict']}" if r["verdict"] and r["arrow"] != APPROX else "")
        body.append([r["label"], r["a"], r["b"], mark or NA])
    return _table(["Measure", "A", "B", "B vs A"], body)


def _diff_md(text: str) -> list[str]:
    return ["```diff", *text.rstrip("\n").splitlines(), "```"]


def render_compare(a: Path | str | dict[str, Any], b: Path | str | dict[str, Any]) -> str:
    """Compare two history summaries in plain language: what changed, the answer, tables, then raw metrics."""
    d = build_compare_data(a, b)
    lines = [f"# {d['title']}", ""]
    if d["question"]:
        lines += [d["question"], ""]
    for w in d["warnings"]:
        lines.append(f"> **Warning**: {w}")
    if d["warnings"]:
        lines.append("")
    lines += ["## What changed", "", d["changed"]["sentence"] + ".", "", f"- **A**: {d['label_a']}",
              f"- **B**: {d['label_b']}"]
    diffs = d["guardrail_diffs"]
    if any(v is not None for v in diffs.values()):
        lines += ["", "### Guardrail changes versus the checked-in templates"]
        for side in ("a", "b"):
            text = diffs[side]
            lines += ["", f"**{side.upper()}**:" + (f" {NOT_RECORDED}" if text is None else "" if text.strip() else " no changes")]
            if text and text.strip():
                lines += _diff_md(text)
    lines += ["", "## The answer", ""]
    lines += [f"- {x['text']}" for x in d["answers"]] or ["_No headline results._"]
    lines += ["", "## Headline results", ""]
    lines += _compare_table_md(d["headline"]) if d["headline"] else ["_No headline results._"]
    explained = [f"- **{r['label']}**: {r['explanation']}" for r in d["headline"] if r["explanation"]]
    if explained:
        lines += ["", *explained]
    lines += ["", "## All metrics", ""]
    lines += _compare_table_md(d["others"]) if d["others"] else ["_No other metrics._"]
    lines += ["", "## Results by task", ""]
    if d["tasks"]:
        lines += _table(["Task", "Main result", "A", "B", "Differs"],
                        [[t["title"], t["result"], t["a"], t["b"], "yes" if t["differs"] else ""] for t in d["tasks"]])
        lines += ["", "Differs = the pass rates are at least a third of the runs apart."]
    else:
        lines.append(f"_Per-task results {NOT_RECORDED}._")
    t = d["technical"]
    lines += ["", "## Technical details", ""]
    for side in ("a", "b"):
        x = t[side]
        lines.append(f"- **{side.upper()}**: eval {x['eval_id']}, commit {x['commit']}, fingerprint {x['fingerprint']}, "
                     f"runner {x['runner']}, models {x['models']}, summary version {x['version']}")
    lines.append("")
    lines += _table(["Metric", "A", "B", "Delta (B-A)", "Intervals overlap"],
                    [[r["metric"], r["a"], r["b"], r["delta"], r["overlap"]] for r in t["rows"]])
    return "\n".join(lines) + "\n"


__all__ = ["build_compare_data", "build_report_data", "compare_label", "render_compare", "render_report",
           "report_title", "view_summary"]
