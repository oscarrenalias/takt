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


def _header(runs: list[RunResult], info: dict[str, Any], configs: list[str]) -> list[str]:
    eval_id = runs[0].eval_id if runs else info.get("eval_id", "unknown")
    commits = sorted({r.takt_commit for r in runs if r.takt_commit})
    counts = Counter(r.status for r in runs)
    cost = 0.0
    any_cost = False
    for r in runs:
        c = r.metrics.get("common.cost_usd")
        if isinstance(c, (int, float)) and not isinstance(c, bool):
            cost += float(c)
            any_cost = True
    models = sorted({m for r in runs for m in r.models.values() if m})
    lines = [f"# Eval report {eval_id}", ""]
    lines.append(f"- **Eval id**: {eval_id}")
    lines.append(f"- **takt commit**: {', '.join(commits) or NA}")
    lines.append("- **Configurations**:")
    for name in configs:
        fps = sorted({r.config_fingerprint for r in runs if r.config_name == name})
        lines.append(f"  - {name} (fingerprint {', '.join(fps) or NA})")
    lines.append(f"- **Models**: {', '.join(models) or NA}")
    ordered = [s for s in RUN_STATUSES] + sorted(s for s in counts if s not in RUN_STATUSES)
    lines.append(
        f"- **Runs**: {len(runs)} total — " + ", ".join(f"{s}={counts.get(s, 0)}" for s in ordered)
    )
    lines.append(f"- **Total cost**: {'$' + format(cost, '.2f') if any_cost else NA}")
    return lines


def _headline(suite: str, runs: list[RunResult], configs: list[str], baseline: str | None,
              fixture_scorers: dict[str, list[str]]) -> list[str]:
    agg = aggregate_runs(runs)  # excludes harness_error
    observed: dict[str, set[str]] = {}
    for r in runs:
        observed.setdefault(r.fixture, set()).update(r.metrics)
    metrics: set[str] = set()
    for fixture, obs in observed.items():
        scorers = fixture_scorers.get(fixture) if fixture_scorers else None
        metrics.update(_key_metrics(scorers, obs))
    suite_configs = [c for c in configs if (suite, c) in agg or any(r.config_name == c for r in runs)]
    headers = ["Metric"]
    for c in suite_configs:
        headers.append(c)
        if baseline and c != baseline:
            headers.append(f"Δ vs {baseline}")
    rows = []
    for m in sorted(metrics):
        row: list[Any] = [m]
        base_agg = agg.get((suite, baseline), {}).get(m) if baseline else None
        for c in suite_configs:
            a = agg.get((suite, c), {}).get(m)
            row.append(_fmt_agg(a))
            if baseline and c != baseline:
                row.append(_fmt_delta(base_agg, a))
        rows.append(row)
    return _table(headers, rows) if rows else ["_No metrics recorded._"]


def _breakdown(suite: str, runs: list[RunResult], configs: list[str],
               fixture_scorers: dict[str, list[str]]) -> list[str]:
    agg = aggregate_runs(runs, by_fixture=True)
    fixtures = sorted({r.fixture for r in runs})
    suite_configs = [c for c in configs if any(r.config_name == c for r in runs)]
    rows = []
    for fx in fixtures:
        observed = {m for r in runs if r.fixture == fx for m in r.metrics}
        for m in _key_metrics(fixture_scorers.get(fx) if fixture_scorers else None, observed):
            rows.append([fx, m] + [_fmt_agg(agg.get((suite, c, fx), {}).get(m)) for c in suite_configs])
    return _table(["Fixture", "Metric"] + suite_configs, rows) if rows else ["_No runs._"]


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


