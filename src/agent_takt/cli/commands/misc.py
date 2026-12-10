from __future__ import annotations

import argparse
import fnmatch
import json as _json
from dataclasses import asdict
from pathlib import Path

from ...console import ConsoleReporter
from ...models import Bead, PlanChild, PlanProposal
from ...planner import PlanningService, spec_ref_from_path
from ...spec_requirements import (
    criterion_matches_prefix,
    parse_requirement_scenarios,
    reserved_delimiter_names,
    scenario_prefix,
)
from ...storage import RepositoryStorage
from ..commands.bead import _validated_feature_root_id


def _plan_child_from_dict(data: dict) -> PlanChild:
    return PlanChild(
        title=data["title"],
        agent_type=data["agent_type"],
        description=data["description"],
        acceptance_criteria=list(data.get("acceptance_criteria", [])),
        dependencies=list(data.get("dependencies", [])),
        linked_docs=list(data.get("linked_docs", [])),
        expected_files=list(data.get("expected_files", [])),
        expected_globs=list(data.get("expected_globs", [])),
        children=[_plan_child_from_dict(c) for c in data.get("children", [])],
    )


def _plan_proposal_from_dict(data: dict) -> PlanProposal:
    feature_data = data.get("feature")
    return PlanProposal(
        epic_title=data["epic_title"],
        epic_description=data["epic_description"],
        linked_docs=list(data.get("linked_docs", [])),
        feature=_plan_child_from_dict(feature_data) if feature_data else None,
        telemetry=data.get("telemetry") if isinstance(data.get("telemetry"), dict) else None,
    )


def _tester_criteria(child: PlanChild | None) -> list[str]:
    if child is None:
        return []
    criteria = list(child.acceptance_criteria) if child.agent_type == "tester" else []
    for sub in child.children:
        criteria.extend(_tester_criteria(sub))
    return criteria


def _check_scenario_coverage(proposal: PlanProposal, spec_text: str) -> tuple[list[str], list[str]]:
    """Return (reserved_delimiter_errors, uncovered_prefixes) for a proposal against a spec."""
    scenarios = parse_requirement_scenarios(spec_text)
    reserved = reserved_delimiter_names(scenarios)
    criteria = _tester_criteria(proposal.feature)
    uncovered = []
    for cap, req, scen in scenarios:
        prefix = scenario_prefix(cap, req, scen)
        if prefix in reserved:
            continue
        if not any(criterion_matches_prefix(c, prefix) for c in criteria):
            uncovered.append(prefix)
    return reserved, uncovered


def _report_scenario_coverage(
    proposal: PlanProposal, spec_path: Path, args: argparse.Namespace, console: ConsoleReporter, *, fatal: bool
) -> bool:
    """Print coverage findings; return False when the plan must not be persisted."""
    try:
        spec_text = spec_path.read_text(encoding="utf-8")
    except OSError as exc:
        console.warn(f"notice: scenario coverage check skipped: cannot read {spec_path}: {exc}")
        return True
    reserved, uncovered = _check_scenario_coverage(proposal, spec_text)
    allow = getattr(args, "allow_uncovered_scenarios", False)
    ok = True
    for prefix in reserved:
        if fatal:
            console.error(f"error: scenario name contains a reserved delimiter: {prefix}")
            ok = False
        else:
            console.warn(f"warning: scenario name contains a reserved delimiter: {prefix}")
    for prefix in uncovered:
        if fatal and not allow:
            console.error(f"error: plan does not cover scenario: {prefix}")
            ok = False
        else:
            console.warn(f"warning: plan does not cover scenario: {prefix}")
    return ok


def _notice_if_no_spec_ref(spec_path: Path, console: ConsoleReporter) -> None:
    ref, reason = spec_ref_from_path(spec_path)
    if ref is None:
        console.warn(f"notice: spec reference not added: {reason}")


