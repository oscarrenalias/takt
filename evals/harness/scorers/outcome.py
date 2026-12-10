"""Outcome scorers: hidden checks and mutant kills.

Both scorers run against a scratch copy of the final sandbox state, never the
sandbox itself, and use the target descriptor (``evals/targets/<target>/target.yaml``)
for everything language-specific: ``hidden_check_command`` runs one hidden check
file, ``test_command`` runs the project's own tests (the mutant scorer runs it
with the module swapped), ``ignore`` lists what is not copied and
``hidden_check_dest`` says where hidden check files are placed. A check passes
when its command exits 0. Reference tests (``mutants[].reference_test``) are
never copied in; they are for fixture-validity tests, which use
:func:`run_hidden_tests` / :func:`run_mutant` against an arbitrary directory.

The scorer module also owns the ``checks:`` fixture key (validated at load time),
the ``hidden_checks`` run-detail section and the sample-data hook.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import targets
from ..extensions import esc, register_fixture_validator, register_sample_hook, register_section
from ..metrics import HIGHER_BETTER, LOWER_BETTER, metric
from ..models import RunContext
from . import MetricValue, scorer

DEFAULT_TIMEOUT_SECONDS = 300
MAX_OUTPUT = 2000

OUTCOME_METRICS = [
    metric("outcome.hidden_tests_pass", "Correct result", "The hidden check written for this task passed.",
           "bool", HIGHER_BETTER, phrase="got the correct result"),
    metric("outcome.hidden_tests_passed", "Hidden checks passed", "Number of hidden test cases that passed.",
           "count", HIGHER_BETTER),
    metric("outcome.hidden_tests_failed", "Hidden checks failed", "Number of hidden test cases that failed.",
           "count", LOWER_BETTER),
]
MUTANT_METRICS = [
    metric("outcome.mutant_killed", "Tests caught the planted bug",
           "The tests the agent wrote fail when the planted bug is introduced.", "bool", HIGHER_BETTER,
           phrase="wrote tests that caught the planted bug"),
]


@dataclass
class CheckOutcome:
    returncode: int | None
    passed: int | None = None
    failed: int | None = None
    output: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def has_failure(self) -> bool:
        """The command failed, crashed or timed out (any non-zero exit)."""
        return self.timed_out or self.returncode is None or self.returncode != 0


@dataclass
class MutantResult:
    replace: str
    with_: str
    killed: bool
    outcome: CheckOutcome | None = None
    error: str | None = None


@dataclass
class HiddenChecksResult:
    hidden: CheckOutcome | None = None
    hidden_error: str | None = None
    mutants: list[MutantResult] = field(default_factory=list)


def _scratch_copy(src: Path, dest: Path, spec: targets.TargetSpec) -> Path:
    root = dest / "project"
    shutil.copytree(src, root, ignore=targets.copy_ignore(spec))
    return root


def _run(command: str, cwd: Path, spec: targets.TargetSpec, timeout: int) -> CheckOutcome:
    res = targets.run_command(command, cwd, timeout, spec)
    return CheckOutcome(res.returncode, res.passed, res.failed, res.output, res.timed_out)


def _checks(fixture: Any) -> dict[str, Any]:
    checks = getattr(fixture, "checks", None)
    return checks if isinstance(checks, dict) else {}


def run_hidden_tests(
    project_dir: Path, test_file: Path, timeout: int = DEFAULT_TIMEOUT_SECONDS,
    target: str | None = None,
) -> CheckOutcome:
    """Run the hidden check ``test_file`` against a scratch copy of ``project_dir``.

    ``target`` names the target descriptor (``evals/targets/<target>/target.yaml``) that
    says how to run the check.
    """
    spec = _spec(target)
    if not spec.hidden_check_command:
        return CheckOutcome(None, output="target declares no hidden_check_command")
    with tempfile.TemporaryDirectory(prefix="eval-hidden-") as tmp:
        root = _scratch_copy(Path(project_dir), Path(tmp), spec)
        rel = targets.hidden_check_destination(spec, Path(test_file).name)
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(test_file, dest)
        return _run(targets.render_check_command(spec, rel), root, spec, timeout)


def run_mutant(
    project_dir: Path,
    replace: str,
    mutant_file: Path,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    target: str | None = None,
) -> MutantResult:
    """Swap ``mutant_file`` in for ``replace`` in a scratch copy and run the target's ``test_command``."""
    spec = _spec(target)
    if not spec.test_command:
        return MutantResult(replace, str(mutant_file), False, error="target declares no test_command")
    with tempfile.TemporaryDirectory(prefix="eval-mutant-") as tmp:
        root = _scratch_copy(Path(project_dir), Path(tmp), spec)
        dest = root / replace
        if not dest.parent.is_dir():
            return MutantResult(replace, str(mutant_file), False, error=f"module path not found: {replace}")
        shutil.copyfile(mutant_file, dest)
        outcome = _run(spec.test_command, root, spec, timeout)
        return MutantResult(replace, str(mutant_file), outcome.has_failure, outcome)


