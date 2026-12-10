from __future__ import annotations

import json
from pathlib import Path

from ._assets import packaged_templates_dir
from .config import CommonConfig
from .models import Bead, HandoffSummary

BUILT_IN_AGENT_TYPES = ("planner", "developer", "tester", "documentation", "review", "recovery", "investigator", "defect")
DEFAULT_TEMPLATES_DIR = packaged_templates_dir()
_EXECUTION_HISTORY_PROMPT_CAP = 5

# Inline copy of the agent output schema used for recovery prompts.
# Kept here to avoid a circular import with runner.py, which imports build_worker_prompt.
AGENT_OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "outcome": {"type": "string", "enum": ["completed", "blocked", "failed"]},
        "summary": {"type": "string"},
        "completed": {"type": "string"},
        "remaining": {"type": "string"},
        "risks": {"type": "string"},
        "verdict": {"type": "string", "enum": ["approved", "needs_changes"]},
        "findings_count": {"type": "integer", "minimum": 0},
        "requires_followup": {"type": "boolean"},
        "expected_files": {"type": "array", "items": {"type": "string"}},
        "expected_globs": {"type": "array", "items": {"type": "string"}},
        "touched_files": {"type": "array", "items": {"type": "string"}},
        "changed_files": {"type": "array", "items": {"type": "string"}},
        "updated_docs": {"type": "array", "items": {"type": "string"}},
        "next_action": {"type": "string"},
        "next_agent": {"type": "string"},
        "block_reason": {"type": "string"},
        "conflict_risks": {"type": "string"},
        "design_decisions": {"type": "string", "default": ""},
        "test_coverage_notes": {"type": "string", "default": ""},
        "known_limitations": {"type": "string", "default": ""},
        "assumptions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "statement": {"type": "string"},
                    "rationale": {"type": "string"},
                    "scope": {"type": "string", "enum": ["local", "structural"]},
                },
                "required": ["statement", "rationale", "scope"],
            },
        },
        "criteria_status": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "index": {"type": "integer", "minimum": 0},
                    "status": {"type": "string", "enum": ["met", "unmet", "descoped"]},
                    "evidence": {"type": "string"},
                },
                "required": ["index", "status", "evidence"],
            },
        },
        "discovered_issues": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "agent_type": {"type": "string", "enum": ["developer", "defect"]},
                    "expected_files": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "description", "agent_type", "expected_files"],
            },
        },
        "new_beads": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "agent_type": {"type": "string", "enum": ["planner", "developer", "tester", "documentation", "review", "recovery", "defect"]},
                    "description": {"type": "string"},
                    "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                    "dependencies": {"type": "array", "items": {"type": "string"}},
                    "linked_docs": {"type": "array", "items": {"type": "string"}},
                    "expected_files": {"type": "array", "items": {"type": "string"}},
                    "expected_globs": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "agent_type", "description", "acceptance_criteria", "dependencies", "linked_docs", "expected_files", "expected_globs"],
            },
        },
    },
    "required": [
        "outcome", "summary", "completed", "remaining", "risks", "verdict",
        "findings_count", "requires_followup", "expected_files", "expected_globs",
        "touched_files", "changed_files", "updated_docs", "next_action", "next_agent",
        "block_reason", "conflict_risks", "design_decisions", "test_coverage_notes",
        "known_limitations", "assumptions", "criteria_status", "discovered_issues", "new_beads",
    ],
}


def supported_agent_types(config_types: list[str] | None = None) -> tuple[str, ...]:
    return tuple(config_types) if config_types else BUILT_IN_AGENT_TYPES


def render_context_snippets(context_paths: list[Path], root: Path) -> str:
    if not context_paths:
        return "No linked repository documents were provided."
    rendered: list[str] = []
    for path in context_paths:
        try:
            label = str(path.relative_to(root))
        except ValueError:
            label = path.name
        rendered.append(f"- {label}")
    return "\n".join(rendered)


_ADR_INDEX_LIMIT = 60
_ADR_DESCRIPTION_MAX = 160


