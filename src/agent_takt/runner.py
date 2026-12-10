from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from .config import BackendConfig, OrchestratorConfig, default_config
from .paths import find_project_root, main_checkout_root
from .models import AgentRunResult, Bead, HandoffSummary, PlanChild, PlanProposal
from .prompts import build_planner_prompt, build_worker_prompt
from .traces import ROLE_MAIN, ROLE_PLANNER, ROLE_STRUCTURED_OUTPUT_RETRY, TraceSession, attach_trace_sessions


logger = logging.getLogger(__name__)

NO_STRUCTURED_OUTPUT_SENTINEL = "claude -p produced no structured output"

_MARKDOWN_CODE_FENCE = re.compile(r'^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$', re.DOTALL)
_EMBEDDED_CODE_FENCE = re.compile(r'```(?:json)?\s*\n(.*?)\n?\s*```', re.DOTALL)
_EMBEDDED_JSON_OBJECT = re.compile(r'\{[\s\S]*\}')


_find_project_root = find_project_root
_main_checkout_root = main_checkout_root


def _resolve_takt_argv(workspace_root: Path) -> list[str]:
    """Resolve the takt invocation as an argv list.

    Self-hosting projects (``pyproject.toml`` mentions ``agent-takt``) always use
    ``uv run --directory <workspace_root> takt`` to guarantee the project-pinned
    version is used.  Non-self-hosting projects prefer the global ``takt`` binary
    on PATH, falling back to the same uv-run form when no global binary is found.
    """
    uv_form = ["uv", "run", "--directory", str(workspace_root), "takt"]
    pyproject = workspace_root / "pyproject.toml"
    if pyproject.exists() and "agent-takt" in pyproject.read_text(encoding="utf-8"):
        return uv_form
    takt_bin = shutil.which("takt")
    if takt_bin:
        return [takt_bin]
    return uv_form


def _resolve_takt_cmd(workspace_root: Path) -> str:
    """Return the resolved takt invocation as a (possibly multi-word) string."""
    argv = _resolve_takt_argv(workspace_root)
    return argv[0] if len(argv) == 1 else " ".join(argv)


def _takt_cmd_shim(workspace_root: Path) -> str:
    """Return the absolute path of an executable shim that runs takt.

    ``TAKT_CMD`` is expanded unquoted by agents' shells; zsh does not word-split
    unquoted expansions, so it must be a single token.  The shim is
    content-addressed (idempotent, safe under concurrent workers) and lives in
    the system temp dir so it never pollutes the git worktree.  Falls back to
    the plain command string if the shim cannot be written.
    """
    argv = _resolve_takt_argv(workspace_root)
    body = "#!/bin/sh\nexec " + " ".join(shlex.quote(a) for a in argv) + ' "$@"\n'
    try:
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
        shim_dir = Path(tempfile.gettempdir()) / f"takt-shims-{os.getuid() if hasattr(os, 'getuid') else 0}"
        shim_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        shim = shim_dir / f"takt-{digest}"
        if not shim.exists():
            tmp = shim_dir / f".{shim.name}.{uuid.uuid4().hex}"
            tmp.write_text(body, encoding="utf-8")
            tmp.chmod(0o755)
            os.replace(tmp, shim)
        return str(shim)
    except OSError:
        logger.warning("could not write takt shim; falling back to inline command", exc_info=True)
        return _resolve_takt_cmd(workspace_root)


def _strip_code_fence(text: str) -> str:
    """Strip a single markdown code fence (```json ... ```) if present."""
    m = _MARKDOWN_CODE_FENCE.match(text.strip())
    return m.group(1) if m else text


