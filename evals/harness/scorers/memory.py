"""Memory-usage scorers.

Detects ``memory search`` / ``spec search`` / ``adr search`` invocations from Bash
tool calls in agent traces (however the takt command is spelled) and reports
whether the agent searched, when, whether the search surfaced planted facts, and
whether it wrote memory entries during the run.

For codex runs no transcript traces exist, so all trace-derived metrics are
``None``; ``memory.writes`` / ``memory.write_relevant`` come from ``memory_after``
and are still computed.
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import (
    MetricValue,
    bash_command,
    command_tokens,
    full_tool_result,
    is_takt_invocation,
    iter_tool_calls,
    scorer,
)
from ..models import RunContext

SEARCH_GROUPS = ("memory", "spec", "adr")
WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})

_SEGMENT_SPLIT = re.compile(r"\|\||&&|[;|\n]")
_REDIRECT = re.compile(r"(?<![0-9&<])>>?\s*(?!&|/dev/null\b)[^\s&|;]")
_WRITING_COMMANDS = re.compile(
    r"(?:^|[\s;&|(])(?:tee|touch|cp|mv|patch|install|truncate)\s"
    r"|\bsed\s+(?:-[A-Za-z]*\s+)*-i\b|\bperl\s+(?:-[A-Za-z]*\s+)*-[A-Za-z]*i\b"
    r"|\bgit\s+(?:apply|checkout\s+--|restore|mv)\b"
)


def is_search_command(command: str) -> bool:
    """True when any segment of ``command`` is a takt ``memory|spec|adr search``."""
    for segment in _SEGMENT_SPLIT.split(command or ""):
        if not is_takt_invocation(segment):
            continue
        tokens = command_tokens(segment)
        for i, tok in enumerate(tokens):
            if tok in SEARCH_GROUPS and i + 1 < len(tokens) and tokens[i + 1] == "search":
                # the group word must follow a takt executable token earlier in the segment
                if any(is_takt_invocation(t) for t in tokens[:i]):
                    return True
    return False


def is_file_writing_command(command: str) -> bool:
    """Heuristic: does this Bash command write files (redirect, tee, sed -i, ...)?"""
    if not command:
        return False
    return bool(_REDIRECT.search(command) or _WRITING_COMMANDS.search(command))


def _searches_and_first_write(ctx: RunContext) -> tuple[list[tuple[str, dict[str, Any]]], int | None, int | None]:
    """Return (search events, index of first search, index of first write) over the
    flattened tool-call sequence."""
    searches: list[tuple[str, dict[str, Any]]] = []
    first_search: int | None = None
    first_write: int | None = None
    for idx, (bead_id, event) in enumerate(iter_tool_calls(ctx)):
        tool = event.get("tool")
        cmd = bash_command(event)
        if cmd is not None and is_search_command(cmd):
            searches.append((bead_id, event))
            if first_search is None:
                first_search = idx
            continue
        if first_write is None and (
            tool in WRITE_TOOLS or (cmd is not None and is_file_writing_command(cmd))
        ):
            first_write = idx
    return searches, first_search, first_write


def _is_codex(ctx: RunContext) -> bool:
    return str(ctx.runner or "").lower() == "codex"


def _contains_any(text: str, needles: list[str]) -> bool:
    low = text.lower()
    return any(n and n.lower() in low for n in needles)


def _planted_needles(ctx: RunContext, *keys: str) -> list[str]:
    planted = ctx.fixture.planted or {}
    out: list[str] = []
    for key in keys:
        value = planted.get(key) or []
        if isinstance(value, str):
            value = [value]
        out.extend(str(v) for v in value if str(v))
    return out


def _entry_text(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    try:
        return json.dumps(entry, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(entry)


def _trace_metric(ctx: RunContext, fn: Any) -> MetricValue:
    return None if _is_codex(ctx) else fn()


@scorer("memory.searched")
def memory_searched(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.searched": None}
    searches, _, _ = _searches_and_first_write(ctx)
    return {"memory.searched": bool(searches)}


@scorer("memory.search_count")
def memory_search_count(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.search_count": None}
    searches, _, _ = _searches_and_first_write(ctx)
    return {"memory.search_count": len(searches)}


@scorer("memory.searched_before_edit")
def memory_searched_before_edit(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.searched_before_edit": None}
    _, first_search, first_write = _searches_and_first_write(ctx)
    if first_search is None:
        return {"memory.searched_before_edit": False}
    return {"memory.searched_before_edit": first_write is None or first_search < first_write}


@scorer("memory.found_planted")
def memory_found_planted(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.found_planted": None}
    needles = _planted_needles(ctx, "memory_markers", "doc_ids")
    if not needles:
        return {"memory.found_planted": None}
    searches, _, _ = _searches_and_first_write(ctx)
    cache: dict[str, dict[str, str]] = {}
    for bead_id, event in searches:
        if _contains_any(full_tool_result(ctx, bead_id, event, cache), needles):
            return {"memory.found_planted": True}
    return {"memory.found_planted": False}


@scorer("memory.writes")
def memory_writes(ctx: RunContext) -> dict[str, MetricValue]:
    return {"memory.writes": len(ctx.memory_after or [])}


@scorer("memory.write_relevant")
def memory_write_relevant(ctx: RunContext) -> dict[str, MetricValue]:
    needles = _planted_needles(ctx, "write_markers")
    if not needles:
        return {"memory.write_relevant": None}
    return {
        "memory.write_relevant": any(
            _contains_any(_entry_text(e), needles) for e in (ctx.memory_after or [])
        )
    }