def render_approved_adr_index(main_root: str | Path) -> str:
    """Render a compact index of approved ADRs, or ``""`` when there are none."""
    from .documents.registry import get_store

    docs = get_store(main_root, "adr").list(status="approved")
    if not docs:
        return ""

    def _accepted(doc) -> str:
        return str(doc.frontmatter.get("accepted_at") or "")

    total = len(docs)
    if total > _ADR_INDEX_LIMIT:
        docs = sorted(docs, key=_accepted, reverse=True)[:_ADR_INDEX_LIMIT]
    docs = sorted(docs, key=lambda d: d.id)

    lines = ["Approved architecture decisions (binding; read with $TAKT_CMD adr show <id>):"]
    for doc in docs:
        title = str(doc.frontmatter.get("title") or "").strip()
        desc = " ".join(str(doc.frontmatter.get("description") or "").split())
        if len(desc) > _ADR_DESCRIPTION_MAX:
            desc = desc[:_ADR_DESCRIPTION_MAX]
        lines.append(f"{doc.id} — {title} — {desc}")
    if total > _ADR_INDEX_LIMIT:
        lines.append(
            f"… and {total - _ADR_INDEX_LIMIT} more: $TAKT_CMD adr list --status approved"
        )
    return "\n".join(lines)


def render_agent_output_requirements(agent_type: str) -> str:
    if agent_type == "investigator":
        return (
            "Structured output requirements:\n"
            "- Set `outcome` to `completed` or `blocked`.\n"
            "- Populate `findings` with a detailed analysis of your codebase investigation.\n"
            "- Populate `recommendations` with prioritised action items derived from the findings.\n"
            "- Populate `risk_areas` with identified risks if the findings are left unaddressed.\n"
            "- Set `report_path` to the relative path of the written report file (e.g. `docs/investigator/<slug>.md`).\n"
            "- Always include `block_reason`; use an empty string when the bead is not blocked.\n"
            "- Do not include `verdict`, `changed_files`, or `next_agent` — these fields are not part of the investigator output schema.\n\n"
        )
    common_requirements = (
        "Structured output requirements:\n"
        "- always set `verdict` to `approved` or `needs_changes`.\n"
        "- Always set `findings_count`; use `0` when there are no unresolved findings in this pass.\n"
        "- Set `requires_followup` explicitly.\n"
    )
    if agent_type != "recovery":
        common_requirements += (
            "- If you notice an unrelated problem, do not fix it and do not run `takt bead create`; "
            "describe it in `discovered_issues`. The operator triages these.\n"
        )
    if agent_type not in {"review", "tester"}:
        return (
            common_requirements
            + "- Use `approved` when this bead is complete without follow-up; use `needs_changes` when blocking or handing off unresolved work.\n\n"
        )
    adr_rule = ""
    if agent_type == "review":
        adr_rule = (
            "- Check the change against every linked ADR and the approved ADR index. "
            "A change that contradicts an approved ADR is a finding and the verdict must be `needs_changes`, "
            "unless the bead's spec explicitly supersedes that ADR (name the superseding ADR or spec). "
            "Report each such conflict in `risks` prefixed `ADR conflict: ADR-xxxx — `.\n"
        )
    return (
        common_requirements
        + adr_rule
        + "- For this agent type, set `findings_count` to the number of unresolved findings in this pass.\n"
        + "- Set `requires_followup` explicitly; use `false` for `approved` and `true` for `needs_changes` unless there is a documented exception.\n"
        + "- When `verdict` is `needs_changes`, include a concrete `block_reason` and hand off to the next agent when appropriate.\n"
        + "- Keep `completed`, `remaining`, and `risks` as concise narrative context only; they do not replace the structured verdict fields.\n\n"
    )

def guardrail_template_path(
    agent_type: str,
    *,
    root: Path | None = None,
    templates_dir: str | None = None,
    agent_types: list[str] | None = None,
) -> Path:
    allowed = supported_agent_types(agent_types)
    if agent_type not in allowed:
        raise ValueError(f"Unsupported agent type for worker prompt: {agent_type}")
    if root is None:
        resolved_dir = DEFAULT_TEMPLATES_DIR
    elif templates_dir is not None:
        resolved_dir = Path(root) / templates_dir
    else:
        resolved_dir = Path(root) / "templates" / "agents"
    return resolved_dir / f"{agent_type}.md"