def _extract_json_from_text(text: str) -> dict | None:
    """Try multiple strategies to extract a JSON object from text.

    Strategies tried in order:
    1. Direct JSON parse of the full text.
    2. Strip outer code fence then parse.
    3. Find an embedded ```json ... ``` block then parse its contents.
    4. Find the outermost ``{...}`` substring and parse it.

    Returns the parsed dict on the first strategy that succeeds, or None.
    """
    text = text.strip()
    # Strategy 1: direct parse
    logger.debug("_extract_json_from_text: strategy 1 (direct parse), text_len=%d", len(text))
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            logger.debug("_extract_json_from_text: strategy 1 succeeded")
            return obj
        logger.debug("_extract_json_from_text: strategy 1 parsed but got %s, not dict", type(obj).__name__)
    except json.JSONDecodeError as exc:
        logger.debug("_extract_json_from_text: strategy 1 failed: %s", exc)
    # Strategy 2: strip outer code fence
    stripped = _strip_code_fence(text)
    if stripped != text:
        logger.debug("_extract_json_from_text: strategy 2 (outer code fence stripped), stripped_len=%d", len(stripped))
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                logger.debug("_extract_json_from_text: strategy 2 succeeded")
                return obj
            logger.debug("_extract_json_from_text: strategy 2 parsed but got %s, not dict", type(obj).__name__)
        except json.JSONDecodeError as exc:
            logger.debug("_extract_json_from_text: strategy 2 failed: %s", exc)
    else:
        logger.debug("_extract_json_from_text: strategy 2 skipped (no outer code fence detected)")
    # Strategy 3: find embedded code fence
    logger.debug("_extract_json_from_text: strategy 3 (embedded code fence search)")
    found_fences = 0
    for m in _EMBEDDED_CODE_FENCE.finditer(text):
        found_fences += 1
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                logger.debug("_extract_json_from_text: strategy 3 succeeded on fence #%d", found_fences)
                return obj
            logger.debug("_extract_json_from_text: strategy 3 fence #%d parsed but got %s, not dict", found_fences, type(obj).__name__)
        except json.JSONDecodeError as exc:
            logger.debug("_extract_json_from_text: strategy 3 fence #%d failed: %s", found_fences, exc)
            continue
    if found_fences == 0:
        logger.debug("_extract_json_from_text: strategy 3 found no embedded code fences")
    # Strategy 4: find outermost {...} substring
    logger.debug("_extract_json_from_text: strategy 4 (outermost {…} substring search)")
    m = _EMBEDDED_JSON_OBJECT.search(text)
    if m:
        logger.debug("_extract_json_from_text: strategy 4 found match at pos=%d len=%d", m.start(), len(m.group(0)))
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                logger.debug("_extract_json_from_text: strategy 4 succeeded")
                return obj
            logger.debug("_extract_json_from_text: strategy 4 parsed but got %s, not dict", type(obj).__name__)
        except json.JSONDecodeError as exc:
            logger.debug("_extract_json_from_text: strategy 4 failed: %s", exc)
    else:
        logger.debug("_extract_json_from_text: strategy 4 found no {…} match")
    logger.debug("_extract_json_from_text: all strategies exhausted, returning None")
    return None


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
        "outcome",
        "summary",
        "completed",
        "remaining",
        "risks",
        "verdict",
        "findings_count",
        "requires_followup",
        "expected_files",
        "expected_globs",
        "touched_files",
        "changed_files",
        "updated_docs",
        "next_action",
        "next_agent",
        "block_reason",
        "conflict_risks",
        "design_decisions",
        "test_coverage_notes",
        "known_limitations",
        "assumptions",
        "criteria_status",
        "discovered_issues",
        "new_beads",
    ],
}

INVESTIGATOR_OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "outcome": {"type": "string", "enum": ["completed", "blocked"]},
        "summary": {"type": "string"},
        "findings": {"type": "string"},
        "recommendations": {"type": "string"},
        "risk_areas": {"type": "string"},
        "report_path": {"type": "string"},
        "block_reason": {"type": "string"},
    },
    "required": ["outcome", "summary", "findings", "recommendations", "risk_areas", "report_path", "block_reason"],
}

PLANNER_OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "epic_title": {"type": "string"},
        "epic_description": {"type": "string"},
        "linked_docs": {"type": "array", "items": {"type": "string"}},
        "feature": {"$ref": "#/$defs/plan_child"},
    },
    "$defs": {
        "plan_child": {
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
                "children": {"type": "array", "items": {"$ref": "#/$defs/plan_child"}},
            },
            "required": ["title", "agent_type", "description", "acceptance_criteria", "dependencies", "linked_docs", "expected_files", "expected_globs", "children"],
        }
    },
    "required": ["epic_title", "epic_description", "linked_docs", "feature"],
}


