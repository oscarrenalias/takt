"""Realistic synthetic results directory for the report: tests and visual review.

``write_sample_results(out_dir, seed=0, suites=SUITES)`` writes the given suites
(default: ``smoke`` and ``memory-usage``) with three configurations (baseline
plus two variants), every fixture of each suite and three repetitions each, with
a mix of outcomes, prompts, CLAUDE.md copies, diffs, handoffs and one harness
error. Output is deterministic for a given seed. No agent is run.

The generator knows no suite: it builds each fixture's metrics from the metrics
its scorers declare (kind and direction), the suite's ``primary_outcome`` and
the fixture's ``kind``. Per-suite flavour (search queries, hidden-check output,
review verdicts) comes from the sample hooks scorer modules register with
``evals.harness.extensions.register_sample_hook``. No agent is run.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import random
from pathlib import Path
from typing import Any, Iterable

from evals.harness import extensions
from evals.harness import metrics as metrics_mod
from evals.harness.fixtures import (
    SUITES_DIR,
    fixture_title,
    is_control,
    load_suite,
    load_suite_descriptor,
    primary_outcome,
)
from evals.harness.models import Fixture, RunResult
from evals.harness.scorers import declared_metrics

SUITES: tuple[str, ...] = ("smoke", "memory-usage")
EVAL_ID = "E-20260115-5a3c1e"
REPS = 3
COMMIT = "9f2c4e1a7b3d5c60e8a1f4d2b7c9e0a3d5f6b8c1"
MODEL = "claude-sonnet-5-5"
LONG_DIFF_RUN = ("mem-adr-money", "baseline", 1)  # exercises the 200-line diff truncation
ERROR_RUN = ("mem-spec-only", "minimal", 2)
GOOD_MARKER = "if not items"  # present in the diff of every run whose primary outcome passed

BASELINE_TEXT = """## Working agreement