def apply_guardrail_placeholders(text: str, common_config: CommonConfig | None) -> str:
    """Substitute ``{{LANGUAGE}}``, ``{{TEST_COMMAND}}`` and ``{{BUILD_CHECK_COMMAND}}``.

    Values come from *common_config*; missing values fall back to neutral wording.
    Text without placeholders (e.g. templates already substituted by ``takt init``)
    is returned unchanged.
    """
    language = (common_config.language if common_config else None) or "code"
    test_command = (common_config.test_command if common_config else None) or "the project test command"
    build_check = (
        (common_config.build_check_command if common_config else None)
        or "the project's quick syntax or compile check"
    )
    return (
        text.replace("{{LANGUAGE}}", language)
        .replace("{{TEST_COMMAND}}", test_command)
        .replace("{{BUILD_CHECK_COMMAND}}", build_check)
    )


def load_guardrail_template(
    agent_type: str,
    *,
    root: Path | None = None,
    templates_dir: str | None = None,
    agent_types: list[str] | None = None,
    common_config: CommonConfig | None = None,
) -> tuple[Path, str]:
    path = guardrail_template_path(
        agent_type, root=root, templates_dir=templates_dir, agent_types=agent_types,
    )
    if not path.is_file():
        raise FileNotFoundError(
            f"Missing guardrail template for built-in agent '{agent_type}' at {path}. "
            "Add the matching templates/agents/<agent_type>.md file before running this worker."
        )
    text = path.read_text(encoding="utf-8").strip()
    return path, apply_guardrail_placeholders(text, common_config)


def _render_dep_assumptions(agent_type: str, dep_handoffs: list) -> list[str]:
    """Render dependency assumptions: review sees all (structural first), tester only structural."""
    entries: list[tuple[str, dict[str, str], str]] = []
    for item in dep_handoffs:
        if isinstance(item, tuple):
            dep_id, handoff = item
        else:
            dep_id, handoff = "", item
        for assumption in getattr(handoff, "assumptions", None) or []:
            scope = assumption.get("scope") or "structural"
            if agent_type == "tester" and scope != "structural":
                continue
            entries.append((scope, assumption, dep_id))
    if not entries:
        return []
    entries.sort(key=lambda e: 0 if e[0] == "structural" else 1)
    lines = ["Assumptions from dependencies:"]
    for scope, assumption, dep_id in entries:
        line = f"  [{scope}] {assumption.get('statement', '')}"
        if assumption.get("rationale"):
            line += f" — {assumption['rationale']}"
        if dep_id:
            line += f" (from {dep_id})"
        lines.append(line)
    return lines


def _render_criteria_accounting(
    dep_handoffs: list, criteria_state: tuple[list[dict], list[dict]]
) -> list[str]:
    """Render unmet/resolved/descoped dependency criteria for review prompts."""
    unresolved, resolved = criteria_state
    lines: list[str] = []
    for item in unresolved:
        lines.append(
            f"  [unmet] {item['bead_id']} #{item['index']}: {item['criterion']} — {item['evidence']}"
        )
    for item in resolved:
        lines.append(
            f"  [resolved] {item['bead_id']} #{item['index']}: {item['criterion']}"
            f" — resolved by {item['resolved_by']}: {item['evidence']}"
        )
    for entry in dep_handoffs:
        dep_id, handoff = entry if isinstance(entry, tuple) else ("", entry)
        for crit in getattr(handoff, "criteria_status", None) or []:
            if isinstance(crit, dict) and crit.get("status") == "descoped":
                lines.append(
                    f"  [descoped] {dep_id} #{crit.get('index')}: {crit.get('criterion', '')}"
                    f" — {crit.get('evidence', '')}"
                )
    if not lines:
        lines.append("  All dependency acceptance criteria reported met.")
    return ["Acceptance criteria accounting from dependencies:"] + lines


