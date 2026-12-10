"""Scorer registry and shared helpers for the eval harness.

A scorer is a callable ``(RunContext) -> dict[str, bool | int | float | None]``
registered with ``@scorer("name")``. Metric names are expected to be namespaced
by the scorer (``memory.searched``); ``run_scorers`` also namespaces any bare
metric name it receives. Scorers may import ``agent_takt.traces`` public models
only; no scheduler, storage or git internals.

Implementation modules (common, outcome, memory, review) are imported lazily and
tolerantly, so the registry works before they exist. The interface is a plain
callable over ``RunContext``, so a future LLM-judge scorer fits without changes.
"""

from __future__ import annotations

import importlib
import json
import re
import shlex
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from agent_takt.traces.models import EVENT_TOOL_CALL

from ..metrics import MetricInfo, register_metrics
from ..models import RunContext

MetricValue = bool | int | float | None
ScorerFn = Callable[[RunContext], dict[str, MetricValue]]

ALWAYS_ON: tuple[str, ...] = ("common",)
_IMPL_MODULES: tuple[str, ...] = ("common", "outcome", "memory", "review")

_REGISTRY: dict[str, ScorerFn] = {}
_DECLARED: dict[str, tuple[str, ...]] = {}  # scorer name -> metric names it declared
_loaded = False


class UnknownScorerError(KeyError):
    """Raised for a scorer name that is not registered."""

    def __str__(self) -> str:  # KeyError would repr() the message
        return str(self.args[0]) if self.args else ""


def scorer(name: str, metrics: Iterable[MetricInfo] = ()) -> Callable[[ScorerFn], ScorerFn]:
    """Decorator registering ``fn`` under ``name``.

    ``metrics`` declares the metadata (label, explanation, kind, direction,
    verb phrase) of the metrics this scorer emits; they are added to the metric
    registry so reports can render them.
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("scorer name must be a non-empty string")

    def decorate(fn: ScorerFn) -> ScorerFn:
        if not callable(fn):
            raise TypeError(f"scorer {name!r} must be callable")
        existing = _REGISTRY.get(name)
        if existing is not None and existing is not fn:
            raise ValueError(f"scorer {name!r} is already registered")
        declared = tuple(metrics)
        register_metrics(declared)
        _REGISTRY[name] = fn
        _DECLARED[name] = tuple(m.name for m in declared)
        return fn

    return decorate


def load_implementations() -> None:
    """Import implementation submodules that exist; ignore ones that don't."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    for mod in _IMPL_MODULES:
        full = f"{__name__}.{mod}"
        try:
            importlib.import_module(full)
        except ModuleNotFoundError as exc:
            if exc.name != full:  # a real missing dependency inside the module
                raise


def declared_metrics(name: str) -> tuple[str, ...]:
    """Names of the metrics the scorer ``name`` declared when it was registered."""
    load_implementations()
    return _DECLARED.get(name, ())


def known_scorers() -> list[str]:
    load_implementations()
    return sorted(_REGISTRY)


def get_scorer(name: str) -> ScorerFn:
    load_implementations()
    try:
        return _REGISTRY[name]
    except KeyError:
        raise UnknownScorerError(
            f"unknown scorer {name!r}; known scorers: {', '.join(sorted(_REGISTRY)) or '(none)'}"
        ) from None


def always_on_scorers() -> list[str]:
    """Always-on scorer names that are currently registered."""
    load_implementations()
    return [n for n in ALWAYS_ON if n in _REGISTRY]


def _namespace(name: str, metrics: dict[str, Any]) -> dict[str, MetricValue]:
    out: dict[str, MetricValue] = {}
    for key, value in (metrics or {}).items():
        key = str(key)
        out[key if key.startswith(f"{name}.") or "." in key else f"{name}.{key}"] = value
    return out


def run_scorers(ctx: RunContext, names: Iterable[str] = ()) -> dict[str, MetricValue]:
    """Run always-on scorers plus ``names`` (deduplicated) and merge their metrics."""
    ordered: list[str] = []
    for n in [*always_on_scorers(), *names]:
        if n not in ordered:
            ordered.append(n)
    merged: dict[str, MetricValue] = {}
    for n in ordered:
        fn = get_scorer(n)  # raises for unknown names
        merged.update(_namespace(n, fn(ctx)))
    return merged


# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------