def _worker_schema_for(agent_type: str) -> dict:
    """Return the appropriate output schema for the given agent type."""
    if agent_type == "investigator":
        return INVESTIGATOR_OUTPUT_SCHEMA
    return AGENT_OUTPUT_SCHEMA


def _payload_to_run_result(payload: dict, agent_type: str) -> AgentRunResult:
    """Convert a raw schema-validated payload to AgentRunResult.

    Investigator payloads have a different field set from the standard worker
    schema, so they are mapped explicitly rather than splatted directly.
    """
    if agent_type == "investigator":
        return AgentRunResult(
            outcome=payload.get("outcome", "completed"),
            summary=payload.get("summary", ""),
            findings=payload.get("findings", ""),
            recommendations=payload.get("recommendations", ""),
            risk_areas=payload.get("risk_areas", ""),
            report_path=payload.get("report_path", ""),
            block_reason=payload.get("block_reason", ""),
        )
    # Assumptions are passed through raw; normalisation happens at finalize.
    return AgentRunResult(
        **{
            **payload,
            "assumptions": payload.get("assumptions", []),
            "criteria_status": payload.get("criteria_status", []),
            "discovered_issues": payload.get("discovered_issues", []),
        }
    )


def _normalize_strict_json_schema(schema: dict) -> dict:
    """Fill `required` arrays recursively for providers that require strict object schemas.

    Some structured-output backends reject object schemas unless every declared property
    also appears in `required`. Normalizing at call time keeps execution resilient even if
    a schema constant later drifts out of sync.
    """
    if not isinstance(schema, dict):
        return schema

    normalized: dict = {}
    for key, value in schema.items():
        if isinstance(value, dict):
            normalized[key] = _normalize_strict_json_schema(value)
        elif isinstance(value, list):
            normalized[key] = [
                _normalize_strict_json_schema(item) if isinstance(item, dict) else item
                for item in value
            ]
        else:
            normalized[key] = value

    properties = normalized.get("properties")
    if isinstance(properties, dict):
        normalized["required"] = list(properties.keys())

    return normalized


SessionStartCallback = Callable[[TraceSession], None]
"""Called with the TraceSession (``role``, ``session_id``) just before a claude subprocess starts."""


# Benign informational stderr lines printed by `claude -p` on every run. Lines
# starting with any of these prefixes are not failure causes. Keep this short.
BENIGN_CLAUDE_STDERR_PREFIXES: tuple[str, ...] = (
    "Warning: claude.ai MCP servers blocked by enterprise policy",
)


def _claude_failure_message(returncode: int, stderr: str, stdout: str) -> str:
    """Build the error message for a non-zero `claude -p` exit.

    Drops benign stderr lines; if nothing remains, derives the message from
    stdout (JSON ``result``/``error`` field when parseable, else raw stdout),
    then falls back to a generic message. The exit code is always included.
    """
    kept = [
        line for line in (stderr or "").splitlines()
        if line.strip() and not line.strip().startswith(BENIGN_CLAUDE_STDERR_PREFIXES)
    ]
    detail = "\n".join(kept).strip()
    if not detail:
        out = (stdout or "").strip()
        if out:
            detail = out
            try:
                parsed = json.loads(out)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                for key in ("result", "error"):
                    value = parsed.get(key)
                    if isinstance(value, str) and value.strip():
                        detail = value.strip()
                        break
    if not detail:
        return f"claude -p failed (exit code {returncode})"
    return f"claude -p failed (exit code {returncode}): {detail}"


def _notify_session_start(callback: SessionStartCallback | None, session: TraceSession) -> None:
    """Invoke *callback* if set; never let a failing callback affect the run."""
    if callback is None:
        return
    try:
        callback(session)
    except Exception:
        logger.warning("on_session_start callback failed", exc_info=True)


class AgentRunner(ABC):
    config: OrchestratorConfig
    backend: BackendConfig

    @property
    @abstractmethod
    def backend_name(self) -> str: ...

    @abstractmethod
    def run_bead(
        self,
        bead: Bead,
        *,
        workdir: Path,
        context_paths: list[Path],
        execution_env: dict[str, str] | None = None,
        dep_handoffs: list[HandoffSummary | tuple[str, HandoffSummary]] | None = None,
        criteria_state: tuple[list[dict], list[dict]] | None = None,
        on_session_start: SessionStartCallback | None = None,
    ) -> AgentRunResult: ...

    @abstractmethod
    def propose_plan(
        self, spec_text: str, *, root: Path | None = None, spec_id: str | None = None
    ) -> PlanProposal: ...