def _drilldown(results_dir: Path, runs: list[RunResult],
               fixture_scorers: dict[str, list[str]]) -> list[str]:
    lines: list[str] = []
    for r in runs:
        scorers = fixture_scorers.get(r.fixture) if fixture_scorers else None
        failed = _failed_metrics(r, _key_metrics(scorers, set(r.metrics)))
        if not failed:
            continue
        run_dir = _run_dir(results_dir, r)
        events = _read_events(run_dir)
        lines += [f"### {r.suite} / {r.fixture} / {r.config_name} / rep {r.rep}", ""]
        lines.append(f"- **Status**: {r.status}")
        lines.append(f"- **Failed metrics**: {', '.join(failed)}")
        lines.append(f"- **Artifact path**: {r.artifact_path or NA}")
        lines += ["", f"**First {MAX_TOOL_CALLS} tool calls**", ""]
        if r.runner == "codex" or not events:
            lines.append(NA if r.runner == "codex" else "_no trace events available_")
        else:
            for i, ev in enumerate(events[:MAX_TOOL_CALLS], 1):
                lines.append(f"{i}. `{ev.get('tool', '?')}` {_excerpt(_call_target(ev))}")
        lines += ["", "**Search queries**", ""]
        searches = _search_commands(events)
        if searches:
            for cmd, result in searches:
                lines.append(f"- `{_excerpt(cmd)}` → {_excerpt(result) or '(no result excerpt)'}")
        else:
            lines.append(NA if r.runner == "codex" else "_none_")
        lines += ["", "**Hidden-check output**", ""]
        outputs = _hidden_output(run_dir)
        if outputs:
            for name, text in outputs:
                lines += [f"`{name}`:", "```", text[:MAX_OUTPUT], "```"]
        else:
            lines.append("_none_")
        lines.append("")
    return lines or ["_No failing runs._"]


def render_report(results_dir: Path | str, suites_dir: Path | str | None = None) -> str:
    """Render the Markdown report for a results directory."""
    results_dir = Path(results_dir)
    runs, info = read_runs(results_dir)
    sdir = Path(suites_dir) if suites_dir is not None else None
    configs = _config_order(runs, info)
    baseline = _baseline(configs)
    lines = _header(runs, info, configs)
    if baseline:
        lines.append(f"- **Baseline configuration**: {baseline}")
    scored = [r for r in runs if r.status != "harness_error"]
    for suite in sorted({r.suite for r in runs}):
        suite_runs = [r for r in scored if r.suite == suite]
        fs = _fixture_scorers(suite, sdir)
        lines += ["", f"## Suite: {suite}", "", "Rates exclude harness_error runs.", ""]
        lines += _headline(suite, suite_runs, configs, baseline, fs)
        lines += ["", f"### Per-fixture breakdown ({suite})", ""]
        lines += _breakdown(suite, suite_runs, configs, fs)
    lines += ["", "## Failure drill-down", ""]
    for suite in sorted({r.suite for r in scored}):
        fs = _fixture_scorers(suite, sdir)
        lines += _drilldown(results_dir, [r for r in scored if r.suite == suite], fs)
    lines += ["", "## Harness errors", ""]
    errors = [r for r in runs if r.status == "harness_error"]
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


def render_compare(a: Path | str | dict[str, Any], b: Path | str | dict[str, Any]) -> str:
    """Compare two history summaries: per metric A, B, delta and interval overlap."""
    sa, sb = _summary(a), _summary(b)
    lines = [f"# Eval comparison: {_label(sa)} vs {_label(sb)}", ""]
    warnings: list[str] = []
    if sa.get("suite") != sb.get("suite"):
        warnings.append(f"summaries are for different suites: {sa.get('suite')} vs {sb.get('suite')}")
    fa, fb = set(sa.get("fixtures") or []), set(sb.get("fixtures") or [])
    if fa != fb:
        diff = sorted(fa ^ fb)
        warnings.append(f"fixture sets differ (only in one summary: {', '.join(diff)})")
    fpa = (sa.get("configuration") or {}).get("fingerprint")
    fpb = (sb.get("configuration") or {}).get("fingerprint")
    if fpa and fpa == fpb:
        warnings.append(f"configuration fingerprints are identical ({fpa}); nothing changed between A and B")
    for w in warnings:
        lines.append(f"> **Warning**: {w}")
    if warnings:
        lines.append("")
    lines.append(f"- **A**: {_label(sa)}, commit {sa.get('takt_commit', NA)}, fingerprint {fpa or NA}")
    lines.append(f"- **B**: {_label(sb)}, commit {sb.get('takt_commit', NA)}, fingerprint {fpb or NA}")
    lines.append("")
    ma, mb = sa.get("metrics") or {}, sb.get("metrics") or {}
    rows = []
    for m in sorted(set(ma) | set(mb)):
        x, y = ma.get(m), mb.get(m)
        rows.append([m, _fmt_agg(x), _fmt_agg(y), _fmt_delta(x, y), _overlap(x, y)])
    lines += _table(["Metric", "A", "B", "Delta (B−A)", "Intervals overlap"], rows)
    return "\n".join(lines) + "\n"


__all__ = ["render_compare", "render_report"]