def _capture_planner_trace(
    planner: PlanningService,
    console: ConsoleReporter,
    spec_path: Path,
    sessions: list,
    outcome: str,
) -> tuple[list[int], str | None]:
    """Write a planner trace record; never raises. Returns (seqs, planner_session_id)."""
    try:
        from ...config import load_config
        from ...traces import ROLE_PLANNER, TraceSession
        from ...traces.capture import capture_planner_traces

        root = planner.storage.root
        session_list = list(sessions or [])
        if not session_list and getattr(planner.runner, "backend_name", None) == "codex":
            session_list = [TraceSession(backend="codex", session_id=None, role=ROLE_PLANNER)]
        ref, _reason = spec_ref_from_path(spec_path)
        spec_id = ref.split(":", 1)[1] if ref else None
        warnings: list[str] = []
        seqs = capture_planner_traces(
            root, load_config(root), session_list, outcome, spec_id=spec_id,
            warnings=warnings, storage=planner.storage,
        )
        for message in warnings:
            console.warn(f"notice: {message}")
        session_id = next((s.session_id for s in session_list if s.session_id), None)
        return seqs, session_id
    except Exception as exc:  # noqa: BLE001
        try:
            console.warn(f"notice: planner trace capture failed: {exc}")
        except Exception:  # noqa: BLE001
            pass
        return [], None


def _link_planner_trace(
    planner: PlanningService,
    console: ConsoleReporter,
    created: list[str],
    *,
    seqs: list[int] | None = None,
    session_id: str | None = None,
) -> None:
    """Set feature_root_id on matching planner record(s); never raises."""
    try:
        if len(created) < 2:
            return
        feature_root_id = planner.storage.load_bead(created[1]).feature_root_id or created[1]
        from ...traces.store import TraceStore

        store = TraceStore(planner.storage.root)
        if session_id:
            targets = [r.seq for r in store.list_planner_records() if r.session_id == session_id]
        else:
            targets = list(seqs or [])
        for seq in targets:
            store.update_meta(None, seq, feature_root_id=feature_root_id)
    except Exception as exc:  # noqa: BLE001
        try:
            console.warn(f"notice: planner trace link failed: {exc}")
        except Exception:  # noqa: BLE001
            pass


def command_plan(args: argparse.Namespace, planner: PlanningService, console: ConsoleReporter) -> int:
    from_file = getattr(args, "from_file", None)

    if from_file:
        # Load saved plan JSON from disk and persist beads without calling the LLM.
        plan_path = Path(from_file)
        if not plan_path.exists():
            console.error(f"Plan file not found: {plan_path}")
            return 1
        console.section("Planner")
        with console.spin(f"Loading plan from {plan_path.name}") as spinner:
            try:
                data = _json.loads(plan_path.read_text(encoding="utf-8"))
                proposal = _plan_proposal_from_dict(data)
            except Exception as exc:
                spinner.fail(f"Failed to load plan: {exc}")
                return 1
            top_title = proposal.feature.title if proposal.feature else "no feature root"
            spinner.success(f"Loaded plan '{proposal.epic_title}' with feature root '{top_title}'")
        recorded_spec = data.get("spec_path")
        if recorded_spec and Path(recorded_spec).exists():
            if not _report_scenario_coverage(proposal, Path(recorded_spec), args, console, fatal=True):
                return 1
        else:
            console.info("notice: scenario coverage check skipped (no recorded spec_path or spec file not found)")
        spec_for_refs = Path(recorded_spec) if recorded_spec else None
        if spec_for_refs is not None:
            _notice_if_no_spec_ref(spec_for_refs, console)
        else:
            console.info("notice: spec reference not added (no recorded spec_path)")
        with console.spin("Writing bead graph") as spinner:
            created = planner.write_plan(proposal, spec_path=spec_for_refs)
            spinner.success(f"Wrote {len(created)} beads")
        recorded_session = data.get("planner_session_id")
        if isinstance(recorded_session, str) and recorded_session:
            _link_planner_trace(planner, console, created, session_id=recorded_session)
        created_beads = []
        for bead_id in created:
            bead = planner.storage.load_bead(bead_id)
            created_beads.append({
                "bead_id": bead.bead_id,
                "title": bead.title,
            })
        console.dump_json({"created": created_beads})
        return 0

    if not args.spec_file:
        console.error("spec_file is required unless --from-file is used")
        return 1

    spec_path = Path(args.spec_file)
    console.section("Planner")
    with console.spin(f"Reading and decomposing {spec_path.name}") as spinner:
        try:
            proposal = planner.propose(spec_path)
        except BaseException as exc:
            _capture_planner_trace(
                planner, console, spec_path, getattr(exc, "trace_sessions", []) or [], "failed"
            )
            raise
        top_title = proposal.feature.title if proposal.feature else "no feature root"
        spinner.success(f"Planned epic '{proposal.epic_title}' with feature root '{top_title}'")
    plan_seqs, plan_session_id = _capture_planner_trace(
        planner, console, spec_path, proposal.trace_sessions, "completed"
    )
    if args.write:
        if not _report_scenario_coverage(proposal, spec_path, args, console, fatal=True):
            return 1
        _notice_if_no_spec_ref(spec_path, console)
        with console.spin("Writing bead graph") as spinner:
            created = planner.write_plan(proposal, spec_path=spec_path)
            spinner.success(f"Wrote {len(created)} beads")
        _link_planner_trace(planner, console, created, seqs=plan_seqs)
        created_beads = []
        for bead_id in created:
            bead = planner.storage.load_bead(bead_id)
            created_beads.append({
                "bead_id": bead.bead_id,
                "title": bead.title,
            })
        console.dump_json({"created": created_beads})
    elif getattr(args, "output", None):
        output_path = Path(args.output)
        _report_scenario_coverage(proposal, spec_path, args, console, fatal=False)
        plan_data = asdict(proposal)
        plan_data.pop("trace_sessions", None)
        plan_data["spec_path"] = str(spec_path.resolve())
        plan_data["planner_session_id"] = plan_session_id
        output_path.write_text(
            _json.dumps(plan_data, indent=2),
            encoding="utf-8",
        )
        console.success(f"Plan written to {output_path}")
        console.dump_json({
            "epic_title": proposal.epic_title,
            "epic_description": proposal.epic_description,
            "linked_docs": proposal.linked_docs,
            "feature": asdict(proposal.feature) if proposal.feature else None,
        })
    else:
        console.dump_json({
            "epic_title": proposal.epic_title,
            "epic_description": proposal.epic_description,
            "linked_docs": proposal.linked_docs,
            "feature": asdict(proposal.feature) if proposal.feature else None,
        })
    return 0