def render_dep_handoff_context(
    agent_type: str,
    dep_handoffs: list,
    *,
    criteria_state: tuple[list[dict], list[dict]] | None = None,
) -> str:
    """Render structured handoff fields from dependency results for review/tester prompts.

    ``dep_handoffs`` holds ``HandoffSummary`` objects or ``(bead_id, HandoffSummary)`` pairs.
    ``criteria_state`` is the ``(unresolved, resolved)`` tuple from
    ``dependency_criteria_state``; when given, review prompts get an accounting block.
    """
    if agent_type not in {"review", "tester"}:
        return ""
    dep_handoffs = list(dep_handoffs)
    lines: list[str] = []
    if agent_type == "review":
        fields = [("design_decisions", "Design decisions")]
    else:
        fields = [
            ("test_coverage_notes", "Test coverage notes"),
            ("known_limitations", "Known limitations"),
        ]
    plain = [h[1] if isinstance(h, tuple) else h for h in dep_handoffs]
    for attr, label in fields:
        values = [getattr(h, attr) for h in plain if getattr(h, attr)]
        if values:
            lines.append(f"{label} from dependencies:")
            for val in values:
                lines.append(f"  {val}")
    lines.extend(_render_dep_assumptions(agent_type, dep_handoffs))
    if agent_type == "review" and criteria_state is not None:
        lines.extend(_render_criteria_accounting(dep_handoffs, criteria_state))
    if not lines:
        return ""
    return "Developer handoff context:\n" + "\n".join(lines) + "\n\n"


def render_linked_documents(
    bead: Bead, workspace_root: Path, main_root: Path | None = None
) -> str:
    """Render the 'Linked documents' block; empty for recovery beads or no linked_docs."""
    if not bead.linked_docs or bead.agent_type == "recovery" or bead.bead_type == "recovery":
        return ""
    from .doc_refs import resolve_entry
    from .paths import main_checkout_root

    workspace_root = Path(workspace_root)
    if main_root is None:
        main_root = main_checkout_root(workspace_root)
    lines: list[str] = []
    for entry in bead.linked_docs:
        resolved = resolve_entry(entry, workspace_root, main_root) if isinstance(entry, str) else None
        if resolved is None:
            lines.append(f"- {entry}")
        elif resolved.source == "missing":
            lines.append(f"- {entry}  (not found)")
        else:
            line = f"- {resolved.id}  {resolved.title} [{resolved.status}] \u2192 {resolved.path}"
            if resolved.source == "main":
                line += "  (from main checkout)"
            lines.append(line)
    return "Linked documents:\n" + "\n".join(lines) + "\n\n"


_LINKED_ADR_TEXT_LIMIT = 3

LOOKUP_INSTRUCTIONS = (
    "Looking things up: `$TAKT_CMD spec show <id>` / `$TAKT_CMD adr show <id>` read the copy in your worktree;\n"
    "`$TAKT_CMD spec search \"<query>\"` / `$TAKT_CMD adr search \"<query>\"` search the main checkout's index."
)


def _is_recovery(bead: Bead) -> bool:
    return bead.agent_type == "recovery" or bead.bead_type == "recovery"


def render_linked_adr_text(
    bead: Bead, workspace_root: Path, main_root: Path | None = None
) -> str:
    """Render bodies of linked ADRs that are approved on main (max 3); empty if none."""
    if not bead.linked_docs or _is_recovery(bead):
        return ""
    from .doc_refs import resolve_entry
    from .documents.registry import get_store
    from .paths import main_checkout_root

    workspace_root = Path(workspace_root)
    try:
        if main_root is None:
            main_root = main_checkout_root(workspace_root)
        store = get_store(main_root, "adr")
    except (LookupError, OSError):
        return ""
    sections: list[str] = []
    listed: list[str] = []
    seen: set[str] = set()
    for entry in bead.linked_docs:
        if not isinstance(entry, str):
            continue
        try:
            resolved = resolve_entry(entry, workspace_root, main_root)
            if resolved is None or resolved.ref.kind != "adr" or resolved.source == "missing":
                continue
            doc = store.resolve(resolved.id)
        except (LookupError, OSError):
            continue
        if doc is None or doc.status != "approved" or doc.id in seen:
            continue
        seen.add(doc.id)
        title = str(doc.frontmatter.get("title") or "").strip()
        if len(sections) < _LINKED_ADR_TEXT_LIMIT:
            sections.append(f"### {doc.id} \u2014 {title}\n{(doc.body or '').strip()}")
        else:
            listed.append(f"- {doc.id} \u2014 {title}")
    if not sections:
        return ""
    out = "Linked ADRs (approved, binding):\n\n" + "\n\n".join(sections) + "\n\n"
    if listed:
        out += (
            "Further linked ADRs (read with $TAKT_CMD adr show <id>):\n"
            + "\n".join(listed)
            + "\n\n"
        )
    return out


