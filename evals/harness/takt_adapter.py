"""Adapter between the eval harness and agent_takt internals (part 1).

This is the only harness module that imports agent_takt scheduler/storage
internals. Importing it has no side effects.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Callable

from agent_takt.cli.services import make_services
from agent_takt.models import BEAD_DONE, BEAD_READY, HandoffSummary

from evals.harness.models import Fixture

TERMINAL_STATUSES: frozenset[str] = frozenset({"done", "blocked", "handed_off"})

# Dotted attribute paths (relative to the Scheduler instance) that are wrapped.
SUPPRESSED_ATTRIBUTES: tuple[str, ...] = (
    "_executor._followups._create_followups",
    "_executor._finalizer._create_recovery_bead",
    "_executor.reevaluate_corrective_state",
    "_executor._followups._can_plan_corrective",
)


class SuppressionAttributeError(RuntimeError):
    """Raised when a scheduler attribute the harness must wrap is missing."""


def _resolve_parent(scheduler: Any, path: str) -> tuple[Any, str]:
    *parents, leaf = path.split(".")
    obj = scheduler
    walked: list[str] = []
    for name in parents:
        walked.append(name)
        if not hasattr(obj, name):
            raise SuppressionAttributeError(
                f"scheduler attribute missing: {'.'.join(walked)} (needed for {path})"
            )
        obj = getattr(obj, name)
    if not hasattr(obj, leaf):
        raise SuppressionAttributeError(f"scheduler attribute missing: {path}")
    return obj, leaf


def check_suppression_attributes(scheduler: Any) -> None:
    """Raise SuppressionAttributeError naming the first missing attribute path."""
    for path in SUPPRESSED_ATTRIBUTES:
        _resolve_parent(scheduler, path)


def suppress_followups(scheduler: Any) -> None:
    """Disable followup, recovery and corrective creation on this instance only."""
    check_suppression_attributes(scheduler)
    replacements: dict[str, Callable[..., Any]] = {
        "_executor._followups._create_followups": lambda *a, **k: [],
        "_executor._finalizer._create_recovery_bead": lambda *a, **k: None,
        "_executor.reevaluate_corrective_state": lambda *a, **k: None,
        # Gate consulted by the finalize, recovery and reevaluate corrective paths.
        "_executor._followups._can_plan_corrective": lambda *a, **k: False,
    }
    for path, fn in replacements.items():
        owner, leaf = _resolve_parent(scheduler, path)
        setattr(owner, leaf, fn)


def build_services(sandbox_root: Path, runner_backend: str, runner: Any = None):
    """Build (storage, scheduler, planner) for a sandbox.

    If ``runner`` is given (e.g. a FakeRunner) it replaces the backend runner
    on the scheduler, its executor and the planner.
    """
    storage, scheduler, planner = make_services(Path(sandbox_root), runner_backend=runner_backend)
    if runner is not None:
        scheduler.runner = runner
        scheduler._executor.runner = runner
        planner.runner = runner
    return storage, scheduler, planner


def run_until_terminal(services, bead_ids: list[str], max_cycles: int = 10, max_workers: int = 1):
    """Run scheduler cycles until all ``bead_ids`` are terminal.

    Returns ``(status, beads)`` where status is ``ok`` (all done),
    ``agent_blocked`` (all terminal, at least one not done) or ``timeout``
    (cycle cap hit first).
    """
    storage, scheduler = services[0], services[1]

    def load() -> list[Any]:
        return [storage.load_bead(b) for b in bead_ids]

    def terminal(beads: list[Any]) -> bool:
        return all(b.status in TERMINAL_STATUSES for b in beads)

    beads = load()
    cycles = 0
    while not terminal(beads):
        if cycles >= max_cycles:
            return "timeout", beads
        scheduler.run_once(max_workers=max_workers)
        cycles += 1
        beads = load()
    status = "ok" if all(b.status == "done" for b in beads) else "agent_blocked"
    return status, beads


class AdapterError(RuntimeError):
    """Raised when fixture seeding or git operations in the sandbox fail."""


def _handoff_from_fixture(raw: dict[str, Any] | None, touched: list[str], changed: list[str]) -> HandoffSummary:
    known = set(HandoffSummary.__dataclass_fields__)
    data = {k: v for k, v in (raw or {}).items() if k in known}
    if "summary" in (raw or {}) and not data.get("completed"):
        data["completed"] = str(raw["summary"])
    data.setdefault("verdict", "approved")
    data.setdefault("touched_files", list(touched))
    data.setdefault("changed_files", list(changed))
    return HandoffSummary(**data)


def create_fixture_beads(services, fixture: Fixture) -> dict[str, str]:
    """Create seed beads (status done) then run beads (status ready).

    Returns ``{alias: bead_id}``. The first bead in seed-then-run order is the
    feature root; every other bead gets ``parent_id=<root>``. Dependencies are
    translated from aliases to bead IDs.
    """
    storage = services[0]
    seed_beads = list((fixture.seed or {}).get("beads") or [])
    tree = [(b, True) for b in seed_beads] + [(b, False) for b in fixture.beads]
    ids: dict[str, str] = {}
    root_id: str | None = None
    for spec, is_seed in tree:
        alias = spec["alias"]
        deps = []
        for dep in spec.get("dependencies") or []:
            if dep not in ids:
                raise AdapterError(f"bead {alias!r}: unknown dependency alias {dep!r}")
            deps.append(ids[dep])
        touched = list(spec.get("touched_files") or [])
        changed = list(spec.get("changed_files") or [])
        bead = storage.create_bead(
            title=spec["title"],
            agent_type=spec["agent"],
            description=spec.get("description") or "",
            status=BEAD_DONE if is_seed else BEAD_READY,
            bead_type=spec.get("type") or "task",
            parent_id=root_id,
            dependencies=deps,
            acceptance_criteria=list(spec.get("criteria") or []),
            linked_docs=list(spec.get("linked_docs") or []),
            expected_files=list(spec.get("expected_files") or []),
            expected_globs=list(spec.get("expected_globs") or []),
            touched_files=touched,
            changed_files=changed,
        )
        if is_seed:
            bead.handoff_summary = _handoff_from_fixture(spec.get("handoff_summary"), touched, changed)
            storage.save_bead(bead)
        ids[alias] = bead.bead_id
        if root_id is None:
            root_id = bead.bead_id
    return ids


def apply_branch_patch(services, root_id: str, patch_path: Path) -> str | None:
    """Create the feature worktree and commit ``patch_path`` on its branch.

    Returns the commit SHA (or None if the patch changed nothing).
    """
    storage, scheduler = services[0], services[1]
    root = storage.load_bead(root_id)
    branch = root.execution_branch_name or storage.default_execution_branch_name(root_id)
    worktree = scheduler.worktrees.ensure_worktree(root_id, branch)
    proc = subprocess.run(
        ["git", "apply", "--whitespace=nowarn", str(Path(patch_path).resolve())],
        cwd=worktree, text=True, capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise AdapterError(f"branch_patch failed to apply: {proc.stderr.strip() or proc.stdout.strip()}")
    return scheduler.worktrees.commit_all(worktree, f"[eval] branch_patch for {root_id}")


def final_diff(sandbox_root: Path, base_sha: str, root_id: str) -> str:
    """``git diff <base>..feature/<root lower>`` in the sandbox."""
    branch = f"feature/{root_id.lower()}"
    exists = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=Path(sandbox_root), text=True, capture_output=True, check=False,
    )
    if exists.returncode != 0:
        return ""  # no feature branch yet (no bead started): nothing changed
    proc = subprocess.run(
        ["git", "diff", f"{base_sha}..{branch}"],
        cwd=Path(sandbox_root), text=True, capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise AdapterError(f"git diff failed: {proc.stderr.strip()}")
    return proc.stdout


def unexpected_bead_ids(services, expected_ids) -> list[str]:
    """IDs of beads in the sandbox that are neither fixture seed nor run beads."""
    expected = set(expected_ids)
    return sorted(b.bead_id for b in services[0].list_beads() if b.bead_id not in expected)


DISCOVERED_LABEL = "discovered"


def split_unexpected_beads(services, expected_ids) -> tuple[list[str], list[str]]:
    """Partition unexpected beads into ``(discovered, other)`` IDs.

    ``discovered`` beads are ``open`` and labelled ``discovered``: takt files these for
    out-of-scope problems a worker reports and never schedules them. Anything else is a leak.
    """
    expected = set(expected_ids)
    discovered: list[str] = []
    other: list[str] = []
    for b in services[0].list_beads():
        if b.bead_id in expected:
            continue
        is_discovered = str(getattr(b.status, "value", b.status)) == "open" and DISCOVERED_LABEL in (b.labels or [])
        (discovered if is_discovered else other).append(b.bead_id)
    return sorted(discovered), sorted(other)


def export_beads(services, ids) -> list[dict[str, Any]]:
    """Bead JSON dicts for artifact collection."""
    storage = services[0]
    return [storage.load_bead(i).to_dict() for i in ids]


def apply_seed_patch(root: Path, patch_path: Path) -> None:
    """Apply a unified diff to the (not yet committed) sandbox project tree."""
    proc = subprocess.run(
        ["git", "apply", "--whitespace=nowarn", str(Path(patch_path).resolve())],
        cwd=Path(root), text=True, capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise AdapterError(f"seed.patch failed to apply: {proc.stderr.strip() or proc.stdout.strip()}")


def init_sandbox_repo(root: Path, message: str = "[eval] initial sandbox state") -> str:
    """``git init`` the sandbox with a local harness identity; commit all and return the SHA."""
    root = Path(root)

    def git(*args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=False)
        if proc.returncode != 0:
            raise AdapterError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return proc.stdout

    git("init", "-q", "-b", "main")
    git("config", "user.name", "takt-eval-harness")
    git("config", "user.email", "eval-harness@localhost")
    git("config", "commit.gpgsign", "false")
    git("add", "-A")
    git("commit", "-q", "--no-verify", "-m", message)
    return git("rev-parse", "HEAD").strip()
