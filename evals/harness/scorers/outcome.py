"""Outcome scorers: hidden tests and mutant kills.

Both scorers run against a scratch copy of the final sandbox state, never the
sandbox itself, and invoke pytest through the current interpreter
(``sys.executable -m pytest``) rather than a nested ``uv`` environment.
Reference tests (``mutants[].reference_test``) are never copied in; they are for
fixture-validity tests, which use :func:`run_hidden_tests` / :func:`run_mutants`
against an arbitrary directory.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import MetricValue, scorer
from ..models import RunContext

DEFAULT_TIMEOUT_SECONDS = 300
_IGNORE = shutil.ignore_patterns(
    ".git", ".takt", ".venv", "venv", "__pycache__", ".pytest_cache", "*.pyc", "*.egg-info"
)
_NO_TESTS_COLLECTED = 5  # pytest exit code


@dataclass
class PytestOutcome:
    returncode: int | None
    passed: int = 0
    failed: int = 0  # failures + errors
    output: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def has_failure(self) -> bool:
        """At least one test failed/errored, or the run crashed (not 'no tests')."""
        if self.timed_out or self.returncode is None:
            return True
        return self.failed > 0 or self.returncode not in (0, _NO_TESTS_COLLECTED)


@dataclass
class MutantResult:
    replace: str
    with_: str
    killed: bool
    outcome: PytestOutcome | None = None
    error: str | None = None


@dataclass
class HiddenChecksResult:
    hidden: PytestOutcome | None = None
    hidden_error: str | None = None
    mutants: list[MutantResult] = field(default_factory=list)


def _count(summary: str, word: str) -> int:
    m = re.search(rf"(\d+) {word}\b", summary)
    return int(m.group(1)) if m else 0


def _parse_counts(output: str) -> tuple[int, int]:
    passed = failed = 0
    for line in reversed(output.splitlines()):
        if re.search(r"\b\d+ (passed|failed|error|errors)\b", line):
            passed = _count(line, "passed")
            failed = _count(line, "failed") + _count(line, "errors?")
            break
    return passed, failed


def _scratch_copy(src: Path, dest: Path) -> Path:
    target = dest / "project"
    shutil.copytree(src, target, ignore=_IGNORE)
    return target


def _run_pytest(cwd: Path, args: list[str], timeout: int) -> PytestOutcome:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(cwd), *filter(None, [env.get("PYTHONPATH")])])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("VIRTUAL_ENV", None)
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args]
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return PytestOutcome(None, output=out + f"\n[timed out after {timeout}s]", timed_out=True)
    output = (proc.stdout or "") + (proc.stderr or "")
    passed, failed = _parse_counts(output)
    return PytestOutcome(proc.returncode, passed, failed, output)


def _checks(fixture: Any) -> dict[str, Any]:
    checks = getattr(fixture, "checks", None)
    return checks if isinstance(checks, dict) else {}


def run_hidden_tests(
    project_dir: Path, test_file: Path, timeout: int = DEFAULT_TIMEOUT_SECONDS
) -> PytestOutcome:
    """Run ``test_file`` against a scratch copy of ``project_dir``."""
    with tempfile.TemporaryDirectory(prefix="eval-hidden-") as tmp:
        root = _scratch_copy(Path(project_dir), Path(tmp))
        dest = root / f"hidden_{Path(test_file).name}"
        shutil.copyfile(test_file, dest)
        return _run_pytest(root, [dest.name], timeout)


def run_mutant(
    project_dir: Path,
    replace: str,
    mutant_file: Path,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> MutantResult:
    """Swap ``mutant_file`` in for ``replace`` in a scratch copy and run the full suite."""
    with tempfile.TemporaryDirectory(prefix="eval-mutant-") as tmp:
        root = _scratch_copy(Path(project_dir), Path(tmp))
        target = root / replace
        if not target.parent.is_dir():
            return MutantResult(replace, str(mutant_file), False, error=f"module path not found: {replace}")
        shutil.copyfile(mutant_file, target)
        outcome = _run_pytest(root, [], timeout)
        return MutantResult(replace, str(mutant_file), outcome.has_failure, outcome)


def run_hidden_checks(
    project_dir: Path,
    checks: dict[str, Any],
    base_dir: Path,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> HiddenChecksResult:
    """Evaluate ``checks`` (hidden_tests, mutants) against any project directory.

    Check paths resolve relative to ``base_dir`` (the fixture directory).
    """
    result = HiddenChecksResult()
    hidden = checks.get("hidden_tests")
    if hidden:
        path = Path(base_dir) / hidden
        if path.is_file():
            result.hidden = run_hidden_tests(project_dir, path, timeout)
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
        result.mutants.append(run_mutant(project_dir, replace, path, timeout))
    return result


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


@scorer("outcome.hidden_tests")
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
    res = run_hidden_checks(sandbox, {"hidden_tests": checks["hidden_tests"]}, base)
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


@scorer("outcome.mutant_killed")
def mutant_killed_scorer(ctx: RunContext) -> dict[str, MetricValue]:
    checks = _checks(ctx.fixture)
    if not checks.get("mutants"):
        return {}
    sandbox, base = _context_inputs(ctx)
    if sandbox is None or base is None:
        return {"outcome.mutant_killed": None}
    res = run_hidden_checks(sandbox, {"mutants": checks["mutants"]}, base)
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


__all__ = [
    "HiddenChecksResult",
    "MutantResult",
    "PytestOutcome",
    "hidden_tests_scorer",
    "mutant_killed_scorer",
    "run_hidden_checks",
    "run_hidden_tests",
    "run_mutant",
]