def render_adr_index_block(bead: Bead, main_root: Path | None, workspace_root: Path) -> str:
    if _is_recovery(bead):
        return ""
    from .paths import main_checkout_root

    try:
        if main_root is None:
            main_root = main_checkout_root(Path(workspace_root))
        index = render_approved_adr_index(main_root)
    except (LookupError, OSError):
        return ""
    return index + "\n\n" if index else ""


def build_worker_prompt(
    bead: Bead,
    context_paths: list[Path],
    root: Path,
    dep_handoffs: list[HandoffSummary | tuple[str, HandoffSummary]] | None = None,
    *,
    criteria_state: tuple[list[dict], list[dict]] | None = None,
    workspace_root: Path | None = None,
    main_root: Path | None = None,
    templates_dir: str | None = None,
    agent_types: list[str] | None = None,
    common_config: CommonConfig | None = None,
) -> str:
    guardrail_path, guardrail_text = load_guardrail_template(
        bead.agent_type, root=root, templates_dir=templates_dir, agent_types=agent_types,
        common_config=common_config,
    )
    linked_docs_block = render_linked_documents(
        bead, workspace_root if workspace_root is not None else root, main_root
    )
    ws_root = workspace_root if workspace_root is not None else root
    linked_adr_block = render_linked_adr_text(bead, ws_root, main_root)
    adr_index_block = render_adr_index_block(bead, main_root, ws_root)
    lookup_block = "" if _is_recovery(bead) else LOOKUP_INSTRUCTIONS + "\n\n"
    output_requirements = render_agent_output_requirements(bead.agent_type)
    dep_context = render_dep_handoff_context(
        bead.agent_type, dep_handoffs or [], criteria_state=criteria_state
    )
    criteria_block = (
        "Acceptance criteria (0-based index):\n"
        + "".join(f"[{i}] {c}\n" for i, c in enumerate(bead.acceptance_criteria))
        + "\n"
        if bead.acceptance_criteria
        else ""
    )
    payload = {
        "bead_id": bead.bead_id,
        "feature_root_id": bead.feature_root_id,
        "title": bead.title,
        "agent_type": bead.agent_type,
        "description": bead.description,
        "status": bead.status,
        "acceptance_criteria": bead.acceptance_criteria,
        "dependencies": bead.dependencies,
        "linked_docs": bead.linked_docs,
        "execution_branch_name": bead.execution_branch_name,
        "execution_worktree_path": bead.execution_worktree_path,
        "expected_files": bead.expected_files,
        "expected_globs": bead.expected_globs,
        "touched_files": bead.touched_files,
        "changed_files": bead.changed_files,
        "conflict_risks": bead.conflict_risks,
        "handoff_summary": bead.handoff_summary.__dict__,
        "execution_history": [
            {
                "timestamp": e.timestamp,
                "event": e.event,
                "agent_type": e.agent_type,
                "summary": e.summary,
                "details": e.details,
            }
            for e in bead.execution_history[-_EXECUTION_HISTORY_PROMPT_CAP:]
        ],
    }
    return (
        f"You are the {bead.agent_type} agent for a multi-agent orchestration system.\n"
        "Your role-specific guardrails come from a required local template. "
        "Follow them exactly. If the bead requires work outside that scope, return a blocked result with block_reason and next_agent.\n\n"
        + (
            "IMPORTANT: Do not run any test suite or test runner. "
            "Test execution is exclusively the tester agent's responsibility. "
            "At most, verify your changes do not break the build (e.g. syntax check or compile step). "
            "Do not run tests as a validation step.\n\n"
            if bead.agent_type == "developer" else ""
        )
        + "Agent guardrails:\n"
        f"Template: {guardrail_path}\n"
        f"{guardrail_text}\n\n"
        "Execution context:\n"
        "You are running inside a shared feature worktree. Sibling sub-beads may also run in this same feature tree, "
        "but only when dependencies and file-scope claims allow it. Stay within this bead's scope.\n\n"
        f"{output_requirements}"
        + dep_context
        + criteria_block
        + linked_docs_block
        + linked_adr_block
        + adr_index_block
        + lookup_block
        + "Assigned bead:\n"
        f"{json.dumps(payload, indent=2)}\n\n"
        "Available repository context files:\n"
        f"{render_context_snippets(context_paths, root)}\n\n"
        "CRITICAL: Your final message MUST be a JSON object matching the required output schema. "
        "Do not end with a conversational summary or status update — the orchestrator parses your "
        "last message as JSON and will fail if it is not valid JSON. "
        "Always include a concise summary, structured handoff fields, actual touched files, "
        "updated scope if it changed, conflict risks for downstream agents, and any newly discovered sub-beads."
    )