def command_handoff(args: argparse.Namespace, storage: RepositoryStorage, console: ConsoleReporter) -> int:
    bead = storage.load_bead(storage.resolve_bead_id(args.bead_id))
    child_id = storage.allocate_child_bead_id(bead.bead_id, args.to)
    handoff = storage.create_bead(
        bead_id=child_id,
        title=f"{args.to.title()} handoff for {bead.title}",
        agent_type=args.to,
        description=args.summary,
        parent_id=bead.bead_id,
        dependencies=[bead.bead_id],
        linked_docs=bead.linked_docs,
        expected_files=bead.touched_files or bead.expected_files,
        expected_globs=bead.expected_globs,
        touched_files=bead.touched_files,
        conflict_risks=bead.conflict_risks,
    )
    console.success(f"Created handoff bead {handoff.bead_id}")
    return 0


def command_retry(args: argparse.Namespace, storage: RepositoryStorage, console: ConsoleReporter) -> int:
    bead = storage.load_bead(storage.resolve_bead_id(args.bead_id))
    # Guard: if a recovery bead is already pending for this bead, retrying would
    # race with or duplicate the recovery path. Warn and skip instead.
    recovery_bead_id = bead.metadata.get("auto_recovery_bead_id")
    if recovery_bead_id:
        try:
            recovery_bead = storage.load_bead(recovery_bead_id)
            if recovery_bead.status not in {"done", "blocked"}:
                console.warn(
                    f"Bead {bead.bead_id} already has a pending recovery bead "
                    f"{recovery_bead_id} (status: {recovery_bead.status}). "
                    "Skipping retry — let the recovery bead complete first."
                )
                return 0
        except Exception:
            pass  # Recovery bead missing or unreadable; allow the retry.
    bead.status = "ready"
    bead.block_reason = ""
    bead.lease = None
    bead.metadata.pop("transient_retry_count", None)
    bead.metadata.pop("transient_retries_exhausted", None)
    storage.update_bead(bead, event="retried", summary="Bead requeued")
    console.success(f"Requeued bead {bead.bead_id}")
    return 0


def command_summary(args: argparse.Namespace, storage: RepositoryStorage, console: ConsoleReporter) -> int:
    from ...onboarding import check_version_drift

    drift_warning = check_version_drift(storage.root)
    if drift_warning:
        console.warn(drift_warning)

    feature_root_id = None
    if args.feature_root:
        try:
            feature_root_id = storage.resolve_bead_id(args.feature_root)
        except ValueError as exc:
            console.error(str(exc))
            return 1
    console.dump_json(storage.summary(feature_root_id=feature_root_id))
    return 0


