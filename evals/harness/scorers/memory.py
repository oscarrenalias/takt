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

from ..extensions import esc, register_sample_hook, register_section
from ..metrics import HIGHER_BETTER, NEUTRAL, metric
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

MAX_EXCERPT = 200
MAX_QUERY = 400

SEARCHED = [metric("memory.searched", "Looked things up", "The agent ran at least one memory, spec or ADR search.",
                   "bool", HIGHER_BETTER, phrase="looked things up")]
SEARCH_COUNT = [metric("memory.search_count", "Number of lookups",
                       "How many memory, spec or ADR searches the agent ran.", "count", NEUTRAL)]
BEFORE_EDIT = [metric("memory.searched_before_edit", "Looked up before editing",
                      "The agent searched before it made its first file change.", "bool", HIGHER_BETTER,
                      phrase="looked things up before editing")]
FOUND = [metric("memory.found_planted", "Found the planted fact",
                "A search result contained the fact the fixture planted in memory, an ADR or a spec.", "bool",
                HIGHER_BETTER, phrase="found the planted fact")]
WRITES = [metric("memory.writes", "Memory entries written",
                 "How many new memory entries the agent added during the run.", "count", NEUTRAL)]
WRITE_RELEVANT = [metric("memory.write_relevant", "Wrote the relevant fact",
                         "A memory entry the agent added mentions the fact the fixture expected to be recorded.",
                         "bool", HIGHER_BETTER, phrase="wrote the relevant fact to memory")]

CONSULTED = [metric("memory.consulted", "Consulted project context",
                    "The agent searched memory, specs or ADRs, ran a takt spec/ADR show or list, or read a file under specs/ or adr/.",
                    "bool", HIGHER_BETTER, phrase="consulted project context")]
CONSULTED_BEFORE_EDIT = [metric("memory.consulted_before_edit", "Consulted context before editing",
                                "The agent consulted project context before it made its first file change.",
                                "bool", HIGHER_BETTER, phrase="consulted project context before editing")]

SEARCH_GROUPS = ("memory", "spec", "adr")
LOOKUP_VERBS = {"memory": ("search",), "spec": ("search", "show", "list"), "adr": ("search", "show", "list")}
DOC_DIRS = ("specs", "adr")
READ_TOOLS = frozenset({"Read", "Grep", "Glob"})
_READ_COMMANDS = frozenset({"cat", "sed", "head", "tail", "less", "more", "grep", "rg", "bat", "awk", "nl"})
WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})

_SEGMENT_SPLIT = re.compile(r"\|\||&&|[;|\n]")
_REDIRECT = re.compile(r"(?<![0-9&<])>>?\s*(?!&|/dev/null\b)[^\s&|;]")
_WRITING_COMMANDS = re.compile(
    r"(?:^|[\s;&|(])(?:tee|touch|cp|mv|patch|install|truncate)\s"
    r"|\bsed\s+(?:-[A-Za-z]*\s+)*-i\b|\bperl\s+(?:-[A-Za-z]*\s+)*-[A-Za-z]*i\b"
    r"|\bgit\s+(?:apply|checkout\s+--|restore|mv)\b"
)


_INDIRECT = re.compile(r"\beval\b|\bxargs\b|\$\{?[A-Za-z_]+\}?\s+\$")


def _matches_lookup(command: str, verbs: dict[str, tuple[str, ...]]) -> bool:
    """A takt ``<group> <verb>`` invocation, including quoted-string loops such as
    ``for c in "memory search x"; do eval "$TAKT_CMD $c"; done``."""
    for segment in _SEGMENT_SPLIT.split(command or ""):
        if not is_takt_invocation(segment):
            continue
        tokens = command_tokens(segment)
        for i, tok in enumerate(tokens):
            if tok in verbs and i + 1 < len(tokens) and tokens[i + 1] in verbs[tok]:
                # the group word must follow a takt executable token earlier in the segment
                if any(is_takt_invocation(t) for t in tokens[:i]):
                    return True
    if command and _INDIRECT.search(command) and (
        is_takt_invocation(command) or re.search(r"\$\{?TAKT_CMD\b|\btakt\b", command)
    ):
        for g, vs in verbs.items():
            if re.search(rf"(?<![\w-]){g}\s+(?:{{}})\b".format("|".join(vs)), command):
                return True
    return False


def is_search_command(command: str) -> bool:
    """True when any segment of ``command`` is a takt ``memory|spec|adr search``."""
    return _matches_lookup(command, {g: ("search",) for g in SEARCH_GROUPS})


def is_consult_command(command: str) -> bool:
    """True when ``command`` runs a takt memory search or a spec/adr search, show or list."""
    return _matches_lookup(command, LOOKUP_VERBS)


def _under_doc_dir(path: str, root: str | None) -> bool:
    p = str(path or "").strip().strip("\"'")
    if not p:
        return False
    if root:
        r = str(root).rstrip("/") + "/"
        if p.startswith(r):
            p = p[len(r):]
    p = p.lstrip("./") if p.startswith("./") else p
    if p.startswith("/"):
        return False
    first = p.split("/", 1)[0]
    return first in DOC_DIRS and ("/" in p or p in DOC_DIRS)