def build_recovery_prompt(original_bead: Bead, prose_output: str, git_diff: str) -> str:
    """Build a prompt for a recovery agent to produce valid structured output for a failed bead.

    The recovery agent receives the original bead context, the prose output the prior agent
    produced (which could not be parsed), any git diff of changes already applied, and the
    required JSON output schema. Its sole job is to return a conforming JSON object.
    """
    schema_text = json.dumps(AGENT_OUTPUT_SCHEMA, indent=2)
    payload = {
        "bead_id": original_bead.bead_id,
        "feature_root_id": original_bead.feature_root_id,
        "title": original_bead.title,
        "agent_type": original_bead.agent_type,
        "description": original_bead.description,
        "acceptance_criteria": original_bead.acceptance_criteria,
        "dependencies": original_bead.dependencies,
        "expected_files": original_bead.expected_files,
        "expected_globs": original_bead.expected_globs,
        "touched_files": original_bead.touched_files,
        "changed_files": original_bead.changed_files,
    }
    if original_bead.acceptance_criteria:
        indexed_criteria = "\n".join(
            f"[{i}] {criterion}" for i, criterion in enumerate(original_bead.acceptance_criteria)
        )
        criteria_section = (
            "## Original acceptance criteria\n\n"
            f"{indexed_criteria}\n\n"
            "Return a `criteria_status` entry for every criterion above, using its 0-based `index`. "
            "Judge each one from the prior agent's prose output and the git diff. "
            "Use `met` only when the prose or diff evidences it, and put that evidence in `evidence`. "
            "If the prose gives no evidence for a criterion, report it as `unmet` with evidence "
            "'not evidenced in original output'.\n\n"
        )
    else:
        criteria_section = ""
    return (
        "You are a recovery agent for a multi-agent orchestration system.\n"
        "A previous agent completed work on the bead below but its final message could not be "
        "parsed as valid structured JSON. Your sole task is to inspect the prior agent's prose "
        "output and the git diff of changes already applied, then emit a single valid JSON object "
        "conforming exactly to the required output schema.\n\n"
        "## Bead context\n\n"
        f"**Title**: {original_bead.title}\n\n"
        f"**Description**: {original_bead.description}\n\n"
        f"**Bead JSON**:\n```json\n{json.dumps(payload, indent=2)}\n```\n\n"
        f"{criteria_section}"
        "## Prior agent prose output\n\n"
        f"{prose_output}\n\n"
        "## Git diff of changes applied\n\n"
        f"```diff\n{git_diff}\n```\n\n"
        "## Required output schema\n\n"
        f"```json\n{schema_text}\n```\n\n"
        "CRITICAL: Your response MUST be a single valid JSON object and nothing else. "
        "Do not include any explanation, markdown formatting, or text outside the JSON object. "
        "Your entire response must be directly parseable as JSON matching the schema above. "
        "Populate `touched_files` and `changed_files` from the git diff above. "
        "If the prior agent's prose output mentions unrelated problems it noticed but did not fix, "
        "copy them into `discovered_issues` (title, description, agent_type, expected_files); otherwise use []. "
        "Set `outcome` to `completed`, `verdict` to `approved`, and `requires_followup` to `false` "
        "unless the prior agent's prose output clearly indicates otherwise. "
        "Populate `assumptions` with any assumptions the prior agent stated in its prose output; "
        "each entry must have a `statement`, a `rationale`, and a `scope` of `local` or `structural`. "
        "Use `structural` when unsure. If the prior agent stated no assumptions, return `assumptions` as an empty list `[]`."
    )