def command_tui(args: argparse.Namespace, storage: RepositoryStorage, console: ConsoleReporter) -> int:
    from ...tui import run_tui

    feature_root_id = _validated_feature_root_id(storage, args.feature_root)
    if args.feature_root and feature_root_id is None:
        console.error(f"{args.feature_root} is not a valid feature root")
        return 1

    return run_tui(
        storage,
        feature_root_id=feature_root_id,
        refresh_seconds=args.refresh_seconds,
        max_workers=args.max_workers,
        stream=console.stream,
    )


def command_asset(args: argparse.Namespace, console: ConsoleReporter) -> int:
    """Manage asset ownership entries in ``.takt/assets-manifest.json``.

    Dispatches to ``mark-owned``, ``unmark-owned``, and ``list``
    sub-subcommands.
    """
    from ...onboarding import (
        _sha256_file,
        evaluate_upgrade_actions,
        read_assets_manifest,
    )
    from ...console import BOLD, CYAN, DIM, GREEN, RED, RESET, YELLOW

    root = Path(args.root or ".").resolve()
    manifest = read_assets_manifest(root)
    assets: dict[str, dict] = manifest.get("assets", {})
    subcommand = args.asset_command

    if subcommand in ("mark-owned", "unmark-owned"):
        glob_pattern: str = args.glob
        target_value = subcommand == "mark-owned"
        matched = [
            rp for rp in assets
            if fnmatch.fnmatch(rp, glob_pattern)
        ]
        if not matched:
            console.warn(f"No manifest entries matched pattern: {glob_pattern!r}")
            return 0
        updated = 0
        for rp in matched:
            entry = assets[rp]
            # User-added files (source: user) must remain user_owned: true;
            # unmark-owned must not clear that flag or they would be disabled
            # on the next upgrade run.
            if not target_value and entry.get("source") == "user":
                console.warn(f"  {rp}  →  skipped (user-added files always remain user-owned)")
                continue
            entry["user_owned"] = target_value
            verb = "marked as user-owned" if target_value else "unmarked (upgrade-managed)"
            console.emit(f"  {rp}  →  {verb}")
            updated += 1

        manifest["assets"] = assets
        manifest_path = root / ".takt" / "assets-manifest.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(_json.dumps(manifest, indent=2), encoding="utf-8")
        console.success(f"{updated} asset(s) updated in manifest.")
        return 0

    if subcommand == "list":
        decisions = evaluate_upgrade_actions(root, manifest)
        if not decisions:
            console.emit("No assets tracked in manifest.")
            return 0

        # Column widths.
        path_w = max((len(d.rel_path) for d in decisions), default=40)
        header = f"{'PATH':<{path_w}}  {'STATUS':<18}  {'SOURCE':<10}  OWNED"
        console.emit(console._c(BOLD) + header + console._c(RESET))
        console.emit("-" * len(header))

        _action_labels: dict[str, str] = {
            "update": "update available",
            "unchanged": "up-to-date",
            "new": "new",
            "restored": "missing (will restore)",
            "skipped_user_owned": "user-owned",
            "skipped_modified": "locally modified",
            "disabled": "removed from bundle",
            "user_added": "user-added",
        }
        _action_colors: dict[str, str] = {
            "update": CYAN,
            "unchanged": DIM,
            "new": GREEN,
            "restored": YELLOW,
            "skipped_user_owned": DIM,
            "skipped_modified": YELLOW,
            "disabled": DIM,
            "user_added": GREEN,
        }

        for decision in sorted(decisions, key=lambda d: d.rel_path):
            label = _action_labels.get(decision.action, decision.action)
            color = _action_colors.get(decision.action, RESET)
            source = assets.get(decision.rel_path, {}).get("source", "—")
            owned = "yes" if decision.user_owned else "no"
            colored_label = console._c(color) + f"{label:<18}" + console._c(RESET)
            console.emit(
                f"{decision.rel_path:<{path_w}}  {colored_label}  {source:<10}  {owned}"
            )
        return 0

    console.error(f"Unknown asset subcommand: {subcommand!r}")
    return 1