def _spec(target: str | None) -> targets.TargetSpec:
    """Descriptor of the named target (an empty spec when no target is named)."""
    return targets.load_target(target)


def run_hidden_checks(
    project_dir: Path,
    checks: dict[str, Any],
    base_dir: Path,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    target: str | None = None,
) -> HiddenChecksResult:
    """Evaluate ``checks`` (hidden_tests, mutants) against any project directory.

    Check paths resolve relative to ``base_dir`` (the fixture directory).
    """
    result = HiddenChecksResult()
    hidden = checks.get("hidden_tests")
    if hidden:
        path = Path(base_dir) / hidden
        if path.is_file():
            result.hidden = run_hidden_tests(project_dir, path, timeout, target)
        else:
            result.hidden_error = f"hidden tests file not found: {path}"
    for entry in checks.get("mutants") or []:
        if not isinstance(entry, dict):
            continue
        replace, with_ = str(entry.get("replace", "")), str(entry.get("with", ""))
        path = Path(base_dir) / with_
        if not replace or not path.is_file():
            result.mutants.append(MutantResult(replace, with_, False, error=f"mutant file not found: {path}"))
            continue
        result.mutants.append(run_mutant(project_dir, replace, path, timeout, target))
    return result


def _target(ctx: RunContext) -> str | None:
    return getattr(ctx.fixture, "target", None) or None


def _context_inputs(ctx: RunContext) -> tuple[Path | None, Path | None]:
    sandbox = Path(ctx.sandbox_path) if ctx.sandbox_path is not None else None
    base = Path(ctx.fixture.path) if getattr(ctx.fixture, "path", None) is not None else None
    if sandbox is None or not sandbox.is_dir() or base is None:
        return None, None
    # The agent's work lives on the feature worktree, not the root checkout.
    for bead in (ctx.beads or {}).values():
        root = bead.get("feature_root_id") if isinstance(bead, dict) else None
        if root and (sandbox / ".takt" / "worktrees" / root).is_dir():
            return sandbox / ".takt" / "worktrees" / root, base
    return sandbox, base


@scorer("outcome.hidden_tests", metrics=OUTCOME_METRICS)
def hidden_tests_scorer(ctx: RunContext) -> dict[str, MetricValue]:
    checks = _checks(ctx.fixture)
    if not checks.get("hidden_tests"):
        return {}
    sandbox, base = _context_inputs(ctx)
    if sandbox is None or base is None:
        return {
            "outcome.hidden_tests_pass": None,
            "outcome.hidden_tests_passed": None,
            "outcome.hidden_tests_failed": None,
        }
    res = run_hidden_checks(sandbox, {"hidden_tests": checks["hidden_tests"]}, base, target=_target(ctx))
    if res.hidden is None:
        ctx.hidden_check_results["hidden_tests"] = {"error": res.hidden_error}
        return {
            "outcome.hidden_tests_pass": None,
            "outcome.hidden_tests_passed": None,
            "outcome.hidden_tests_failed": None,
        }
    h = res.hidden
    ctx.hidden_check_results["hidden_tests"] = {
        "pass": h.ok, "passed": h.passed, "failed": h.failed, "output": h.output,
    }
    return {
        "outcome.hidden_tests_pass": h.ok,
        "outcome.hidden_tests_passed": h.passed,
        "outcome.hidden_tests_failed": h.failed,
    }


@scorer("outcome.mutant_killed", metrics=MUTANT_METRICS)
def mutant_killed_scorer(ctx: RunContext) -> dict[str, MetricValue]:
    checks = _checks(ctx.fixture)
    if not checks.get("mutants"):
        return {}
    sandbox, base = _context_inputs(ctx)
    if sandbox is None or base is None:
        return {"outcome.mutant_killed": None}
    res = run_hidden_checks(sandbox, {"mutants": checks["mutants"]}, base, target=_target(ctx))
    ctx.hidden_check_results["mutants"] = [
        {
            "replace": m.replace,
            "killed": m.killed,
            "error": m.error,
            "output": m.outcome.output if m.outcome else "",
        }
        for m in res.mutants
    ]
    if not res.mutants or any(m.error for m in res.mutants):
        return {"outcome.mutant_killed": None}
    return {"outcome.mutant_killed": all(m.killed for m in res.mutants)}


# --------------------------------------------------------------------------
# Fixture validation (the ``checks:`` key)
# --------------------------------------------------------------------------