def build_planner_prompt(spec_text: str, *, root: Path | None = None, spec_id: str | None = None) -> str:
    adr_section = ""
    if root is not None:
        from .paths import main_checkout_root

        try:
            index = render_approved_adr_index(main_checkout_root(Path(root)))
        except (LookupError, OSError):
            index = ""
        if index:
            adr_section = (
                index
                + "\n\nFor each bead, add `adr:<id>` to `linked_docs` for every approved ADR "
                "that constrains that bead's work, and never plan work that contradicts an approved ADR "
                "unless the spec explicitly says it supersedes it. "
                "Use `spec:<id>` references, not file paths, for specs and ADRs.\n\n"
            )
    spec_ref_section = ""
    if spec_id:
        spec_ref_section = f"The spec being planned is referenced as `spec:{spec_id}`.\n\n"
    return (
        "Read the feature specification below and propose an orchestration plan. "
        "Return JSON with keys epic_title, epic_description, linked_docs, and feature. "
        "The feature value must be one top-level non-runnable feature container bead representing the shared execution root for this spec. "
        "Concrete implementation, testing, documentation, and review work must be expressed under feature.children rather than as sibling top-level beads. "
        "Keep developer implementation beads as small as practical: each developer bead should cover one focused change and fit within roughly 10 minutes of implementation work. "
        "Split broader logical units into smaller dependent developer beads instead of assigning one bead to absorb multiple distinct changes. "
        "If a change is likely to touch more than 2-3 functions, span multiple subsystems, or mix unrelated refactors with feature work, break it into smaller dependent beads with explicit ordering. "
        "Always create exactly one shared tester bead, one shared documentation bead, and one shared review bead as children of the feature bead \u2014 never omit any of these three types. "
        "Do not create per-developer tester, documentation, or review children. "
        "The shared tester and documentation beads must depend on all developer beads in the feature tree. "
        "The shared review bead must depend on all developer beads plus the shared tester and documentation beads. "
        "Every bead in the tree must include title, agent_type, description, acceptance_criteria, dependencies, linked_docs, "
        "expected_files, expected_globs, and children. Dependencies may reference other bead titles anywhere in the same feature tree. "
        "Infer file scope when the spec gives enough signal; otherwise return empty arrays.\n\n"
        "Two single-bead fix types exist — corrective and defect — and they are distinct; do not conflate them. "
        "A corrective bead is scheduler-created: it always has a parent bead and exists to retry transient failures of that parent's work. "
        "Operators never file correctives; the scheduler creates them automatically when a bead fails with a transient error. "
        "A defect bead is operator-filed (or, rarely, planner-emitted for a known post-merge regression): "
        "it is standalone with no parent bead and exists to fix a bug discovered after the originating feature has already merged to main. "
        "Do not emit defect beads when planning new features. "
        "Defects are reactive post-merge fixes, not predictive feature work; "
        "if you notice a potential bug in the spec being planned, document it in the bead description or linked_docs but do not include a defect bead in the feature plan.\n\n"
        f"{adr_section}{spec_ref_section}{spec_text}"
    )