def tool_calls(ctx: RunContext) -> dict[str, list[dict[str, Any]]]:
    """``tool_call`` trace events grouped by bead id (beads without any are kept empty)."""
    return {
        bead_id: [e for e in events if isinstance(e, dict) and e.get("kind") == EVENT_TOOL_CALL]
        for bead_id, events in (ctx.trace_events or {}).items()
    }


def iter_tool_calls(ctx: RunContext) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield ``(bead_id, tool_call_event)`` in per-bead trace order."""
    for bead_id, events in tool_calls(ctx).items():
        for event in events:
            yield bead_id, event


def bash_command(event: dict[str, Any]) -> str | None:
    """The command string of a Bash tool_call event, else ``None``."""
    if event.get("tool") != "Bash":
        return None
    inp = event.get("input")
    cmd = inp.get("command") if isinstance(inp, dict) else None
    return cmd if isinstance(cmd, str) else None


def iter_bash_commands(ctx: RunContext) -> Iterator[tuple[str, dict[str, Any], str]]:
    """Yield ``(bead_id, event, command)`` for every Bash tool call."""
    for bead_id, event in iter_tool_calls(ctx):
        cmd = bash_command(event)
        if cmd is not None:
            yield bead_id, event, cmd


def command_tokens(command: str) -> list[str]:
    """Shell-split ``command``; falls back to whitespace split if unparseable."""
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def is_takt_invocation(command: str) -> bool:
    """True when an executable token is ``takt``/``takt-*`` (any path, unexpanded
    ``$TAKT_CMD`` included) or the command contains ``uv run ... takt``."""
    if re.search(r"\buv\s+run\b[^|;&]*\btakt\b", command):
        return True
    for tok in command_tokens(command):
        base = tok.rstrip("}\"'").replace("\\", "/").rsplit("/", 1)[-1]
        if base in ("$TAKT_CMD", "${TAKT_CMD") or base == "TAKT_CMD":
            return True
        if base == "takt" or base.startswith("takt-"):
            return True
    return False


def _raw_candidates(ctx: RunContext, bead_id: str) -> list[Path]:
    roots: list[Path] = []
    if ctx.run_dir is not None:
        roots += [Path(ctx.run_dir) / "traces", Path(ctx.run_dir) / ".takt" / "traces"]
    if ctx.sandbox_path is not None:
        roots.append(Path(ctx.sandbox_path) / ".takt" / "traces")
    found: list[Path] = []
    for root in roots:
        d = root / bead_id
        if d.is_dir():
            found.extend(sorted(d.glob("*.raw.jsonl")))
    return found


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return "" if content is None else str(content)


def raw_tool_results(ctx: RunContext, bead_id: str) -> dict[str, str]:
    """Full tool-result text from a bead's ``raw.jsonl`` files, keyed by ``call_id``
    (the transcript's ``tool_use_id``). Missing/malformed files yield fewer entries."""
    results: dict[str, str] = {}
    for path in _raw_candidates(ctx, bead_id):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            msg = rec.get("message") if isinstance(rec, dict) else None
            content = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    cid = block.get("tool_use_id")
                    if isinstance(cid, str) and cid:
                        results[cid] = _result_text(block.get("content"))
    return results


def full_tool_result(
    ctx: RunContext,
    bead_id: str,
    event: dict[str, Any],
    _cache: dict[str, dict[str, str]] | None = None,
) -> str:
    """Full result text for a tool_call event matched by ``call_id``; falls back to
    the event's (truncated) ``result_excerpt`` when the raw record is unavailable."""
    raw = (_cache[bead_id] if _cache is not None and bead_id in _cache else None)
    if raw is None:
        raw = raw_tool_results(ctx, bead_id)
        if _cache is not None:
            _cache[bead_id] = raw
    text = raw.get(event.get("call_id") or "")
    if text is None:
        text = event.get("result_excerpt") or ""
    return text


__all__ = [
    "ALWAYS_ON",
    "declared_metrics",
    "load_implementations",
    "MetricValue",
    "ScorerFn",
    "UnknownScorerError",
    "always_on_scorers",
    "bash_command",
    "command_tokens",
    "full_tool_result",
    "get_scorer",
    "is_takt_invocation",
    "iter_bash_commands",
    "iter_tool_calls",
    "known_scorers",
    "raw_tool_results",
    "run_scorers",
    "scorer",
    "tool_calls",
]
