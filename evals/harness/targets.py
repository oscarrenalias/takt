"""Target descriptors: ``evals/targets/<target>/target.yaml``.

A target is the small project an agent works on. Its descriptor tells the
harness how to build, test and check it, so nothing in the harness assumes a
language or a test runner:

* ``language``, ``test_command`` (run in the target root; pass = exit code 0),
  ``build_check_command``.
* ``hidden_check_command``: template for running one hidden check file, with a
  ``{file}`` placeholder (path relative to the scratch copy); pass = exit code 0.
* ``result_counts``: optional ``{passed: <regex>, failed: <regex>}``; the first
  capture group of each regex is summed over the output. Counts are ``None``
  when no regex is declared or none matches.
* ``ignore``: glob patterns excluded when the target is copied and from
  ``final.diff``.
* ``hidden_check_dest``: directory inside the scratch copy for hidden check
  files (default ``tests/``).

Pure helpers; importing this module has no side effects.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

EVALS_DIR = Path(__file__).resolve().parent.parent
TARGETS_DIR = EVALS_DIR / "targets"
TARGET_FILE = "target.yaml"
DEFAULT_HIDDEN_CHECK_DEST = "tests/"
DEFAULT_TIMEOUT_SECONDS = 600
# Always excluded from copies and diffs, whatever the descriptor says.
ALWAYS_IGNORED: tuple[str, ...] = (".git", ".takt")


@dataclass(frozen=True)
class TargetSpec:
    name: str
    language: str = ""
    test_command: str = ""
    build_check_command: str = ""
    hidden_check_command: str = ""
    result_counts: dict[str, str] = field(default_factory=dict)
    ignore: tuple[str, ...] = ()
    hidden_check_dest: str = DEFAULT_HIDDEN_CHECK_DEST
    declared: bool = False  # a target.yaml exists


@dataclass
class CommandOutcome:
    returncode: int | None
    output: str = ""
    passed: int | None = None
    failed: int | None = None
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def _str_list(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    return tuple(str(v) for v in value if isinstance(v, str) and v.strip()) if isinstance(value, list) else ()


def load_target(target: str | None, targets_dir: Path | None = None) -> TargetSpec:
    """Parse ``<targets>/<target>/target.yaml``; a missing or unreadable file yields an empty spec."""
    name = target or ""
    if not name:
        return TargetSpec(name="")
    path = (Path(targets_dir) if targets_dir is not None else TARGETS_DIR) / name / TARGET_FILE
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return TargetSpec(name=name)
    if not isinstance(data, dict):
        return TargetSpec(name=name)

    def text(key: str) -> str:
        v = data.get(key)
        return v.strip() if isinstance(v, str) else ""

    counts = data.get("result_counts")
    counts = {k: v for k, v in counts.items() if k in ("passed", "failed") and isinstance(v, str) and v} \
        if isinstance(counts, dict) else {}
    dest = text("hidden_check_dest") or DEFAULT_HIDDEN_CHECK_DEST
    return TargetSpec(
        name=name, language=text("language"), test_command=text("test_command"),
        build_check_command=text("build_check_command"), hidden_check_command=text("hidden_check_command"),
        result_counts=counts, ignore=_str_list(data.get("ignore")), hidden_check_dest=dest, declared=True,
    )


def ignore_patterns(spec: TargetSpec, extra: tuple[str, ...] = ()) -> tuple[str, ...]:
    return (*ALWAYS_IGNORED, *spec.ignore, *extra)


def copy_ignore(spec: TargetSpec, extra: tuple[str, ...] = ()) -> Any:
    """A ``shutil.copytree`` ignore callable for the target's patterns."""
    return shutil.ignore_patterns(*ignore_patterns(spec, extra))


def is_ignored(path: str, spec: TargetSpec) -> bool:
    """True when any component of the relative ``path`` matches one of the target's ignore patterns."""
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    patterns = ignore_patterns(spec)
    return any(fnmatch.fnmatch(part, pat) for part in parts for pat in patterns)


def hidden_check_destination(spec: TargetSpec, filename: str, prefix: str = "hidden_") -> str:
    """Relative destination of a hidden check file inside the scratch copy."""
    base = spec.hidden_check_dest.strip().strip("/")
    name = f"{prefix}{filename}"
    return f"{base}/{name}" if base else name


def render_check_command(spec: TargetSpec, rel_file: str) -> str:
    """The hidden-check command for ``rel_file`` (shell-quoted into ``{file}``)."""
    return spec.hidden_check_command.replace("{file}", shlex.quote(rel_file))


def parse_counts(spec: TargetSpec, output: str) -> tuple[int | None, int | None]:
    """``(passed, failed)`` extracted with the target's ``result_counts`` regexes, else ``None``."""
    def total(key: str) -> int | None:
        pattern = spec.result_counts.get(key)
        if not pattern:
            return None
        try:
            found = re.findall(pattern, output)
        except re.error:
            return None
        nums = [int(f if isinstance(f, str) else f[0]) for f in found if (f if isinstance(f, str) else f[0])]
        return sum(nums) if nums else None

    return total("passed"), total("failed")


def run_command(command: str, cwd: Path, timeout: int = DEFAULT_TIMEOUT_SECONDS,
                spec: TargetSpec | None = None, env: dict[str, str] | None = None) -> CommandOutcome:
    """Run a shell ``command`` in ``cwd``; pass = exit code 0. Never raises on timeout."""
    try:
        proc = subprocess.run(command, shell=True, cwd=cwd, env=env, capture_output=True, text=True,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return CommandOutcome(None, out + f"\n[timed out after {timeout}s]", timed_out=True)
    output = (proc.stdout or "") + (proc.stderr or "")
    passed, failed = parse_counts(spec, output) if spec is not None else (None, None)
    return CommandOutcome(proc.returncode, output, passed, failed)


__all__ = [
    "ALWAYS_IGNORED", "CommandOutcome", "TargetSpec", "TARGETS_DIR", "copy_ignore", "hidden_check_destination",
    "ignore_patterns", "is_ignored", "load_target", "parse_counts", "render_check_command", "run_command",
]