class CodexAgentRunner(AgentRunner):
    @property
    def backend_name(self) -> str:
        return "codex"

    def __init__(
        self,
        config: OrchestratorConfig | None = None,
        backend: BackendConfig | None = None,
    ) -> None:
        if config is None:
            config = default_config()
        self.config = config
        self.backend = backend if backend is not None else config.backend("codex")

    def _model_selection(
        self, agent_type: str, bead_model: str | None = None,
    ) -> tuple[str | None, tuple[str, ...]]:
        """Return the requested model and any model arguments Takt needs to add."""
        explicit_model = None
        flags = iter(self.backend.flags)
        for flag in flags:
            if flag == "--":
                break
            if flag in ("--model", "-m"):
                explicit_model = next(flags, None)
            elif flag.startswith("--model="):
                explicit_model = flag.removeprefix("--model=")
            elif flag.startswith("-m"):
                explicit_model = flag.removeprefix("-m").removeprefix("=")
        if explicit_model is not None:
            return explicit_model, ()

        model = bead_model or self.backend.model_by_agent.get(agent_type) or self.backend.model_default
        return (model, ("--model", model)) if model else (None, ())

    def _exec_json(
        self,
        prompt: str,
        *,
        schema: dict,
        workdir: Path,
        execution_env: dict[str, str] | None = None,
        model_args: tuple[str, ...] = (),
    ) -> dict:
        schema = _normalize_strict_json_schema(schema)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as schema_file:
            json.dump(schema, schema_file)
            schema_path = Path(schema_file.name)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as output_file:
            output_path = Path(output_file.name)
        cmd = [
            self.backend.binary,
            "exec",
            *self.backend.flags,
            *model_args,
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(output_path),
            "-C",
            str(workdir),
            "-",
        ]
        try:
            env = os.environ.copy()
            env.pop("VIRTUAL_ENV", None)
            if execution_env:
                env.update(execution_env)
            timeout = self.backend.timeout_seconds
            try:
                proc = subprocess.run(cmd, input=prompt, text=True, capture_output=True, check=False, env=env, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"Agent timed out after {timeout} seconds")
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "codex exec failed")
            return json.loads(output_path.read_text(encoding="utf-8"))
        finally:
            schema_path.unlink(missing_ok=True)
            output_path.unlink(missing_ok=True)

    def run_bead(
        self,
        bead: Bead,
        *,
        workdir: Path,
        context_paths: list[Path],
        execution_env: dict[str, str] | None = None,
        dep_handoffs: list[HandoffSummary | tuple[str, HandoffSummary]] | None = None,
        criteria_state: tuple[list[dict], list[dict]] | None = None,
        on_session_start: SessionStartCallback | None = None,
    ) -> AgentRunResult:
        # Codex has no trace sessions; on_session_start is accepted and never invoked.
        workspace_root = _find_project_root(workdir)
        memory_env: dict[str, str] = {
            "TAKT_CMD": _takt_cmd_shim(workspace_root),
            "AGENT_MEMORY_DB": str(_main_checkout_root(workdir) / ".takt" / "memory" / "memory.db"),
            "AGENT_TAKT_FEATURE_ROOT_ID": bead.feature_root_id or "global",
        }
        if execution_env:
            memory_env.update(execution_env)
        execution_env = memory_env

        prompt = build_worker_prompt(
            bead, context_paths, workdir, dep_handoffs=dep_handoffs, criteria_state=criteria_state,
            workspace_root=workdir, main_root=_main_checkout_root(workdir),
            templates_dir=self.config.templates_dir, agent_types=self.config.agent_types,
            common_config=self.config.common,
        )
        prompt_chars = len(prompt)
        prompt_lines = prompt.count("\n") + 1

        bead_model = bead.metadata.get("model_override") if bead.metadata else None
        model_requested, model_args = self._model_selection(bead.agent_type, bead_model)
        start = time.monotonic()
        payload = self._exec_json(
            prompt,
            schema=_worker_schema_for(bead.agent_type),
            workdir=workdir,
            execution_env=execution_env,
            model_args=model_args,
        )
        duration_ms = int((time.monotonic() - start) * 1000)

        result = _payload_to_run_result(payload, bead.agent_type)
        result.telemetry = {
            "model_requested": model_requested,
            "model": None,  # The structured Codex response has no provider model field.
            "duration_ms": duration_ms,
            "prompt_chars": prompt_chars,
            "prompt_lines": prompt_lines,
            "source": "measured",
            "prompt_text": prompt,
            "response_text": json.dumps(payload),
        }
        return result

    def propose_plan(
        self, spec_text: str, *, root: Path | None = None, spec_id: str | None = None
    ) -> PlanProposal:
        _, model_args = self._model_selection("planner")
        payload = self._exec_json(
            build_planner_prompt(spec_text, root=root, spec_id=spec_id),
            schema=PLANNER_OUTPUT_SCHEMA,
            workdir=Path.cwd(),
            model_args=model_args,
        )
        return PlanProposal(
            epic_title=payload["epic_title"],
            epic_description=payload["epic_description"],
            linked_docs=payload["linked_docs"],
            feature=self._parse_plan_child(payload["feature"]),
        )

    def _parse_plan_child(self, payload: dict) -> PlanChild:
        child_data = dict(payload)
        child_data["children"] = [self._parse_plan_child(item) for item in payload.get("children", [])]
        return PlanChild(**child_data)


