"""Markdown rendering for eval results and history comparison.

``render_report(results_dir)`` turns ``runs.jsonl`` (+ ``eval.json``) into a
report; ``render_compare(a, b)`` diffs two history summaries. ``harness_error``
runs never contribute to rates; they are listed in their own section. Metrics
with no usable values (e.g. trace metrics on codex runs) render as ``n/a``.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from evals.harness.history import load_summary, read_runs
from evals.harness.models import RUN_STATUSES, RunResult
from evals.harness.stats import aggregate_runs, intervals_overlap

NA = "n/a"
BASELINE_NAME = "baseline"
BEAD_DONE = "common.bead_done"
COST = "common.cost_usd"
TURNS = "common.turns"
LOWER_IS_BETTER = frozenset({
    COST, TURNS, "common.wall_clock_s", "common.tool_calls", "common.tool_errors",
    "common.read_outside_sandbox", "review.false_alarm",
})
MAX_TOOL_CALLS = 10
MAX_EXCERPT = 200
MAX_OUTPUT = 2000


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------


def _num(x: float) -> str:
    return f"{x:.4g}" if abs(x) < 1000 else f"{x:,.0f}"


def _fmt_agg(agg: dict[str, Any] | None) -> str:
    if not agg or not agg.get("n"):
        return NA
    if agg.get("kind") == "bool":
        lo, hi = agg["interval"]
        return f"{agg['rate'] * 100:.1f}% [{lo * 100:.0f}–{hi * 100:.0f}] (n={agg['n']})"
    if agg.get("mean") is None:
        return NA
    return f"{_num(agg['mean'])} (n={agg['n']})"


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
    return f"{vb - va:+.4g}"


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
    keys = {m for m in observed if any(m == s or m.startswith(s + "_") or m.startswith(s + ".") for s in scorers)}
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
    """``better`` / ``worse`` / ``neutral`` for b relative to a (lower is better for cost-like metrics)."""
    va, vb = _value(a), _value(b)
    if va is None or vb is None or va == vb:
        return "neutral"
    is_bool = (a or {}).get("kind") == "bool" and (b or {}).get("kind") == "bool"
    if not is_bool and metric not in LOWER_IS_BETTER:
        return "neutral"
    up = vb > va
    if metric in LOWER_IS_BETTER:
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
            text = _fmt_agg(cell["agg"])
            if cell["delta"] is not None:
                text += f" (Δ {cell['delta']})"
            out.append(text)
        rows.append(out)
    return _table(["Configuration"] + sd["metrics"], rows) if rows else ["_No runs._"]


def _breakdown_md(sd: dict[str, Any]) -> list[str]:
    rows = [[b["fixture"], b["metric"]] + [_fmt_agg(b["cells"][c]) for c in sd["configs"]] for b in sd["breakdown"]]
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


def _search_commands(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    try:
        from evals.harness.scorers.memory import is_search_command
    except Exception:  # noqa: BLE001
        return []
    out = []
    for ev in events:
        inp = ev.get("input")
        cmd = inp.get("command") if ev.get("tool") == "Bash" and isinstance(inp, dict) else None
        if isinstance(cmd, str) and is_search_command(cmd):
            out.append((cmd, ev.get("result_excerpt") or ""))
    return out


def _hidden_output(run_dir: Path | None) -> list[tuple[str, str]]:
    """Failure output from hidden-check artifacts (``hidden*`` files in the run dir)."""
    out: list[tuple[str, str]] = []
    if run_dir is None or not run_dir.is_dir():
        return out
    for path in sorted(run_dir.glob("hidden*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if path.suffix == ".json":
            try:
                text = _hidden_from_json(json.loads(text)) or text
            except ValueError:
                pass
        out.append((path.name, text.strip()))
    return out


def _hidden_from_json(data: Any) -> str:
    parts: list[str] = []
    items = data.items() if isinstance(data, dict) else enumerate(data if isinstance(data, list) else [])
    for key, val in items:
        if isinstance(val, dict):
            ok = val.get("pass", val.get("killed"))
            if ok is True:
                continue
            text = val.get("output") or val.get("error") or ""
            parts.append(f"[{key}] {text}".rstrip())
        elif isinstance(val, list):
            sub = _hidden_from_json(val)
            if sub:
                parts.append(f"[{key}]\n{sub}")
    return "\n".join(parts)


def _failed_metrics(run: RunResult, keys: list[str]) -> list[str]:
    return [m for m in keys if run.metrics.get(m) is False]


def build_failures(results_dir: Path, runs: list[RunResult],
                   fixture_scorers: dict[str, list[str]]) -> list[dict[str, Any]]:
    """One plain-data entry per run with at least one failed key metric."""
    out: list[dict[str, Any]] = []
    for r in runs:
        scorers = fixture_scorers.get(r.fixture) if fixture_scorers else None
        failed = _failed_metrics(r, _key_metrics(scorers, set(r.metrics)))
        if not failed:
            continue
        run_dir = _run_dir(results_dir, r)
        events = _read_events(run_dir)
        out.append({
            "suite": r.suite, "fixture": r.fixture, "config": r.config_name, "rep": r.rep,
            "status": r.status, "failed": failed, "artifact_path": r.artifact_path, "run_dir": run_dir,
            "codex": r.runner == "codex", "has_events": bool(events),
            "tool_calls": [(str(ev.get("tool", "?")), _excerpt(_call_target(ev))) for ev in events[:MAX_TOOL_CALLS]],
            "searches": [(_excerpt(c), _excerpt(res)) for c, res in _search_commands(events)],
            "hidden": [(n, t[:MAX_OUTPUT]) for n, t in _hidden_output(run_dir)],
        })
    return out


def _drilldown(failures: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for f in failures:
        lines += [f"### {f['suite']} / {f['fixture']} / {f['config']} / rep {f['rep']}", ""]
        lines.append(f"- **Status**: {f['status']}")
        lines.append(f"- **Failed metrics**: {', '.join(f['failed'])}")
        lines.append(f"- **Artifact path**: {f['artifact_path'] or NA}")
        lines += ["", f"**First {MAX_TOOL_CALLS} tool calls**", ""]
        if f["codex"] or not f["has_events"]:
            lines.append(NA if f["codex"] else "_no trace events available_")
        else:
            for i, (tool, target) in enumerate(f["tool_calls"], 1):
                lines.append(f"{i}. `{tool}` {target}")
        lines += ["", "**Search queries**", ""]
        if f["searches"]:
            for cmd, result in f["searches"]:
                lines.append(f"- `{cmd}` → {result or '(no result excerpt)'}")
        else:
            lines.append(NA if f["codex"] else "_none_")
        lines += ["", "**Hidden-check output**", ""]
        if f["hidden"]:
            for name, text in f["hidden"]:
                lines += [f"`{name}`:", "```", text, "```"]
        else:
            lines.append("_none_")
        lines.append("")
    return lines or ["_No failing runs._"]


def build_report_data(results_dir: Path | str, suites_dir: Path | str | None = None) -> dict[str, Any]:
    """All numbers of a report as plain data; both renderers format from this."""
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
        failures += build_failures(results_dir, suite_runs, fs)
    return {
        "results_dir": results_dir,
        "header": build_header_data(runs, info, configs),
        "baseline": baseline,
        "suites": suites,
        "failures": failures,
        "errors": [r for r in runs if r.status == "harness_error"],
    }


def render_report(results_dir: Path | str, suites_dir: Path | str | None = None) -> str:
    """Render the Markdown report for a results directory."""
    data = build_report_data(results_dir, suites_dir)
    lines = _header(data["header"], data["baseline"])
    for sd in data["suites"]:
        suite = sd["suite"]
        lines += ["", f"## Suite: {suite}", "", "Rates exclude harness_error runs.", ""]
        lines += _headline_md(sd)
        lines += ["", f"### Per-fixture breakdown ({suite})", ""]
        lines += _breakdown_md(sd)
    lines += ["", "## Failure drill-down", ""]
    lines += _drilldown(data["failures"])
    lines += ["", "## Harness errors", ""]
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


def _label(s: dict[str, Any]) -> str:
    cfg = s.get("configuration") or {}
    return f"{cfg.get('name', '?')} ({s.get('eval_id', '?')})"


def build_compare_data(a: Path | str | dict[str, Any], b: Path | str | dict[str, Any]) -> dict[str, Any]:
    """Plain data for a two-summary comparison (shared by Markdown and HTML)."""
    sa, sb = _summary(a), _summary(b)
    warnings: list[str] = []
    if sa.get("suite") != sb.get("suite"):
        warnings.append(f"summaries are for different suites: {sa.get('suite')} vs {sb.get('suite')}")
    fa, fb = set(sa.get("fixtures") or []), set(sb.get("fixtures") or [])
    if fa != fb:
        warnings.append(f"fixture sets differ (only in one summary: {', '.join(sorted(fa ^ fb))})")
    fpa = (sa.get("configuration") or {}).get("fingerprint")
    fpb = (sb.get("configuration") or {}).get("fingerprint")
    if fpa and fpa == fpb:
        warnings.append(f"configuration fingerprints are identical ({fpa}); nothing changed between A and B")
    ma, mb = sa.get("metrics") or {}, sb.get("metrics") or {}
    rows = []
    for m in sorted(set(ma) | set(mb)):
        x, y = ma.get(m), mb.get(m)
        rows.append({"metric": m, "a": x, "b": y, "delta": _fmt_delta(x, y), "tone": delta_tone(x, y, m),
                     "overlap": _overlap(x, y)})
    return {
        "label_a": _label(sa), "label_b": _label(sb), "warnings": warnings,
        "a": {"commit": sa.get("takt_commit", NA), "fingerprint": fpa or NA},
        "b": {"commit": sb.get("takt_commit", NA), "fingerprint": fpb or NA},
        "rows": rows,
    }


def render_compare(a: Path | str | dict[str, Any], b: Path | str | dict[str, Any]) -> str:
    """Compare two history summaries: per metric A, B, delta and interval overlap."""
    d = build_compare_data(a, b)
    lines = [f"# Eval comparison: {d['label_a']} vs {d['label_b']}", ""]
    for w in d["warnings"]:
        lines.append(f"> **Warning**: {w}")
    if d["warnings"]:
        lines.append("")
    lines.append(f"- **A**: {d['label_a']}, commit {d['a']['commit']}, fingerprint {d['a']['fingerprint']}")
    lines.append(f"- **B**: {d['label_b']}, commit {d['b']['commit']}, fingerprint {d['b']['fingerprint']}")
    lines.append("")
    rows = [[r["metric"], _fmt_agg(r["a"]), _fmt_agg(r["b"]), r["delta"], r["overlap"]] for r in d["rows"]]
    lines += _table(["Metric", "A", "B", "Delta (B−A)", "Intervals overlap"], rows)
    return "\n".join(lines) + "\n"


__all__ = ["build_compare_data", "build_report_data", "render_compare", "render_report"]