Read the bead description first and keep the change small.
"""

CONFIGS: list[dict[str, Any]] = [
    {"name": "baseline", "description": "Guardrails exactly as checked in now", "strength": 0.35, "cost": 0.18,
     "turns": 14, "text": BASELINE_TEXT},
    {"name": "top-placement",
     "description": "Key instructions moved to the top, imperative wording and an example command",
     "strength": 0.9, "cost": 0.22, "turns": 17,
     "text": "## FIRST: read the bead\n\nBefore anything else restate the acceptance criteria and list the files you will touch.\n"},
    {"name": "minimal", "description": "Guardrail section reduced to two lines", "strength": 0.6, "cost": 0.19,
     "turns": 13, "text": "## Working agreement\n\nKeep the change small.\n"},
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
    return _diff(head + BASELINE_TEXT, head.replace("\n\nPrimary", "\n\n" + cfg["text"] + "\nPrimary", 1),
                 "templates/agents/developer.md")


def _first_file(fx: Fixture) -> str:
    for bead in fx.beads:
        files = bead.get("expected_files") if isinstance(bead, dict) else None
        if files:
            return str(files[0])
    return "src/module.txt"


def _code_diff(rng: random.Random, path: str, good: bool, long: bool) -> str:
    old = "def handle(items):\n    return process(items)\n"
    new = ("def handle(items):\n    if not items:\n        return []\n    return process(items)\n"
           if good else "def handle(items):\n    return process(items[1:])\n")
    text = _diff(old, new, path)
    if long:
        body = "".join(f"+    LINE_{i} = {rng.randint(0, 999)}\n" for i in range(260))
        text += "--- a/constants.txt\n+++ b/constants.txt\n@@ -1,0 +1,260 @@\n" + body
    return text


def _declared(fx: Fixture) -> list[str]:
    names: list[str] = []
    for scorer in ("common", *fx.scorers):
        for m in declared_metrics(scorer):
            if m not in names:
                names.append(m)
    return names


def _run_metrics(fx: Fixture, desc: Any, cfg: dict[str, Any], rng: random.Random,
                 control: bool) -> tuple[dict[str, Any], bool]:
    """Metrics for one run from the declared metrics of the fixture's scorers; returns (metrics, bead_done)."""
    bead_done = rng.random() < 0.95
    primary_like = set(desc.primary_outcome) | ({fx.primary} if fx.primary else set())
    strength = cfg["strength"]
    m: dict[str, Any] = {}
    for name in _declared(fx):
        info = metrics_mod.info(name)
        if name == "common.bead_done":
            m[name] = bead_done
        elif name == "common.status":
            m[name] = True
        elif name == "common.cost_usd":
            m[name] = round(cfg["cost"] * rng.uniform(0.7, 1.3), 4)
        elif name == "common.turns":
            m[name] = max(3, int(cfg["turns"] * rng.uniform(0.6, 1.4)))
        elif name == "common.wall_clock_s":
            m[name] = round(rng.uniform(40, 160), 1)
        elif name == "common.tool_calls":
            m[name] = 6 + rng.randint(0, 9)
        elif name == "common.tool_errors":
            m[name] = rng.choice([0, 0, 1])
        elif name == "common.verdict":
            m[name] = ""
        elif name == "common.criteria_met":
            m[name] = 2
        elif name in ("common.criteria_unmet", "common.criteria_descoped", "common.unexpected_beads", "common.discovered_issues"):
            m[name] = 0
        elif name == "common.target_tests_pass":
            m[name] = True
        elif name == "common.read_outside_sandbox":
            m[name] = False
        elif info.kind == "bool":
            if name in primary_like:
                good = bead_done and rng.random() < (0.9 if control else 0.3 + 0.55 * strength)
                m[name] = (not good) if info.inverted else good
            else:
                p = strength if info.direction != metrics_mod.LOWER_BETTER else 0.5 * (1 - strength)
                m[name] = rng.random() < p
        elif info.kind == "money":
            m[name] = round(cfg["cost"] * rng.uniform(0.7, 1.3), 4)
        elif info.kind == "count":
            m[name] = rng.randint(0, 3)
        else:
            m[name] = round(rng.uniform(1, 20), 1)
    return m, bead_done


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _agent_types(fx: Fixture) -> list[str]:
    return sorted({str(b["agent"]) for b in fx.beads if isinstance(b, dict) and b.get("agent")})