def _add_numeric(target: dict, source: dict, key: str) -> None:
    """Add *source[key]* into *target[key]*, treating None/missing as 0."""
    src_val = source.get(key)
    if src_val is None:
        return
    tgt_val = target.get(key)
    target[key] = (tgt_val or 0) + src_val


def _models_from_usage(model_usage: object) -> dict[str, dict]:
    """Normalise Claude's ``modelUsage`` into ``{model: {cost_usd, input_tokens, output_tokens}}``."""
    models: dict[str, dict] = {}
    if not isinstance(model_usage, dict):
        return models
    for model_id, entry in model_usage.items():
        entry = entry if isinstance(entry, dict) else {}
        models[str(model_id)] = {
            "cost_usd": entry.get("costUSD"),
            "input_tokens": entry.get("inputTokens"),
            "output_tokens": entry.get("outputTokens"),
        }
    return models


def primary_model(models: dict[str, dict], fallback: str | None = None) -> str | None:
    """Pick the model with the highest cost_usd (ties: highest output_tokens), else *fallback*."""
    if not models:
        return fallback
    def _key(item: tuple[str, dict]) -> tuple[float, float]:
        return (item[1].get("cost_usd") or 0, item[1].get("output_tokens") or 0)
    return max(models.items(), key=_key)[0]