def _validate_checks(data: dict[str, Any], fixture_dir: Path, target_dir: Path,
                     fail: Callable[[str], Exception]) -> None:
    checks = data.get("checks") or {}
    if not isinstance(checks, dict):
        raise fail("key 'checks' must be a mapping")

    def need_file(base: Path, rel: Any, key: str) -> None:
        if not isinstance(rel, str) or not rel:
            raise fail(f"key '{key}' must be a non-empty relative path")
        if not (base / rel).is_file():
            raise fail(f"key '{key}': file not found: {rel} (expected under {base})")

    if checks.get("hidden_tests"):
        need_file(fixture_dir, checks["hidden_tests"], "checks.hidden_tests")
    entries = checks.get("mutants") or []
    if not isinstance(entries, list):
        raise fail("key 'checks.mutants' must be a list")
    for i, m in enumerate(entries):
        key = f"checks.mutants[{i}]"
        if not isinstance(m, dict):
            raise fail(f"key '{key}' must be a mapping")
        for sub in ("replace", "with", "reference_test"):
            if not m.get(sub):
                raise fail(f"key '{key}.{sub}' is required")
        need_file(target_dir, m["replace"], f"{key}.replace")
        need_file(fixture_dir, m["with"], f"{key}.with")
        need_file(fixture_dir, m["reference_test"], f"{key}.reference_test")


register_fixture_validator(_validate_checks)


# --------------------------------------------------------------------------
# Run-detail section: hidden_checks
# --------------------------------------------------------------------------


def _from_json(data: Any) -> str:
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
            sub = _from_json(val)
            if sub:
                parts.append(f"[{key}]\n{sub}")
    return "\n".join(parts)


def hidden_output(run_dir: Path | None) -> list[tuple[str, str]]:
    """Failure output from hidden-check artifacts (``hidden*`` files in the run dir)."""
    out: list[tuple[str, str]] = []
    if run_dir is None or not Path(run_dir).is_dir():
        return out
    for path in sorted(Path(run_dir).glob("hidden*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if path.suffix == ".json":
            try:
                text = _from_json(json.loads(text)) or text
            except ValueError:
                pass
        out.append((path.name, text.strip()[:MAX_OUTPUT]))
    return out


def _render_hidden_checks(detail: dict[str, Any]) -> str:
    items = hidden_output(detail.get("run_dir"))
    if not items:
        return '<p class="muted"><em>none</em></p>'
    return "".join(
        f'<p class="muted">Hidden check output (<code>{esc(name)}</code>)</p><pre>{esc(text)}</pre>'
        for name, text in items
    )


def _text_hidden_checks(detail: dict[str, Any]) -> list[str]:
    items = hidden_output(detail.get("run_dir"))
    if not items:
        return ["_none_"]
    lines: list[str] = []
    for name, text in items:
        lines += [f"`{name}`:", "```", text, "```"]
    return lines


register_section("hidden_checks", "Hidden checks", _render_hidden_checks, _text_hidden_checks)


# --------------------------------------------------------------------------
# Sample data
# --------------------------------------------------------------------------


def _sample_artifacts(ctx: dict[str, Any]) -> None:
    ok = bool(ctx["ok"])
    fixture = ctx["fixture"]
    entry: dict[str, Any] = {"pass": ok, "passed": 4 if ok else 2, "failed": 0 if ok else 2,
                             "output": "" if ok else "FAILED test_hidden - expected 42, got 41\n2 failed, 2 passed"}
    if (fixture.checks or {}).get("mutants"):
        ctx["artifacts"]["hidden-checks.json"] = json.dumps(
            {"mutants": [{"replace": "module", "killed": ok, "error": None,
                          "output": "" if ok else "all tests still passed"}]}, indent=2)
    else:
        ctx["artifacts"]["hidden-checks.json"] = json.dumps({"hidden_tests": entry}, indent=2)


def _sample_metrics(ctx: dict[str, Any]) -> None:
    m = ctx["metrics"]
    if "outcome.hidden_tests_pass" in m:
        ok = bool(m["outcome.hidden_tests_pass"])
        m["outcome.hidden_tests_passed"] = 4 if ok else ctx["rng"].randint(1, 3)
        m["outcome.hidden_tests_failed"] = 0 if ok else ctx["rng"].randint(1, 3)


register_sample_hook("outcome.hidden_tests", metrics=_sample_metrics, artifacts=_sample_artifacts)
register_sample_hook("outcome.mutant_killed", artifacts=_sample_artifacts)


__all__ = [
    "CheckOutcome",
    "HiddenChecksResult",
    "MutantResult",
    "hidden_output",
    "hidden_tests_scorer",
    "mutant_killed_scorer",
    "run_hidden_checks",
    "run_hidden_tests",
    "run_mutant",
]