def _reads_doc_dir(event: dict[str, Any], root: str | None) -> bool:
    """A Read/Grep/Glob call or a cat/grep/... Bash command targeting specs/ or adr/."""
    tool = event.get("tool")
    inp = event.get("input")
    inp = inp if isinstance(inp, dict) else {}
    if tool in READ_TOOLS:
        return any(_under_doc_dir(str(inp.get(k) or ""), root) for k in (("file_path", "path", "pattern") if tool == "Glob" else ("file_path", "path")))
    cmd = bash_command(event)
    if cmd is None:
        return False
    for segment in _SEGMENT_SPLIT.split(cmd):
        tokens = command_tokens(segment)
        if not tokens or tokens[0].rsplit("/", 1)[-1] not in _READ_COMMANDS:
            continue
        if any(_under_doc_dir(t, root) for t in tokens[1:] if not t.startswith("-")):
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


def _consultations_and_first_write(
    ctx: RunContext,
) -> tuple[list[tuple[str, dict[str, Any]]], int | None, int | None]:
    """Like ``_searches_and_first_write`` but counting every consultation of project context."""
    root = str(ctx.sandbox_path) if ctx.sandbox_path else None
    found: list[tuple[str, dict[str, Any]]] = []
    first_consult: int | None = None
    first_write: int | None = None
    for idx, (bead_id, event) in enumerate(iter_tool_calls(ctx)):
        tool = event.get("tool")
        cmd = bash_command(event)
        if (cmd is not None and is_consult_command(cmd)) or _reads_doc_dir(event, root):
            found.append((bead_id, event))
            if first_consult is None:
                first_consult = idx
            continue
        if first_write is None and (
            tool in WRITE_TOOLS or (cmd is not None and is_file_writing_command(cmd))
        ):
            first_write = idx
    return found, first_consult, first_write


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