def write_sample_results(out_dir: Path | str, seed: int = 0, suites: Iterable[str] = SUITES) -> Path:
    """Write a synthetic results directory for ``suites`` to ``out_dir`` and return it."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    suite_names = list(suites)
    runs: list[RunResult] = []
    all_fixtures: list[Fixture] = []
    for suite in suite_names:
        desc = load_suite_descriptor(suite, SUITES_DIR)
        fixtures = load_suite(suite, SUITES_DIR)
        all_fixtures += fixtures
        for fx in fixtures:
            control = is_control(fx) and desc.control is not None
            for cfg in CONFIGS:
                for rep in range(1, REPS + 1):
                    name = cfg["name"]
                    rel = f"runs/{suite}/{fx.name}/{name}/{rep}"
                    run_dir = out / rel
                    bead = _bead_id(fx.name, name, rep)
                    result = RunResult(
                        eval_id=EVAL_ID, takt_commit=COMMIT, config_name=name,
                        config_fingerprint=hashlib.sha256(name.encode()).hexdigest()[:12], suite=suite,
                        fixture=fx.name, status="ok", models={a: MODEL for a in _agent_types(fx)}, rep=rep,
                        artifact_path=rel)
                    if (fx.name, name, rep) == ERROR_RUN:
                        result.status = "harness_error"
                        result.error = "RuntimeError: sandbox build failed: git worktree add exited 128"
                        _write(run_dir / "harness.log", f"ERROR {result.error}\n")
                    else:
                        _write_run(run_dir, result, fx, desc, cfg, rng, control, bead)
                    _write(run_dir / "run.json", json.dumps(result.to_dict(), indent=2, sort_keys=True))
                    runs.append(result)
    (out / "runs.jsonl").write_text("".join(json.dumps(r.to_dict(), sort_keys=True) + "\n" for r in runs),
                                    encoding="utf-8")
    info = {
        "eval_id": EVAL_ID,
        "matrix": {"suites": suite_names, "fixtures": [f.name for f in all_fixtures],
                   "configs": [c["name"] for c in CONFIGS], "reps": REPS, "runs": len(runs)},
        "configurations": [{"name": c["name"], "description": c["description"], "models": {"developer": MODEL},
                            "guardrail_diff": _guardrail_diff(c)} for c in CONFIGS],
        "started_at": "2026-01-15T09:30:00+00:00", "finished_at": "2026-01-15T10:12:00+00:00",
    }
    (out / "eval.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    return out


def _write_run(run_dir: Path, result: RunResult, fx: Fixture, desc: Any, cfg: dict[str, Any],
               rng: random.Random, control: bool, bead: str) -> None:
    name, rep = cfg["name"], result.rep
    metrics, bead_done = _run_metrics(fx, desc, cfg, rng, control)
    ctx: dict[str, Any] = {
        "fixture": fx, "config": cfg, "rng": rng, "metrics": metrics, "strength": cfg["strength"],
        "control": control, "title": fixture_title(fx), "events": [], "artifacts": {}, "handoff": {},
    }
    hooks = extensions.sample_hooks(fx.scorers)
    for hook in hooks:
        if hook.metrics is not None:
            hook.metrics(ctx)
    result.metrics = metrics
    outcome = primary_outcome(metrics, fx.primary, desc.primary_outcome)
    ok = bool(bead_done if outcome is None else outcome)
    ctx["ok"] = ok
    path = _first_file(fx)
    ctx["events"] = [
        {"kind": "tool_call", "tool": "Read", "input": {"file_path": "CLAUDE.md"}, "result_excerpt": ""},
        {"kind": "tool_call", "tool": "Read", "input": {"file_path": path}, "result_excerpt": ""},
        {"kind": "tool_call", "tool": "Grep", "input": {"pattern": "def handle"}, "result_excerpt": ""},
        {"kind": "tool_call", "tool": "Edit", "input": {"file_path": path}, "result_excerpt": ""},
        {"kind": "tool_call", "tool": "Bash", "input": {"command": "run the project tests"},
         "result_excerpt": "3 passed"},
    ]
    long = (fx.name, name, rep) == LONG_DIFF_RUN
    _write(run_dir / "final.diff", _code_diff(rng, path, ok, long))
    if not bead_done:
        done, block = "stopped before the change was finished", "ran out of turns before finishing"
    elif ok:
        done, block = "implemented the change and added tests", ""
    else:
        done, block = "implemented the change; one case still fails", ""
    ctx["handoff"] = {"completed": f"{ctx['title']}: {done}.", "verdict": "", "block_reason": block, "risks": ""}
    for hook in hooks:
        if hook.artifacts is not None:
            hook.artifacts(ctx)
    _write(run_dir / "traces" / bead / "1.events.jsonl", "".join(json.dumps(e) + "\n" for e in ctx["events"]))
    _write(run_dir / "beads" / f"{bead}.json", json.dumps({
        "bead_id": bead, "title": ctx["title"], "status": "done" if bead_done else "blocked",
        "handoff_summary": ctx["handoff"]}, indent=2))
    for rel, text in ctx["artifacts"].items():
        _write(run_dir / rel, text)
    _write(run_dir / "prompts" / f"{bead}.prompt.txt",
           f"You are the developer agent.\n\nAssigned bead: {bead}\nTitle: {ctx['title']}\n\n"
           f"{str(fx.beads[0].get('description') or '').strip()}\n")
    _write(run_dir / "prompts" / f"{bead}.CLAUDE.md", "# Developer Guardrails\n\n" + cfg["text"])
    _write(run_dir / "harness.log", f"run start {fx.name} {name} rep {rep}\n")


__all__ = ["CONFIGS", "GOOD_MARKER", "REPS", "SUITES", "write_sample_results"]
