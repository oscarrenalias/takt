from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..gitutils import GitError, WorktreeManager
from ..models import (
    BEAD_BLOCKED,
    BEAD_DONE,
    BEAD_IN_PROGRESS,
    BEAD_READY,
    ExecutionRecord,
    HandoffSummary,
    Lease,
    MUTATING_AGENTS,
    AgentRunResult,
    Bead,
    SchedulerResult,
    utc_now,
)
from ..config import OrchestratorConfig
from ..paths import main_checkout_root
from ..prompts import load_guardrail_template
from ..runner import AgentRunner
from ..skills import prepare_isolated_execution_root
from ..storage import RepositoryStorage
from .criteria import dependency_criteria_state
from .finalize import BeadFinalizer
from .followups import FollowupManager
from .reporter import SchedulerReporter

logger = logging.getLogger(__name__)


class BeadExecutor:
    """Handles all execution-path logic for a single bead run."""

    def __init__(
        self,
        storage: RepositoryStorage,
        runner: AgentRunner,
        worktrees: WorktreeManager,
        config: OrchestratorConfig,
    ) -> None:
        self.storage = storage
        self.runner = runner
        self.worktrees = worktrees
        self.config = config

        self.lease_timeout_minutes = config.scheduler.lease_timeout_minutes
        self._finalizer = BeadFinalizer(storage, worktrees, config, self)
        self._followups = FollowupManager(storage, config)

    def _session_start_callback(self, bead: Bead, feature_root_id: str | None):
        """Build a callback that announces an agent session via events.jsonl.

        run_id is merged by RepositoryStorage.record_event from the run context.
        Failures are logged and never affect the bead outcome.
        """

        def _on_session_start(session) -> None:
            try:
                self.storage.record_event(
                    "agent_session_started",
                    {
                        "bead_id": bead.bead_id,
                        "agent_type": bead.agent_type,
                        "feature_root_id": feature_root_id,
                        "backend": getattr(self.runner, "backend_name", None) or "claude",
                        "role": session.role,
                        "session_id": session.session_id,
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    },
                )
            except Exception:
                logger.warning(
                    "Failed to record agent_session_started event for %s",
                    bead.bead_id,
                    exc_info=True,
                )

        return _on_session_start

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def process(
        self,
        bead: Bead,
        result: SchedulerResult,
        *,
        reporter: SchedulerReporter | None = None,
    ) -> None:
        workdir = self.storage.root
        runner_workdir = Path(workdir)
        # Shared memory always lives in the main checkout, never a worktree.
        execution_env: dict[str, str] | None = {
            "AGENT_MEMORY_DB": str(main_checkout_root(Path(workdir)) / ".takt" / "memory" / "memory.db")
        }
        feature_root_id = self.storage.feature_root_id_for(bead)
        self._followups._populate_shared_followup_touched_files(bead)
        bead.status = BEAD_IN_PROGRESS
        bead.lease = Lease(
            owner=f"{bead.agent_type}:{bead.bead_id}",
            expires_at=(
                datetime.now(timezone.utc) + timedelta(minutes=self.lease_timeout_minutes)
            ).isoformat(),
        )
        if feature_root_id:
            bead.feature_root_id = feature_root_id
            bead.execution_branch_name = (
                bead.execution_branch_name
                or self.storage.default_execution_branch_name(feature_root_id)
            )
            bead.execution_worktree_path = bead.execution_worktree_path or str(
                self.storage.worktrees_dir / feature_root_id
            )
        if reporter:
            reporter.bead_started(bead)
        if feature_root_id:
            branch_name = (
                bead.execution_branch_name
                or self.storage.default_execution_branch_name(feature_root_id)
            )
            try:
                worktree_path = self.worktrees.ensure_worktree(feature_root_id, branch_name)
            except GitError as exc:
                bead.status = BEAD_BLOCKED
                bead.lease = None
                bead.block_reason = str(exc)
                self.storage.update_bead(bead, event="blocked", summary=str(exc))
                result.blocked.append(bead.bead_id)
                if reporter:
                    reporter.bead_blocked(bead, str(exc))
                return
            bead.branch_name = branch_name
            bead.execution_branch_name = branch_name
            bead.execution_worktree_path = str(worktree_path)
            if bead.agent_type in MUTATING_AGENTS:
                bead.worktree_path = str(worktree_path)
            feature_root = self.storage.feature_root_bead_for(bead)
            if feature_root is not None and feature_root.bead_id != bead.bead_id:
                feature_root.execution_branch_name = branch_name
                feature_root.execution_worktree_path = str(worktree_path)
                self.storage.save_bead(feature_root)
            workdir = worktree_path
            runner_workdir = Path(worktree_path)
            if reporter:
                reporter.worktree_ready(bead, branch_name, worktree_path)
        elif bead.agent_type in MUTATING_AGENTS:
            bead.status = BEAD_BLOCKED
            bead.lease = None
            bead.block_reason = "Mutating bead has no feature_root_id"
            self.storage.update_bead(bead, event="blocked", summary=bead.block_reason)
            result.blocked.append(bead.bead_id)
            if reporter:
                reporter.bead_blocked(bead, bead.block_reason)
            return
        try:
            exec_root, skill_metadata = prepare_isolated_execution_root(
                orchestrator_state_dir=self.storage.state_dir,
                catalog_repo_root=self.storage.root,
                workspace_repo_root=runner_workdir,
                bead=bead,
                config=self.config,
                runner_backend=self.runner.backend_name,
            )
            bead.metadata.update(skill_metadata)
            bead.execution_history.append(
                ExecutionRecord(
                    timestamp=utc_now(),
                    event="skills_loaded",
                    agent_type=bead.agent_type,
                    summary=f"Loaded {len(skill_metadata.get('loaded_skills', []))} skill(s) for isolated execution",
                    details={"loaded_skills": list(skill_metadata.get("loaded_skills", []))},
                )
            )
            runner_workdir = exec_root / "repo"
        except Exception as exc:
            bead.metadata["skills_warning"] = f"Skill isolation unavailable: {exc}"
            bead.execution_history.append(
                ExecutionRecord(
                    timestamp=utc_now(),
                    event="skills_isolation_unavailable",
                    agent_type="scheduler",
                    summary=str(exc),
                )
            )
        self.storage.update_bead(bead, event="started", summary="Worker started")
        context_paths = self.storage.linked_context_paths(bead)
        dep_handoffs = self._load_dep_handoffs(bead)
        try:
            guardrail_path, guardrail_text = load_guardrail_template(
                bead.agent_type,
                root=runner_workdir,
                templates_dir=self.config.templates_dir,
                agent_types=self.config.agent_types,
                common_config=self.config.common,
            )
            self.storage.record_guardrail_context(
                bead,
                template_path=guardrail_path,
                template_text=guardrail_text,
                prompt_context=self._worker_prompt_context(bead),
            )
            run_kwargs: dict[str, object] = {}
            if bead.agent_type == "review":
                run_kwargs["criteria_state"] = dependency_criteria_state(self.storage, bead)
            agent_result = self.runner.run_bead(
                bead,
                workdir=runner_workdir,
                context_paths=context_paths,
                execution_env=execution_env,
                dep_handoffs=dep_handoffs,
                on_session_start=self._session_start_callback(bead, feature_root_id),
                **run_kwargs,
            )
        except Exception as exc:
            agent_result = AgentRunResult(
                outcome="failed",
                summary=f"Worker execution failed: {exc}",
                block_reason=str(exc),
                trace_sessions=list(getattr(exc, "trace_sessions", []) or []),
            )
        if bead.worktree_path:
            try:
                touched = self.worktrees.changed_files(Path(bead.worktree_path))
            except GitError as exc:
                touched = []
                if not agent_result.block_reason:
                    agent_result.block_reason = str(exc)
            agent_result.touched_files = sorted(
                dict.fromkeys([*agent_result.touched_files, *touched])
            )
            agent_result.changed_files = sorted(
                dict.fromkeys([*agent_result.changed_files, *agent_result.touched_files])
            )
        self._finalize(
            bead,
            agent_result,
            result,
            reporter=reporter,
            backend_name=getattr(self.runner, "backend_name", None),
        )

    # ------------------------------------------------------------------
    # Finalization (delegated to BeadFinalizer)
    # ------------------------------------------------------------------

    def _finalize(
        self,
        bead: Bead,
        agent_result: AgentRunResult,
        result: SchedulerResult,
        *,
        reporter: SchedulerReporter | None = None,
        backend_name: str | None = None,
    ) -> None:
        self._finalizer.finalize(
            bead, agent_result, result, reporter=reporter, backend_name=backend_name
        )

    # ------------------------------------------------------------------
    # Blocked-bead corrective evaluation (called by Scheduler core loop)
    # ------------------------------------------------------------------

    def reevaluate_corrective_state(
        self, bead: Bead, *, reporter: SchedulerReporter | None = None
    ) -> None:
        """Evaluate corrective bead lifecycle for a blocked bead.

        Called by Scheduler._reevaluate_blocked for each blocked bead that has
        passed the transient-error filter. Decides whether to requeue, create a
        corrective child, or escalate to human.
        """
        corrective_children = self._followups._corrective_children(bead)
        open_corrective = next(
            (child for child in corrective_children if child.status in {BEAD_READY, BEAD_IN_PROGRESS}),
            None,
        )
        if open_corrective is not None:
            return
        latest_done = next(
            (child for child in reversed(corrective_children) if child.status == BEAD_DONE),
            None,
        )
        if latest_done is not None:
            if not self._followups._already_retried_after_corrective(bead, latest_done):
                bead.status = BEAD_READY
                bead.block_reason = ""
                bead.metadata["last_corrective_retry_source"] = latest_done.bead_id
                bead.metadata["last_corrective_retry_commit"] = str(latest_done.metadata.get("last_commit", ""))
                self.storage.update_bead(
                    bead,
                    event="retried",
                    summary=f"Requeued blocked bead after corrective bead {latest_done.bead_id} completed",
                )
                if reporter:
                    reporter.bead_deferred(
                        bead,
                        f"Requeued after corrective bead {latest_done.bead_id} completed",
                    )
                return
            if (
                len(corrective_children) < self._followups.max_corrective_attempts
                and self._followups._can_plan_corrective(bead)
            ):
                self._followups._create_corrective_bead(bead, reporter=reporter)
            else:
                self._followups._escalate_blocked_bead(bead, reporter=reporter)
            return
        if not corrective_children and self._followups._can_plan_corrective(bead):
            self._followups._create_corrective_bead(bead, reporter=reporter)
            return
        if len(corrective_children) >= self._followups.max_corrective_attempts:
            self._followups._escalate_blocked_bead(bead, reporter=reporter)

    # ------------------------------------------------------------------
    # Prompt / context helpers
    # ------------------------------------------------------------------

    def _worker_prompt_context(self, bead: Bead) -> dict[str, object]:
        return {
            "bead_id": bead.bead_id,
            "feature_root_id": bead.feature_root_id,
            "title": bead.title,
            "agent_type": bead.agent_type,
            "description": bead.description,
            "status": bead.status,
            "acceptance_criteria": list(bead.acceptance_criteria),
            "dependencies": list(bead.dependencies),
            "linked_docs": list(bead.linked_docs),
            "execution_branch_name": bead.execution_branch_name,
            "execution_worktree_path": bead.execution_worktree_path,
            "expected_files": list(bead.expected_files),
            "expected_globs": list(bead.expected_globs),
            "touched_files": list(bead.touched_files),
            "conflict_risks": bead.conflict_risks,
            "handoff_summary": bead.handoff_summary.__dict__,
        }

    def _load_dep_handoffs(self, bead: Bead) -> list[tuple[str, HandoffSummary]]:
        """Load (dependency bead ID, handoff summary) pairs from done dependency beads for tester/review prompts."""
        if bead.agent_type not in {"review", "tester"}:
            return []
        handoffs: list[tuple[str, HandoffSummary]] = []
        for dep_id in bead.dependencies:
            try:
                dep_bead = self.storage.load_bead(dep_id)
            except Exception as exc:
                logger.warning(
                    "dependency lookup failed: bead_id=%s, dep_id=%s, exc=%s",
                    bead.bead_id,
                    dep_id,
                    exc,
                    exc_info=True,
                )
                bead.execution_history.append(
                    ExecutionRecord(
                        timestamp=utc_now(),
                        event="dependency_resolution_error",
                        agent_type="scheduler",
                        summary=f"Failed to load dependency {dep_id}: {exc}",
                        details={"dep_id": dep_id, "error": str(exc)},
                    )
                )
                self.storage.update_bead(bead)
                continue
            if dep_bead.status == BEAD_DONE:
                handoffs.append((dep_id, dep_bead.handoff_summary))
        return handoffs