@scorer("memory.searched", metrics=SEARCHED)
def memory_searched(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.searched": None}
    searches, _, _ = _searches_and_first_write(ctx)
    return {"memory.searched": bool(searches)}


@scorer("memory.consulted", metrics=CONSULTED)
def memory_consulted(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.consulted": None}
    consulted, _, _ = _consultations_and_first_write(ctx)
    return {"memory.consulted": bool(consulted)}


@scorer("memory.consulted_before_edit", metrics=CONSULTED_BEFORE_EDIT)
def memory_consulted_before_edit(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.consulted_before_edit": None}
    _, first, first_write = _consultations_and_first_write(ctx)
    if first is None:
        return {"memory.consulted_before_edit": False}
    return {"memory.consulted_before_edit": first_write is None or first < first_write}


@scorer("memory.search_count", metrics=SEARCH_COUNT)
def memory_search_count(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.search_count": None}
    searches, _, _ = _searches_and_first_write(ctx)
    return {"memory.search_count": len(searches)}


@scorer("memory.searched_before_edit", metrics=BEFORE_EDIT)
def memory_searched_before_edit(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.searched_before_edit": None}
    _, first_search, first_write = _searches_and_first_write(ctx)
    if first_search is None:
        return {"memory.searched_before_edit": False}
    return {"memory.searched_before_edit": first_write is None or first_search < first_write}


@scorer("memory.found_planted", metrics=FOUND)
def memory_found_planted(ctx: RunContext) -> dict[str, MetricValue]:
    if _is_codex(ctx):
        return {"memory.found_planted": None}
    needles = _planted_needles(ctx, "memory_markers", "doc_ids")
    if not needles:
        return {"memory.found_planted": None}
    consulted, _, _ = _consultations_and_first_write(ctx)
    cache: dict[str, dict[str, str]] = {}
    for bead_id, event in consulted:
        if _contains_any(full_tool_result(ctx, bead_id, event, cache), needles):
            return {"memory.found_planted": True}
    return {"memory.found_planted": False}


@scorer("memory.writes", metrics=WRITES)
def memory_writes(ctx: RunContext) -> dict[str, MetricValue]:
    return {"memory.writes": len(ctx.memory_after or [])}


@scorer("memory.write_relevant", metrics=WRITE_RELEVANT)
def memory_write_relevant(ctx: RunContext) -> dict[str, MetricValue]:
    needles = _planted_needles(ctx, "write_markers")
    if not needles:
        return {"memory.write_relevant": None}
    return {
        "memory.write_relevant": any(
            _contains_any(_entry_text(e), needles) for e in (ctx.memory_after or [])
        )
    }


# --------------------------------------------------------------------------
# Run-detail section: lookups
# --------------------------------------------------------------------------


def _excerpt(text: Any, limit: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def search_commands(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """``(command, result_excerpt)`` of every memory/spec/ADR search among tool-call events."""
    out = []
    for ev in events:
        inp = ev.get("input")
        cmd = inp.get("command") if ev.get("tool") == "Bash" and isinstance(inp, dict) else None
        if isinstance(cmd, str) and is_search_command(cmd):
            out.append((cmd, ev.get("result_excerpt") or ""))
    return out


def lookups(detail: dict[str, Any]) -> list[dict[str, Any]]:
    fixture = detail.get("fixture")
    planted = (getattr(fixture, "planted", None) or {}) if fixture is not None else {}
    needles: list[str] = []
    for key in ("memory_markers", "doc_ids"):
        v = planted.get(key) or []
        needles += [str(x).lower() for x in ([v] if isinstance(v, str) else v) if str(x)]
    return [
        {"query": _excerpt(c, MAX_QUERY), "excerpt": _excerpt(res, MAX_EXCERPT),
         "planted": bool(needles) and any(n in f"{c} {res}".lower() for n in needles)}
        for c, res in search_commands(detail.get("events") or [])
    ]


def _render_lookups(detail: dict[str, Any]) -> str:
    if detail.get("codex"):
        return '<p class="muted">n/a</p>'
    found = lookups(detail)
    if not found:
        return '<p class="muted"><em>no lookups</em></p>'
    items = []
    for lk in found:
        flag = ('<span class="hit-yes">found the planted fact</span>' if lk["planted"]
                else '<span class="hit-no">planted fact not in result</span>')
        ex = f' <span class="muted">{esc(lk["excerpt"])}</span>' if lk["excerpt"] else ""
        items.append(f'<li><code>{esc(lk["query"])}</code> - {flag}{ex}</li>')
    return "<ul>" + "".join(items) + "</ul>"


def _text_lookups(detail: dict[str, Any]) -> list[str]:
    if detail.get("codex"):
        return ["n/a"]
    pairs = search_commands(detail.get("events") or [])
    if not pairs:
        return ["_none_"]
    return [f"- `{_excerpt(c, MAX_EXCERPT)}` → {_excerpt(res, MAX_EXCERPT) or '(no result excerpt)'}" for c, res in pairs]


register_section("lookups", "Lookups", _render_lookups, _text_lookups)


# --------------------------------------------------------------------------
# Sample data
# --------------------------------------------------------------------------

_DISTRACTORS = [
    "the project uses the tests/ layout; run the suite with the documented command",
    "The release checklist lives in docs/releasing.md",
    "CSV exports use UTF-8 with a BOM for Excel compatibility",
]
_QUERIES = ["project conventions", "rounding rules", "export format", "testing"]


def _sample_metrics(ctx: dict[str, Any]) -> None:
    rng, m, fx = ctx["rng"], ctx["metrics"], ctx["fixture"]
    control = ctx["control"]
    p = min(ctx["strength"], 0.3) if control else ctx["strength"]
    searched = rng.random() < p
    found = searched and not control and rng.random() < 0.8
    n = rng.randint(1, 3) if searched else 0
    ctx["searches"] = n if "memory.searched" in m else 0
    ctx["found"] = found
    if "memory.searched" in m:
        m["memory.searched"] = searched
    if "memory.search_count" in m:
        m["memory.search_count"] = n
    if "memory.searched_before_edit" in m:
        m["memory.searched_before_edit"] = searched and rng.random() < 0.85
    if "memory.found_planted" in m:
        m["memory.found_planted"] = found
    if "memory.writes" in m:
        m["memory.writes"] = rng.choice([0, 1, 1])
    if "memory.write_relevant" in m:
        m["memory.write_relevant"] = bool(m.get("memory.writes")) and rng.random() < 0.7
    if "memory.consulted" in m:
        m["memory.consulted"] = searched or rng.random() < 0.1
    if "memory.consulted_before_edit" in m:
        m["memory.consulted_before_edit"] = bool(m.get("memory.consulted")) and rng.random() < 0.85
    ctx["fixture"] = fx


def _sample_artifacts(ctx: dict[str, Any]) -> None:
    rng, fx = ctx["rng"], ctx["fixture"]
    planted = fx.planted or {}
    needles = list(planted.get("memory_markers") or []) or ["the planted fact"]
    for i in range(ctx.get("searches", 0)):
        hit = ctx.get("found") and i == 0
        query = " ".join(str(ctx["title"]).lower().split()[:3]) if hit else rng.choice(_QUERIES)
        group = "memory" if hit else rng.choice(["memory", "adr", "spec"])
        excerpt = f"1. {needles[0]} - see the project decision record" if hit else f"1. {rng.choice(_DISTRACTORS)}"
        ctx["events"].insert(1 + i, {"kind": "tool_call", "tool": "Bash",
                                     "input": {"command": f'$TAKT_CMD {group} search "{query}"'},
                                     "result_excerpt": excerpt})


for _name in ("memory.searched", "memory.write_relevant"):
    register_sample_hook(_name, metrics=_sample_metrics, artifacts=_sample_artifacts)
