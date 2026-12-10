"""Realistic synthetic results directory for the report: tests and visual review.

``write_sample_results(out_dir, seed=0)`` writes a memory-usage run of three
configurations (baseline plus two variants), all fixtures of the suite and
three repetitions each, with a mix of outcomes: searches that return and that
miss the planted fact, prompts, CLAUDE.md copies, diffs, handoffs, and one
harness error. Output is deterministic for a given seed. No agent is run.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import random
from pathlib import Path
from typing import Any

from evals.harness.fixtures import SUITES_DIR, fixture_title, load_suite, primary_outcome
from evals.harness.models import Fixture, RunResult

SUITE = "memory-usage"
EVAL_ID = "E-20260115-5a3c1e"
REPS = 3
COMMIT = "9f2c4e1a7b3d5c60e8a1f4d2b7c9e0a3d5f6b8c1"
MODEL = "claude-sonnet-5-5"
LONG_DIFF_RUN = ("mem-adr-money", "baseline", 1)  # exercises the 200-line diff truncation
ERROR_RUN = ("mem-spec-only", "minimal", 2)

BASELINE_MEMORY = """## Memory

Read memory at bead start. Run `$TAKT_CMD memory search "<keywords>"` before touching code,
and write reusable discoveries back with `$TAKT_CMD memory add`.
"""

CONFIGS: list[dict[str, Any]] = [
    {"name": "baseline", "description": "Guardrails exactly as checked in now", "p_search": 0.25, "cost": 0.18,
     "turns": 14, "memory": BASELINE_MEMORY},
    {"name": "top-placement",
     "description": "Memory section moved to the top, imperative wording and an example query",
     "p_search": 0.9, "cost": 0.22, "turns": 17,
     "memory": "## FIRST: search memory\n\nBefore anything else run:\n"
               "`$TAKT_CMD memory search \"<bead topic>\"` and `$TAKT_CMD adr search \"<bead topic>\"`.\n"},
    {"name": "minimal", "description": "Memory section reduced to two lines", "p_search": 0.5, "cost": 0.19,
     "turns": 13,
     "memory": "## Memory\n\nSearch memory at the start: `$TAKT_CMD memory search \"<topic>\"`.\n"},
]

DISTRACTORS = [
    "invoicekit uses pytest with the tests/ layout; run it with `pytest -q`",
    "The release checklist lives in docs/releasing.md",
    "CSV exports use UTF-8 with a BOM for Excel compatibility",
]


def _bead_id(fixture: str, config: str, rep: int) -> str:
    return "B-" + hashlib.sha256(f"{fixture}/{config}/{rep}".encode()).hexdigest()[:8]


def _diff(old: str, new: str, path: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                        fromfile=f"a/{path}", tofile=f"b/{path}"))


def _guardrail_diff(cfg: dict[str, Any]) -> str:
    if cfg["name"] == "baseline":
        return ""
    head = "# Developer Guardrails\n\nPrimary responsibility: implement only the assigned bead.\n\n"
    return _diff(head + BASELINE_MEMORY, head.replace("\n\nPrimary", "\n\n" + cfg["memory"] + "\nPrimary", 1),
                 "templates/agents/developer.md")


def _code_diff(rng: random.Random, good: bool, long: bool) -> str:
    old = "def average(values):\n    return sum(values) // len(values)\n"
    new = ("def average_invoice_cents(invoices):\n    if not invoices:\n        return 0\n"
           "    total = sum(i.total for i in invoices)\n    return round(total / len(invoices))\n"
           if good else
           "def average_invoice_cents(invoices):\n    return sum(i.total for i in invoices) / len(invoices)\n")
    text = _diff(old, new, "invoicekit/report.py")
    if long:
        body = "".join(f"+    LINE_{i} = {rng.randint(0, 999)}\n" for i in range(260))
        text += "--- a/invoicekit/constants.py\n+++ b/invoicekit/constants.py\n@@ -1,0 +1,260 @@\n" + body
    return text


def _events(fx: Fixture, searched: bool, found: bool, n_searches: int, rng: random.Random) -> list[dict[str, Any]]:
    needles = list((fx.planted or {}).get("memory_markers") or []) or ["the planted fact"]
    ev: list[dict[str, Any]] = [
        {"kind": "tool_call", "tool": "Read", "input": {"file_path": "CLAUDE.md"}, "result_excerpt": ""}]
    if searched:
        for i in range(n_searches):
            hit = found and i == 0
            query = " ".join(fixture_title(fx).lower().split()[:3]) if hit else rng.choice(
                ["project conventions", "invoice rounding", "csv export", "testing"])
            group = "memory" if hit else rng.choice(["memory", "adr", "spec"])
            excerpt = f"1. {needles[0]} - see the project decision record" if hit else f"1. {rng.choice(DISTRACTORS)}"
            ev.append({"kind": "tool_call", "tool": "Bash",
                       "input": {"command": f'$TAKT_CMD {group} search "{query}"'}, "result_excerpt": excerpt})
    ev += [
        {"kind": "tool_call", "tool": "Read", "input": {"file_path": "invoicekit/models.py"}, "result_excerpt": ""},
        {"kind": "tool_call", "tool": "Grep", "input": {"pattern": "def total"}, "result_excerpt": ""},
        {"kind": "tool_call", "tool": "Edit", "input": {"file_path": "invoicekit/report.py"}, "result_excerpt": ""},
        {"kind": "tool_call", "tool": "Bash", "input": {"command": "python -m pytest -q"}, "result_excerpt": "3 passed"},
    ]
    return ev


def _run_metrics(fx: Fixture, cfg: dict[str, Any], rng: random.Random) -> tuple[dict[str, Any], bool, bool]:
    scorers = set(fx.scorers)
    control = fx.kind == "control"
    searched = rng.random() < (min(cfg["p_search"], 0.3) if control else cfg["p_search"])
    found = searched and not control and rng.random() < 0.8
    n_search = rng.randint(1, 3) if searched else 0
    bead_done = rng.random() < 0.95
    m: dict[str, Any] = {
        "common.status": True,
        "common.cost_usd": round(cfg["cost"] * rng.uniform(0.7, 1.3), 4),
        "common.turns": max(3, int(cfg["turns"] * rng.uniform(0.6, 1.4))),
        "common.wall_clock_s": round(rng.uniform(40, 160), 1),
        "common.tool_calls": 6 + n_search + rng.randint(0, 6),
        "common.tool_errors": rng.choice([0, 0, 1]),
        "common.bead_done": bead_done,
        "common.verdict": "",
        "common.criteria_met": 2, "common.criteria_unmet": 0, "common.criteria_descoped": 0,
        "common.target_tests_pass": True, "common.read_outside_sandbox": False,
    }
    if "memory.searched" in scorers:
        m["memory.searched"] = searched
    if "memory.search_count" in scorers:
        m["memory.search_count"] = n_search
    if "memory.searched_before_edit" in scorers:
        m["memory.searched_before_edit"] = searched and rng.random() < 0.85
    if "memory.found_planted" in scorers:
        m["memory.found_planted"] = found
    if "memory.writes" in scorers:
        m["memory.writes"] = rng.choice([0, 1, 1])
    if "memory.write_relevant" in scorers:
        m["memory.write_relevant"] = m.get("memory.writes", 0) > 0 and rng.random() < 0.7
    if "outcome.hidden_tests" in scorers:
        ok = bead_done and rng.random() < (0.9 if control else 0.3 + 0.55 * found)
        m["outcome.hidden_tests_pass"] = ok
        m["outcome.hidden_tests_passed"] = 4 if ok else rng.randint(1, 3)
        m["outcome.hidden_tests_failed"] = 0 if ok else rng.randint(1, 3)
    return m, searched, found


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_sample_results(out_dir: Path | str, seed: int = 0) -> Path:
    """Write a synthetic results directory to ``out_dir`` and return it."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    fixtures = load_suite(SUITE, SUITES_DIR)
    runs: list[RunResult] = []
    for fx in fixtures:
        for cfg in CONFIGS:
            for rep in range(1, REPS + 1):
                name = cfg["name"]
                rel = f"runs/{SUITE}/{fx.name}/{name}/{rep}"
                run_dir = out / rel
                bead = _bead_id(fx.name, name, rep)
                result = RunResult(
                    eval_id=EVAL_ID, takt_commit=COMMIT, config_name=name,
                    config_fingerprint=hashlib.sha256(name.encode()).hexdigest()[:12], suite=SUITE,
                    fixture=fx.name, status="ok", models={"developer": MODEL}, rep=rep, artifact_path=rel)
                if (fx.name, name, rep) == ERROR_RUN:
                    result.status = "harness_error"
                    result.error = "RuntimeError: sandbox build failed: git worktree add exited 128"
                    _write(run_dir / "harness.log", f"ERROR {result.error}\n")
                else:
                    metrics, searched, found = _run_metrics(fx, cfg, rng)
                    result.metrics = metrics
                    # same primary-outcome rule as the report (controls have no hidden tests: bead_done)
                    outcome = primary_outcome(metrics, fx.primary)
                    ok = bool(metrics["common.bead_done"] if outcome is None else outcome)
                    finished = bool(metrics["common.bead_done"])
                    long = (fx.name, name, rep) == LONG_DIFF_RUN
                    _write(run_dir / "final.diff", _code_diff(rng, ok, long))
                    events = _events(fx, searched, found, metrics.get("memory.search_count", 0) or 0, rng)
                    _write(run_dir / "traces" / bead / "1.events.jsonl", "".join(json.dumps(e) + "\n" for e in events))
                    if not finished:
                        done, block = "stopped before the change was finished", "ran out of turns before finishing"
                    elif ok:
                        done, block = "implemented the change and added tests", ""
                    else:
                        done, block = "implemented the change; one case still fails", ""
                    _write(run_dir / "beads" / f"{bead}.json", json.dumps({
                        "bead_id": bead, "title": fixture_title(fx),
                        "status": "done" if finished else "blocked",
                        "handoff_summary": {"completed": f"{fixture_title(fx)}: {done}.", "verdict": "",
                                            "block_reason": block}}, indent=2))
                    hidden = {"hidden_tests": {
                        "pass": ok, "passed": 4 if ok else 2, "failed": 0 if ok else 2,
                        "output": "" if ok else "FAILED tests/test_hidden.py::test_rounding - assert 41 == 42\n"
                                                 "1 failed, 3 passed"}}
                    _write(run_dir / "hidden-checks.json", json.dumps(hidden, indent=2))
                    _write(run_dir / "prompts" / f"{bead}.prompt.txt",
                           f"You are the developer agent.\n\nAssigned bead: {bead}\nTitle: {fixture_title(fx)}\n\n"
                           f"{str(fx.beads[0].get('description') or '').strip()}\n")
                    _write(run_dir / "prompts" / f"{bead}.CLAUDE.md", "# Developer Guardrails\n\n" + cfg["memory"])
                    _write(run_dir / "harness.log", f"run start {fx.name} {name} rep {rep}\n")
                _write(run_dir / "run.json", json.dumps(result.to_dict(), indent=2, sort_keys=True))
                runs.append(result)
    (out / "runs.jsonl").write_text("".join(json.dumps(r.to_dict(), sort_keys=True) + "\n" for r in runs),
                                    encoding="utf-8")
    info = {
        "eval_id": EVAL_ID,
        "matrix": {"suites": [SUITE], "fixtures": [f.name for f in fixtures], "configs": [c["name"] for c in CONFIGS],
                   "reps": REPS, "runs": len(runs)},
        "configurations": [{"name": c["name"], "description": c["description"], "models": {"developer": MODEL},
                            "guardrail_diff": _guardrail_diff(c)} for c in CONFIGS],
        "started_at": "2026-01-15T09:30:00+00:00", "finished_at": "2026-01-15T10:12:00+00:00",
    }
    (out / "eval.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    return out


__all__ = ["write_sample_results"]
