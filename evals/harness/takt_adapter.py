"""Adapter between the eval harness and agent_takt internals (part 1).

This is the only harness module that imports agent_takt scheduler/storage
internals. Importing it has no side effects.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from agent_takt.cli.services import make_services

TERMINAL_STATUSES: frozenset[str] = frozenset({"done", "blocked", "handed_off"})

# Dotted attribute paths (relative to the Scheduler instance) that are wrapped.
SUPPRESSED_ATTRIBUTES: tuple[str, ...] = (
    "_executor._followups._create_followups",
    "_executor._finalizer._create_recovery_bead",
    "_executor.reevaluate_corrective_state",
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