class ClaudeCodeAgentRunner(AgentRunner):
    @property
    def backend_name(self) -> str:
        return "claude"

    def __init__(
        self,
        config: OrchestratorConfig | None = None,
        backend: BackendConfig | None = None,
    ) -> None:
        if config is None:
            config = default_config()
        self.config = config
        self.backend = backend if backend is not None else config.backend("claude")

    def _exec_json(
        self,
        prompt: str,
        *,
        schema: dict,
        workdir: Path,
        execution_env: dict[str, str] | None = None,
        agent_type: str | None = None,
    ) -> dict:
        payload, _response = self._exec_json_with_response(
            prompt, schema=schema, workdir=workdir,
            execution_env=execution_env, agent_type=agent_type,
        )
        return payload

    @staticmethod
    def _start_trace_session(sessions: list[TraceSession], role: str) -> tuple[TraceSession, str]:
        """Create a TraceSession with a fresh uuid4, append it to *sessions*."""
        session = TraceSession(
            backend="claude",
            session_id=str(uuid.uuid4()),
            role=role,
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        sessions.append(session)
        return session, session.session_id  # type: ignore[return-value]

    @staticmethod
    def _finish_trace_session(session: TraceSession) -> None:
        session.finished_at = datetime.now(timezone.utc).isoformat()

    def _exec_json_with_response(
        self,
        prompt: str,
        *,
        schema: dict,
        workdir: Path,
        execution_env: dict[str, str] | None = None,
        agent_type: str | None = None,
        model: str | None = ...,
        sessions: list[TraceSession] | None = None,
        on_session_start: SessionStartCallback | None = None,
    ) -> tuple[dict, dict]:
        """Run claude -p; on any raise, attach all sessions started to the exception.

        *sessions* is a caller-owned list (never runner state) that collects the
        TraceSession of every claude invocation made during this call.
        """
        if sessions is None:
            sessions = []
        try:
            return self._exec_json_with_response_impl(
                prompt, schema=schema, workdir=workdir, execution_env=execution_env,
                agent_type=agent_type, model=model, sessions=sessions,
                on_session_start=on_session_start,
            )
        except Exception as exc:
            attach_trace_sessions(exc, sessions)
            raise

    def _exec_json_with_response_impl(
        self,
        prompt: str,
        *,
        schema: dict,
        workdir: Path,
        execution_env: dict[str, str] | None,
        agent_type: str | None,
        model: str | None,
        sessions: list[TraceSession],
        on_session_start: SessionStartCallback | None = None,
    ) -> tuple[dict, dict]:
        """Run claude -p and return (structured_payload, raw_response_dict).

        When *model* is explicitly passed (including None), it takes precedence
        over the config-based resolution.  The default sentinel ``...`` means
        "resolve from config".
        """
        schema = _normalize_strict_json_schema(schema)
        # Recovery agents must not call tools — they only read supplied context and emit JSON.
        if agent_type == "recovery":
            tools = []
        else:
            tools = self.config.allowed_tools_for("claude", agent_type or "developer")
        if model is ...:
            model = self.config.model_for("claude", agent_type or "developer")
        cmd = [
            self.backend.binary,
            "-p",
            *self.backend.flags,
            "--allowedTools", ",".join(tools),
            "--output-format", "json",
            "--json-schema", json.dumps(schema),
        ]
        session, session_id = self._start_trace_session(sessions, ROLE_MAIN)
        _notify_session_start(on_session_start, session)
        cmd.extend(["--session-id", session_id])
        if model is not None:
            cmd.extend(["--model", model])
        env = os.environ.copy()
        env.pop("VIRTUAL_ENV", None)
        if execution_env:
            env.update(execution_env)
        timeout = self.backend.timeout_seconds
        try:
            proc = subprocess.run(
                cmd,
                input=prompt,
                text=True,
                capture_output=True,
                check=False,
                cwd=workdir,
                env=env,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            self._finish_trace_session(session)
            raise RuntimeError(f"Agent timed out after {timeout} seconds")
        self._finish_trace_session(session)
        if proc.returncode != 0:
            raise RuntimeError(_claude_failure_message(proc.returncode, proc.stderr, proc.stdout))
        try:
            response = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"claude -p returned non-JSON output: {exc}") from exc
        # Claude Code --output-format json puts schema-validated data in "structured_output"
        structured = response.get("structured_output")
        if structured is not None:
            return structured, response
        # Fallback: try parsing "result" as JSON (e.g. when schema enforcement is skipped)
        result_text = response.get("result", "")
        if result_text:
            extracted = _extract_json_from_text(result_text)
            if extracted is not None:
                return extracted, response
        # Schema enforcement can fail on long agentic runs where the agent produces
        # a conversational summary instead of structured output.  Make a lightweight
        # follow-up call (no tools, single turn) to reformat the result.
        if result_text and not response.get("is_error"):
            retry_result, retry_response = self._retry_structured_output(
                result_text, schema=schema, workdir=workdir, execution_env=execution_env,
                agent_type=agent_type, model=model, sessions=sessions,
                on_session_start=on_session_start,
            )
            if retry_result is not None:
                # Merge retry cost/duration into the main response so telemetry
                # reflects the total spend while keeping the main run's turn
                # count, token usage, and session_id.
                if retry_response is not None:
                    _add_numeric(response, retry_response, "total_cost_usd")
                    _add_numeric(response, retry_response, "duration_api_ms")
                return retry_result, response
        raise RuntimeError(
            f"{NO_STRUCTURED_OUTPUT_SENTINEL}. "
            f"is_error={response.get('is_error')}, "
            f"stop_reason={response.get('stop_reason')}, "
            f"result={result_text[:200]!r}"
        )

    def _retry_structured_output(
        self,
        agent_result_text: str,
        *,
        schema: dict,
        workdir: Path,
        execution_env: dict[str, str] | None = None,
        agent_type: str | None = None,
        model: str | None = ...,
        sessions: list[TraceSession] | None = None,
        on_session_start: SessionStartCallback | None = None,
    ) -> tuple[dict | None, dict | None]:
        """Single-turn, no-tool retry to convert a conversational result to JSON.

        Returns (structured_payload, retry_response_envelope).  Both are None
        when the retry fails.

        When *model* is explicitly passed (including None), it takes precedence
        over the config-based resolution.  The default sentinel ``...`` means
        "resolve from config".
        """
        required_fields = schema.get("required", list(schema.get("properties", {}).keys()))
        fields_hint = (
            f"\nRequired JSON fields: {', '.join(required_fields)}" if required_fields else ""
        )
        retry_prompt = (
            "The agent run below completed successfully but returned a conversational "
            "summary instead of the required JSON schema.  Convert the agent's result "
            "into a JSON object that matches the schema.  Do not perform any tool calls "
            f"or additional work — just reformat the information.{fields_hint}\n\n"
            f"Agent result:\n{agent_result_text}\n"
        )
        if model is ...:
            model = self.config.model_for("claude", agent_type or "developer")
        # The retry is a pure text-reformatting step: no tools, single turn.
        # Pass --allowedTools "" (empty string) to disable all tools so Claude
        # cannot invoke tools and is forced to produce the JSON directly.
        cmd = [
            self.backend.binary,
            "-p",
            "--allowedTools", "",
            "--output-format", "json",
            "--json-schema", json.dumps(schema),
            "--max-turns", "1",
        ]
        if sessions is None:
            sessions = []
        session, session_id = self._start_trace_session(sessions, ROLE_STRUCTURED_OUTPUT_RETRY)
        _notify_session_start(on_session_start, session)
        cmd.extend(["--session-id", session_id])
        if model is not None:
            cmd.extend(["--model", model])
        env = os.environ.copy()
        env.pop("VIRTUAL_ENV", None)
        if execution_env:
            env.update(execution_env)
        retry_timeout = self.backend.retry_timeout_seconds
        try:
            proc = subprocess.run(
                cmd, input=retry_prompt, text=True, capture_output=True,
                check=False, cwd=workdir, env=env, timeout=retry_timeout,
            )
        except subprocess.TimeoutExpired:
            self._finish_trace_session(session)
            attach_exc = RuntimeError(f"Agent retry timed out after {retry_timeout} seconds")
            raise attach_trace_sessions(attach_exc, sessions)
        self._finish_trace_session(session)
        if proc.returncode != 0:
            return None, None
        try:
            response = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return None, None
        structured = response.get("structured_output")
        if structured is not None:
            return structured, response
        result_text = response.get("result", "")
        if result_text:
            extracted = _extract_json_from_text(result_text)
            if extracted is not None:
                return extracted, response
        return None, None

    def run_bead(
        self,
        bead: Bead,
        *,
        workdir: Path,
        context_paths: list[Path],
        execution_env: dict[str, str] | None = None,
        dep_handoffs: list[HandoffSummary | tuple[str, HandoffSummary]] | None = None,
        criteria_state: tuple[list[dict], list[dict]] | None = None,
        on_session_start: SessionStartCallback | None = None,
    ) -> AgentRunResult:
        workspace_root = _find_project_root(workdir)
        memory_env: dict[str, str] = {
            "TAKT_CMD": _takt_cmd_shim(workspace_root),
            "AGENT_MEMORY_DB": str(_main_checkout_root(workdir) / ".takt" / "memory" / "memory.db"),
            "AGENT_TAKT_FEATURE_ROOT_ID": bead.feature_root_id or "global",
        }
        if execution_env:
            memory_env.update(execution_env)
        execution_env = memory_env

        prompt = build_worker_prompt(
            bead, context_paths, workdir, dep_handoffs=dep_handoffs, criteria_state=criteria_state,
            workspace_root=workdir, main_root=_main_checkout_root(workdir),
            templates_dir=self.config.templates_dir, agent_types=self.config.agent_types,
            common_config=self.config.common,
        )
        prompt_chars = len(prompt)
        prompt_lines = prompt.count("\n") + 1

        # Resolution order: bead metadata override > config per-agent > config default > none
        bead_model = bead.metadata.get("model_override") if bead.metadata else None
        model_kwarg: dict = {"model": bead_model} if bead_model else {}

        start = time.monotonic()
        sessions: list[TraceSession] = []
        payload, response = self._exec_json_with_response(
            prompt,
            schema=_worker_schema_for(bead.agent_type),
            workdir=workdir,
            execution_env=execution_env,
            agent_type=bead.agent_type,
            sessions=sessions,
            on_session_start=on_session_start,
            **model_kwarg,
        )
        duration_ms = int((time.monotonic() - start) * 1000)

        usage = response.get("usage", {})
        model_requested = bead_model or self.config.model_for("claude", bead.agent_type)
        models = _models_from_usage(response.get("modelUsage"))
        result = _payload_to_run_result(payload, bead.agent_type)
        result.trace_sessions = list(sessions)
        result.telemetry = {
            "model_requested": model_requested,
            "models": models,
            "model": primary_model(models, model_requested),
            "cost_usd": response.get("total_cost_usd"),
            "duration_ms": duration_ms,
            "duration_api_ms": response.get("duration_api_ms"),
            "num_turns": response.get("num_turns"),
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_creation_tokens": usage.get("cache_creation_input_tokens"),
            "cache_read_tokens": usage.get("cache_read_input_tokens"),
            "stop_reason": response.get("stop_reason"),
            "session_id": response.get("session_id"),
            "permission_denials": response.get("permission_denials"),
            "prompt_chars": prompt_chars,
            "prompt_lines": prompt_lines,
            "source": "provider",
            "prompt_text": prompt,
            "response_text": json.dumps(response),
        }
        return result

    def propose_plan(
        self, spec_text: str, *, root: Path | None = None, spec_id: str | None = None
    ) -> PlanProposal:
        sessions: list[TraceSession] = []
        start = time.monotonic()
        try:
            payload, _response = self._exec_json_with_response(
                build_planner_prompt(spec_text, root=root, spec_id=spec_id),
                schema=PLANNER_OUTPUT_SCHEMA,
                workdir=Path.cwd(),
                agent_type="planner",
                sessions=sessions,
            )
        except Exception:
            # Same exception object (type/message unchanged); it already carries
            # trace_sessions, here relabelled with the planner role.
            for session in sessions:
                if session.role == ROLE_MAIN:
                    session.role = ROLE_PLANNER
            raise
        for session in sessions:
            if session.role == ROLE_MAIN:
                session.role = ROLE_PLANNER
        try:
            return PlanProposal(
                epic_title=payload["epic_title"],
                epic_description=payload["epic_description"],
                linked_docs=payload["linked_docs"],
                feature=self._parse_plan_child(payload["feature"]),
                trace_sessions=list(sessions),
                telemetry=self._planner_telemetry(_response, int((time.monotonic() - start) * 1000)),
            )
        except Exception as exc:
            attach_trace_sessions(exc, sessions)
            raise

    def _planner_telemetry(self, response: object, duration_ms: int) -> dict | None:
        """Lightweight planner-run metrics (no prompt/response text) from the Claude envelope."""
        if not isinstance(response, dict):
            return None
        usage = response.get("usage") or {}
        requested = self.config.model_for("claude", "planner")
        models = _models_from_usage(response.get("modelUsage"))
        return {
            "model_requested": requested,
            "models": models,
            "model": primary_model(models, requested),
            "cost_usd": response.get("total_cost_usd"),
            "duration_ms": duration_ms,
            "duration_api_ms": response.get("duration_api_ms"),
            "num_turns": response.get("num_turns"),
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_creation_tokens": usage.get("cache_creation_input_tokens"),
            "cache_read_tokens": usage.get("cache_read_input_tokens"),
            "session_id": response.get("session_id"),
            "source": "provider",
        }

    def _parse_plan_child(self, payload: dict) -> PlanChild:
        child_data = dict(payload)
        child_data["children"] = [self._parse_plan_child(item) for item in payload.get("children", [])]
        return PlanChild(**child_data)
