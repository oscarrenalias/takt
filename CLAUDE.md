# agent-takt

Multi-agent orchestration system that coordinates AI workers (Codex or Claude Code) on a shared codebase using Git worktrees.

## Quick Reference

```bash
uv run pytest tests/ -n auto -q                  # run tests
uv run takt --version                             # print installed version
uv run takt summary                               # bead status overview
uv run takt bead list --plain                     # all beads as table
uv run takt bead graph                            # Mermaid diagram of all beads (--feature-root <id>, --output <file>)
uv run takt --runner claude run                   # run all beads to quiescence with Claude Code
uv run takt tui                                   # interactive terminal UI
uv run takt audit <bead_id>                       # feature audit report (--json, --output FILE)
uv run python evals/run.py --suite smoke --dry-run # agent eval harness: run a suite (--list, --config, --reps, --record)
uv run python evals/report.py <results_dir>       # render an eval report: report.md + self-contained report.html (--format md|html|both, --open; --compare A.json B.json [--html-out FILE]; compare also writes compare.html next to B)
```

## Project Layout

```
src/agent_takt/
  cli/            CLI dispatch and output formatting package
    __init__.py   Main CLI entry point and command dispatch (imports parser, formatting, services, commands)
    parser.py     Argument parser construction (build_parser, _refresh_seconds)
    formatting.py Bead list and claims plain-text formatting helpers (format_bead_list_plain, format_claims_plain, format_bead_history_plain, format_bead_field)
    services.py   Service wiring (make_services, apply_operator_status_update, validate_operator_status_update)
    commands/     Command sub-packages; one module per command group
      __init__.py Re-exports command_bead, _validated_feature_root_id, _resolve_feature_root_id
      bead.py     bead sub-command handler (create, list, show, update, delete, label, unlabel, claims, graph, history)
      run.py      run command + CliSchedulerReporter (cycle progress reporter for CLI output)
      merge.py    merge command handler
      telemetry.py telemetry command + formatting helpers (command_telemetry, aggregate_telemetry)
      audit.py    audit command handler (command_audit): prints or writes the feature audit report
      trace.py    trace command group (list, show, analyze, backfill) over captured agent session traces
      init.py     init and upgrade command handlers
      spec        (spec module) spec sub-command handler (init, create, list, show, set, migrate, remove, validate) over the document core
      misc.py     Remaining commands: plan, handoff, retry, summary, tui, asset
  config.py       YAML config loader + frozen dataclass models
  scheduler/      Orchestration loop package: leases, conflicts, followups (all params from config)
    __init__.py   Re-exports Scheduler, SchedulerReporter, SchedulerResult
    core.py       Main Scheduler class and scheduling loop
    execution.py  Bead execution and lease management
    finalize.py   Bead finalization and status transitions; strips `.takt/beads/` paths from worker-reported `touched_files`/`changed_files` via `_strip_bead_state_paths()` before persisting to the bead and handoff summary
    criteria.py   Dependency criteria accounting helpers (dependency_criteria_state, dependency_descoped_entries, resolve_criterion_text) shared by finalize, followups and review prompts
    followups.py  Followup bead creation and scope syncing; _create_followups caches list_beads() once and threads the result through helper methods (beads= param) to avoid repeated O(n) storage scans
    reporter.py   SchedulerReporter: cycle summary formatting
  audit.py        UI-neutral feature audit builders (build_feature_audit, render_feature_audit_markdown, build_merge_summary_lines); see docs/audit.md
  bead_metrics.py Per-bead metric helpers shared by telemetry and audit (bead_wall_clock_seconds, bead_cost_usd)
  run_registry.py Active scheduler-run markers under `.takt/runs/active/` and stale-run reaping (write_active_marker, update_active_marker, remove_active_marker, list_active_runs, reap_stale_runs); see docs/events.md
  storage.py      Bead JSON persistence under .takt/beads/ + telemetry artifacts; git commit failures are non-fatal and recorded as `git_commit_failed` execution events
  traces/         Agent session trace capture and analysis: models.py (record meta, event schema), store.py (TraceStore under .takt/traces/), capture.py (capture_traces, never raises), normalize.py (Claude transcript → events), analyzers/ (tool_usage, commands, document_access registry); see docs/traces.md
  paths.py        Project-root helpers (find_project_root, main_checkout_root) shared by memory and the document index
  documents/      Document core: generic DocumentStore + DocumentType config for specs and ADRs (types.py, store.py, frontmatter.py, spec_type.py, adr_type.py, registry.py); see docs/documents.md; index.py is the hybrid search index (doc_index_* tables in memory.db) and hooks.py the cheap stale-marking hook
  spec_requirements.py Parses `## Requirements` scenarios from a spec and matches acceptance criteria against them (parse_requirement_scenarios, scenario_prefix, criterion_matches_prefix, reserved_delimiter_names); used by the plan-time coverage check
  models.py       Bead (incl. recovery_for), Lease, HandoffSummary, AgentRunResult
  runner.py       AgentRunner ABC + CodexAgentRunner, ClaudeCodeAgentRunner; _extract_json_from_text tries 4 ordered strategies (direct parse → strip outer fence → embedded fence → outermost {…} match) with per-strategy DEBUG-level logging
  prompts.py      Worker/planner prompt construction + guardrail loading (config-overridable)
  skills.py       Per-agent skill catalog allowlists and isolated execution root setup (config-driven)
  gitutils.py     Worktree creation, commits, merges, bead-state exclusion (_write_worktree_exclude)
  planner.py      Spec-to-bead-graph planning service
  tui/            Textual-based interactive UI package
    __init__.py   Public re-exports (run_tui and all public symbols)
    state.py      Runtime state, filter constants, tree row helpers
    tree.py       Bead tree construction (build_tree_rows, collect_tree_rows)
    render.py     Panel rendering (render_tree_panel, render_detail_panel); focused panels show [ACTIVE] badge, unfocused panels show no badge; tree rows carry a governance badge (`_governance_badge`: ◆ structural assumptions, ✗ unmet criteria, ~ descoped criteria, ✓merged)
    actions.py    Operator action handlers (retry, status update, merge, scheduler)
    app.py        Textual App class, keybindings, build_tui_app, run_tui; _on_interval_tick tracks prev_len before refresh() and appends new scheduler log lines so events are never dropped
    reporter.py   TuiSchedulerReporter: live scheduler event posting from worker threads
                  Governance surfaces: row badges (◆ ✗ ~ ✓merged), Decisions & Assumptions and Merges detail sections, criteria status in Acceptance, and the `A` key audit popup — see docs/tui.md
  console.py      CLI output helpers (spinners, spinner pool, colours)
  _assets.py      importlib.resources helpers for locating bundled package data (_data/)
  onboarding/     takt init/upgrade helpers package; all public symbols re-exported from __init__.py
    prompts.py    STACKS catalog, InitAnswers dataclass, collect_init_answers, _select_from_list
    scaffold.py   scaffold_project() entry point; gitignore, memory seed, commit helpers
    assets.py     Asset installation helpers (templates, skills, config)
    config.py     Config YAML generation and template placeholder substitution
    upgrade.py    Asset upgrade evaluation (AssetDecision, evaluate_upgrade_actions) and manifest I/O
    version.py    Version tracking helpers: write_version_file, read_version_file, check_version_drift

src/agent_takt_fleet/
  web/            takt-fleet serve read-only web UI (optional `fleet-ui` extra)
    readers.py    Tolerant readers for project .takt/ files (beads, traces, audits, telemetry, version, events)
    viewmodels.py Server-side view models: project cards, fleet body, events, project detail, bead list/detail, feature list/tree
    stream.py     FleetStreamHub: polling change detection and SSE fan-out (`fleet_event`, `project_updated`, `fleet_changed`, `beads_changed`, `live_session_started`, `live_session_updated`, `live_session_ended`)
    app.py        Starlette app factory (create_app) and GET routes (fleet, events, beads, features, traces, telemetry, audits, live, attention, cost, stream)
    live.py       Live agent session detection from events.jsonl and transcript following (Claude transcripts read-only from `$CLAUDE_CONFIG_DIR` or `~/.claude`; Claude only)
    demo.py       Fixture fleet and synthetic activity driver for `serve --demo`
    static/       Vendored Preact + htm frontend (no build step): app.js (router, SSE), js/ one module per screen (overview, activity, project, features, featuretree, audit, beads, beaddetail, trace, telemetry, live, livesessions, attention, cost) plus api.js, stream.js, util.js; css/ per-screen stylesheets; docs screenshots in docs/assets/fleet-ui/

evals/              Agent eval harness (run.py, report.py, harness/, suites/, configs/, variants/, targets/, history/); see evals/README.md
templates/agents/   Guardrail templates per agent type (mandatory)
templates/skills/   Subagent skill catalog (`core/`, `role/`, `capability/`, `task/`); primary source
.agents/skills/     Operator-facing skill exceptions (`_skill_path()` checks templates/skills/ first, then .agents/skills/, then packaged copies)
.takt/              Runtime state: beads/, logs/, worktrees/, telemetry/, agent-runs/, config.yaml, version.json
```

## Key Concepts

**Beads** are the unit of work. Lifecycle: `open` -> `ready` -> `in_progress` -> `done` | `blocked` | `handed_off`.

**Agent types**: `planner`, `developer`, `tester`, `documentation`, `review`, `recovery`, `defect`. Only `developer`, `tester`, `documentation`, and `defect` mutate code. Invalid types are rejected at parse time via JSON schema `enum` constraints in both `PLANNER_OUTPUT_SCHEMA` and `AGENT_OUTPUT_SCHEMA`.

**Verdicts**: Review and tester beads produce `verdict: approved | needs_changes`. Verdict is the control-flow signal; narrative fields are context only.

**Followup beads**: When a developer bead completes, the scheduler auto-creates `-test`, `-docs`, `-review` children, unless the bead is a corrective bead, has `bead_type == "merge-conflict"`, or has `bead_type == "defect"`. Defect beads spawn only a single `-review` followup — no `-test` or `-docs` children (the defect agent's guardrail mandates an inline regression test). For planner-owned feature trees, shared followup beads are used instead — legacy per-developer children are suppressed. Scope syncing (`_sync_followup_scope`) still runs when a matching planner-owned bead exists. Standalone developer flows use legacy per-developer creation unchanged.

The planner prompt mandates that every feature tree must include exactly one shared tester bead, one shared documentation bead, and one shared review bead — never per-developer tester/docs/review children. The shared tester and documentation beads must depend on all developer beads in the tree; the shared review bead must depend on all developer beads plus the shared tester and documentation beads.

**Shared followup scope population** (`_populate_shared_followup_touched_files`): Before a `tester`, `documentation`, or `review` bead starts, the scheduler aggregates `touched_files` and `changed_files` from all **done** dependency beads — including tester and documentation dependencies, not just developer beads — and merges them into the followup bead's scope. This ensures review beads see test files written by the tester and doc files written by the docs agent. Duplicates are deduplicated; the bead is only persisted if the merged scope differs from the existing one.

**Assumptions**: Worker handoffs carry an `assumptions` list. Each entry has `statement`, `rationale`, and `scope` (`local` | `structural`). Workers record a point where the bead, spec or linked docs were silent and they chose; only assumptions that would change observable behaviour if wrong are recorded. `structural` means a wrong guess would affect a public contract (CLI flags, exit codes, output formats, config keys, public API), a persisted format, security, something hard to reverse after merge, or an interface between modules owned by different beads; everything else is `local`, and workers use `structural` when unsure. At finalize time `_normalize_assumptions()` drops non-dict entries and empty statements, collapses duplicate statements, and rewrites a missing or unknown scope to `structural`. Review beads see all assumptions from their dependency handoffs (structural first); tester beads see only the structural ones. The review guardrail requires reviewers to check every structural assumption. When a bead's handoff (including one applied from a recovery bead) contains at least one structural assumption, the scheduler writes a `structural_assumption_recorded` event to `.takt/logs/events.jsonl` with `bead_id`, `agent_type`, `feature_root_id`, `count`, and `statements`. Inspect assumptions with `uv run takt bead show <id> --field handoff_summary.assumptions`.

**Acceptance criteria accounting**: Every worker handoff carries a `criteria_status` list with one entry per item in the bead's `acceptance_criteria`: `{index, criterion, status, evidence}`, where `status` is `met` (evidence points to where it is satisfied), `unmet`, or `descoped` (owned by another bead or deliberately left out; evidence is the reason). Worker prompts render the criteria as an indexed block (`[0] ...`, `[1] ...`) so workers report by 0-based `index`. At finalize time `_reconcile_criteria_status()` (`scheduler/finalize.py`) rewrites the reported list to exactly one entry per criterion, in order: non-dict entries, non-int/out-of-range indices and duplicate indices (first wins) are ignored; unreported criteria and unknown statuses become `unmet` (`not reported by agent`); `descoped` without a reason becomes `unmet` (`descoped without reason`). A bead with no acceptance criteria records `[]`. Inspect with `uv run takt bead show <id> --field handoff_summary.criteria_status`.

*Verdict override*: for `tester` and `review` beads, a result that is `approved`/`completed` is overridden by the scheduler (`_override_verdict`) to `verdict=needs_changes`, `outcome=blocked`, `requires_followup=true` when (a) its **own** criteria include an `unmet` entry — `block_reason` is `Approved with unmet acceptance criteria: #<i> <criterion[:80]>; ...` — or (b) for `review` beads, a **done dependency** reports an `unmet` criterion that no corrective has resolved — `block_reason` is `Dependency acceptance criteria unmet: <bead_id> #<i> <criterion[:80]>; ...`. Each override appends a `verdict_overridden` execution-history record and a `verdict_overridden` event to `.takt/logs/events.jsonl` (`bead_id`, `agent_type`, `feature_root_id`, `reason` = `own_criteria` | `dependency_criteria`, `unmet` refs). Review prompts also get an "Acceptance criteria accounting from dependencies" block listing unresolved, resolved and descoped dependency criteria. `descoped` criteria never trigger an override.

*Corrective resolution*: when a review is overridden for dependency criteria, the unresolved items are stored in `bead.metadata['unmet_dependency_criteria']` (`bead_id`, `index`, `criterion`; overwritten on each override, removed when the review completes clean). The auto-created `-corrective` bead gets one extra acceptance criterion per item with the exact wording `Resolve unmet criterion #<i> from <bead_id>: <criterion>` (`resolve_criterion_text()` in `scheduler/criteria.py`). When a done corrective (`metadata['auto_corrective_for']` == the review) reports that criterion `met`, `dependency_criteria_state()` treats the original unmet entry as resolved and the retried review passes.

*Recovery path*: `_handle_recovery_completion()` reconciles `criteria_status` against the **original** bead's acceptance criteria, runs scenario citation verification for tester beads, and applies the same own/dependency verdict override before marking the original bead done.

*Scenario citation check*: for `tester` beads, a `met` criterion beginning with `Scenario:` must cite at least one `path::test_name` in its evidence, where `path` is a relative file inside the worktree that contains `test_name` (`_verify_scenario_citations`). Otherwise it is downgraded to `unmet` with evidence `no test reference in evidence` or `cited test not found: <path>::<name>`, which then feeds the own-criteria override.

*Criteria gap event*: when a bead completes (not overridden) with any `unmet` or `descoped` criteria, a `criteria_gap_recorded` event is written to `.takt/logs/events.jsonl` with `bead_id`, `agent_type`, `feature_root_id`, `unmet`, `descoped` counts. This applies to recovery-applied handoffs too.

*Plan-time scenario coverage*: if the spec has a `## Requirements` section, `takt plan` checks (`spec_requirements.py`, `_check_scenario_coverage` in `cli/commands/misc.py`) that every ADDED/MODIFIED `#### Scenario:` is covered by a tester-bead acceptance criterion starting with `Scenario: <capability> / <requirement> / <scenario>` (optionally followed by ` — <text>`; ` - `/` -- ` delimiters are normalised to an em dash). With `--write` (and `--from-file`) an uncovered scenario, or a scenario/capability/requirement name containing a reserved delimiter, is an error and no beads are persisted (exit 1). `--allow-uncovered-scenarios` downgrades the uncovered-scenario errors to warnings and persists anyway (reserved-delimiter errors stay fatal). Dry-run and `--output` only warn. `--output FILE` records the resolved `spec_path` in the plan JSON; `--from-file` runs the check against that recorded `spec_path` and prints a notice and skips the check if the path is missing or the file no longer exists.

*Summary aggregate*: `takt summary --feature-root <id>` includes a `criteria` object `{"met": N, "unmet": N, "descoped": N}` counting `criteria_status` entries across the beads in that feature tree; it is absent from the unscoped summary. With `--feature-root` the summary also includes `assumptions` (`{"structural": N, "local": N}` counts across the tree) and `last_merge` (the most recent `merge_records` entry on the feature root, or `null`).

**Transient requeues**: A blocked bead whose `block_reason` matches `config.scheduler.transient_block_patterns` (e.g. `timed out`, `service unavailable`, `unauthorized` — note `timed out` also matches agent timeouts) is requeued as the same bead (`retried` event) by `Scheduler._reevaluate_blocked`; no corrective bead is created and no corrective slot is consumed. Requeues are counted per bead in `metadata['transient_retry_count']` and capped by `config.scheduler.max_transient_retries` (default 5). Once the cap is reached the bead stays blocked, its `block_reason` gains a `(transient retries exhausted: N/N)` suffix, and a single `transient_retries_exhausted` execution-history entry and event (`.takt/logs/events.jsonl`) are recorded; no corrective is created. The counter is cleared when the bead completes `done` and by `takt retry`.

**Corrective beads**: Non-transient blocks get up to `config.scheduler.max_corrective_attempts` (code default 5; `takt init` ships 2) automatic `-corrective` beads. The reactive slot-fill loop runs after each bead completes, so newly requeued or newly created corrective beads may be dispatched in the **same scheduler cycle** — not deferred to the next one. Tests that check `result.completed` or `result.blocked` must pre-configure `FakeRunner` with results for any bead the slot-fill will dispatch; use `assertIn` rather than `assertEqual` when the set of completed/blocked beads may be larger than expected.

Corrective beads are subject to a strict scope guardrail (enforced via `templates/agents/developer.md`): the agent must fix only the specific failure that blocked the parent bead. It must not add unrelated improvements, reapply previously-reverted changes, or touch files outside the parent bead's `expected_files`/`expected_globs` unless the fix genuinely requires it. If an unrelated issue is discovered during the fix, the agent must file a separate bead rather than fixing it in place. The reviewer checks that scope was respected.

**Recovery beads**: When a bead fails with a no-structured-output error, the scheduler automatically creates a `{bead_id}-recovery` bead (`bead_type="recovery"`, `agent_type="recovery"`) — no manual retry is required. The recovery bead's `recovery_for` field holds the `bead_id` of the original bead. When the recovery bead completes successfully, the scheduler applies its synthesised handoff to the original bead, marks it done, and triggers normal follow-up creation. Recovery beads do not consume corrective attempt slots. Recovery-of-recovery is prevented: a `bead_type="recovery"` bead that also fails without structured output does not create a second recovery bead.

If you run `takt retry` on a bead that already has a pending (non-terminal) recovery bead, the command warns and exits without requeuing — preventing a race with the in-progress recovery path. Manual retry is allowed again once the recovery bead reaches `done` or `blocked`.

Recovery beads appear in `takt bead list --plain` as ordinary entries with `bead_type=recovery`. They are also visible as children of the original bead in `takt bead graph`.

**Defect beads**: A lightweight workflow for post-merge bug fixes that bundles fix + regression test in a single bead. Use this instead of a full spec for bugs discovered after a feature has merged to main.

- **Agent type**: `defect` — runs with `templates/agents/defect.md` guardrails. Unlike the standard developer guardrail, the defect guardrail permits and mandates a focused regression test for the affected module.
- **Bead type**: `defect` — set via `--type defect` at creation. The CLI enforces that `--agent defect` and `--type defect` must be used together; any mismatch exits non-zero.
- **Followup**: exactly one `-review` child is auto-spawned on completion. No `-test` or `-docs` children (the defect agent writes its own regression test inline).
- **Scope guardrail**: same strict scope discipline as corrective beads — touch only files needed for the specific fix; file separate defect beads for unrelated issues discovered along the way.

```bash
# File a defect bead
uv run takt bead create --agent defect --type defect --title "Fix off-by-one in pagination" --description "..."

# Both flags are required — these combinations are all rejected:
#   --agent defect             (missing --type defect)
#   --type defect              (missing --agent defect)
#   --agent defect --type developer
#   --agent developer --type defect
```

## ADRs

Architecture Decision Records (ADRs) are the canonical home for non-feature architectural decisions — choices that aren't tied to a specific spec but should persist across sessions and be visible to future agents and operators.

**ADRs vs specs**: specs are forward-looking ("what to build"); ADRs are backward-looking ("what was decided and why"). Use ADRs for technology choices, architectural principles, and project-wide constraints that span features. Use specs for feature work.

### Lifecycle

| State | Folder | Meaning |
|---|---|---|
| `draft` | `adr/drafts/` | Being authored; not yet binding |
| `approved` | `adr/approved/` | Accepted; binding on all future work |
| `superseded` | `adr/superseded/` | Replaced by a newer ADR; kept for history |
| `rejected` | `adr/rejected/` | Proposed but not adopted |

Allowed transitions: `draft → approved`, `draft → rejected`, `approved → superseded`. Corrections to approved decisions happen via supersession, not rollback.

### Common commands

```bash
takt adr new "Title" [--description "..."] [--tag X] [--related-spec ID] [--supersedes ADR-xxx]
takt adr list [--status approved] [--tag X] [--plain] [--json]
takt adr show ADR-a3f19c2b [--field status] [--field decision]
takt adr approve ADR-a3f19c2b [--supersedes ADR-other]
takt adr reject ADR-a3f19c2b
takt adr supersede ADR-old --by ADR-new
takt adr validate
takt adr search "query" [--status S] [--tag T] [--limit N] [--chunks] [--all] [--plain|--json]
takt adr reindex [--check]
```

All commands accept partial ID prefixes (`takt adr show a3f1` resolves to `ADR-a3f19c2b` if unambiguous).

See [docs/adr.md](docs/adr.md) for the full operator guide: lifecycle walkthrough, body section conventions, validate usage, and an end-to-end example.

### Agent context: document references and pushed ADRs

- **Document references**: `linked_docs` entries may be `spec:<id>` / `adr:<id>` references (resolved by `src/agent_takt/doc_refs.py`) instead of file paths. Legacy path entries are normalised to references where possible. At prompt time each reference is resolved to the worktree copy, falling back to the main checkout.
- **Pushed ADR context**: worker and planner prompts include an index of approved ADRs (capped, newest first; overflow points to `takt adr list --status approved`) and the full text of up to 3 approved ADRs linked via `adr:<id>`; further linked ADRs are listed by ID for `takt adr show`. Recovery beads do not receive this context. The planner is told to add `adr:<id>` to `linked_docs` for each ADR that constrains a bead and never to plan work that contradicts an approved ADR.
- **Reviewer enforcement**: a change that contradicts a linked or indexed approved ADR is a finding and the verdict must be `needs_changes`, unless the bead's spec explicitly supersedes that ADR. Reviewers report each conflict in `risks` prefixed `ADR conflict: ADR-xxxx — `.

### Discovered issues

Workers may report out-of-scope problems they notice in the `discovered_issues` handoff field (entries with `title`, `description`, `agent_type`, `expected_files`). At finalize time (and when a recovery handoff is applied, once) the scheduler creates one **open** root bead per issue, labelled `discovered`, with `metadata.discovered_issue_of` (reporting bead) and `metadata.discovered_in_feature`. Entries with empty titles are ignored and duplicates (same reporting bead and case-insensitive title) are skipped. The reporting bead gets a `discovered_issue_created` history entry and an `issue_discovered` event is logged (see [docs/events.md](docs/events.md)). Discovered beads are never scheduled automatically: operators triage them with `uv run takt bead list --label discovered --plain`, then either promote one (`uv run takt bead update <id> --status ready`, after editing fields as needed) or discard it (`uv run takt bead delete <id>`).

## Traces

When a Claude Code session ends, the scheduler (and the planner) copies and normalises its transcript into `.takt/traces/<bead_id>/<seq>.{meta.json,raw.jsonl,events.jsonl}` (`_planner/` for planner runs). Every record emits a `trace_captured` event. Inspect with `uv run takt trace list|show|analyze|backfill`; `takt audit` shows a per-bead trace summary. Config: `common.capture_traces` (default `true`) and `common.trace_max_bytes` (default 50 MiB). Traces are local only: gitignored, never ingested into memory and never sent anywhere. Codex runs are `unsupported`; see [docs/traces.md](docs/traces.md) for the schema, analysers and limitations.

While a Claude Code session runs, an `agent_session_started` event in `events.jsonl` (`bead_id`, `role`, `session_id`, `started_at`) lets observers locate its live transcript at `<claude config dir>/projects/*/<session_id>.jsonl`; see [docs/events.md](docs/events.md#agent_session_started).

**Fleet read contract**: [docs/project-files.md](docs/project-files.md) documents the `.takt/` files (beads, traces, audits, telemetry, `version.json`, events) that `takt-fleet` reads, with compatibility rules (additive, optional fields only). Changing those shapes requires updating that document in the same change.

## Document Search

Specs and ADRs are searchable with a hybrid keyword + semantic index stored in the main checkout's `.takt/memory/memory.db` (`doc_index_*` tables):

```bash
uv run takt spec search "query" [--status S] [--tag T] [--limit N] [--chunks] [--plain|--json]
uv run takt adr search "query" [--all]      # hides superseded/rejected unless --status or --all
uv run takt spec reindex [--check]          # rebuild (or preview with --check)
uv run takt adr reindex [--check]
```

Search syncs the index first; document writes only mark entries stale. `takt plan --write` no longer ingests specs into the `specs` memory namespace, which is now obsolete (inspect with `takt memory namespace show specs`; deletion is an operator decision). Agents must use `spec search`/`adr search`, never `--namespace specs`. See [docs/documents.md](docs/documents.md#document-index-and-search).

## Multi-Backend Support

Select backend via `--runner` flag, `AGENT_TAKT_RUNNER` env var, or `config.default_runner` (resolved in that priority order). `ORCHESTRATOR_RUNNER` is accepted as a legacy fallback.

| | Codex | Claude Code |
|---|---|---|
| Skills directory | `exec_root/.agents/skills/` | `exec_root/.claude/skills/` |
| Agent steering | Embedded in prompt | `exec_root/CLAUDE.md` (auto-loaded) |
| CLI invocation | `codex exec --full-auto` | `claude -p --dangerously-skip-permissions` |

The skill catalog is role-scoped rather than global. `skills.py` keeps a fixed `AGENT_SKILL_ALLOWLIST` that bundles `core/base-orchestrator`, one role skill, and `memory` for the main worker agent types. Most types also receive capability and task skills; the `planner` is an exception — it gets `task/spec-intake` and `task/dependency-graphing` but no `capability/` skill. The `scheduler` backend uses only scheduler-specific skills and does not receive `memory`. The `recovery` agent gets only `core/base-orchestrator` (no role skill, no `memory`).

Beads are backend-agnostic. A bead started with Codex can be retried with Claude Code via `takt --runner claude retry <bead_id>`.

See [docs/multi-backend-agents.md](docs/multi-backend-agents.md) for tool allowlists, subprocess timeouts, runner telemetry fields, and config wiring details.

## Configuration

Orchestrator settings live in `.takt/config.yaml`. Key dataclasses: `OrchestratorConfig`, `SchedulerConfig`, `BackendConfig`, `CommonConfig`. Falls back to built-in defaults if the file is missing. The YAML file has three top-level blocks: `common`, `codex`, and `claude`.

`CommonConfig` fields (under the `common:` block): `test_command`, `test_timeout_seconds`, `memory_cache_dir`, `commit_bead_state`. The `memory_cache_dir` key sets the directory where the ONNX embedding model is cached (default: `~/.cache/agent-takt/models`); override in CI environments or to share the model cache across projects.

`common.commit_bead_state` (bool, default: `true`) controls whether `RepositoryStorage` creates a git commit on every bead state mutation. When `true` (the default for any existing repo whose config lacks this key), `_git_commit_bead` and `_git_commit_bead_deletion` behave exactly as before — a `[bead]` commit is recorded for every status transition and execution-history append. Set to `false` to suppress those commits entirely; the bead JSON is still written atomically to disk, and the full audit trail remains available via `execution_history` and `.takt/logs/events.jsonl`. New projects created with `takt init` default to `false` (quiet behavior); existing repos are unaffected until an operator edits their `.takt/config.yaml`.

### Cleaning bead-state history in an existing repo

To stop accumulating `[bead]` commits in an existing repo and optionally remove the ones already there:

1. Set `common.commit_bead_state: false` in `.takt/config.yaml` and commit the change.
2. Append `.takt/beads/` to `.gitignore` and commit.
3. Run `git rm -r --cached .takt/beads/` and commit — this untracks the bead-state directory from the index without deleting the files on disk.
4. *(Optional, destructive)* To purge the historical `[bead]` commits from the log entirely, use `git filter-repo` or an interactive rebase. This rewrites history and requires a force-push; it is out of scope for the `takt` tool itself.

`SchedulerConfig` includes a `serialize_within_feature_tree` flag (default: `false`). When set to `true`, the scheduler dispatches at most one bead at a time within each feature tree, even when multiple workers are available. Enable this for toolchains that cannot tolerate concurrent file access within a worktree — for example, Swift/Xcode/SPM projects where `Package.resolved` or the DerivedData cache is shared across all simultaneous builds. The trade-off is reduced parallelism: beads that could otherwise run concurrently in the same worktree are serialized, so overall cycle time increases.

Key functions in `config.py`: `load_config(root)`, `default_config()`, `config.backend(name)`, `config.allowed_tools_for(backend, agent_type)`.

## Fleet Manager

`takt-fleet` is a sibling CLI that coordinates work across multiple local takt projects. See [docs/fleet.md](docs/fleet.md) for full documentation.

```bash
# Register projects
uv run takt-fleet register /path/to/project-a --tag api
uv run takt-fleet register /path/to/project-b --name "backend" --tag api --tag prod

# Check health and bead counts across the fleet
uv run takt-fleet list
uv run takt-fleet summary --tag api

# Fan out a bead to all "api" projects, then run
uv run takt-fleet dispatch --title "..." --description "..." --tag api
uv run takt-fleet run --tag api --runner claude

# Watch live event stream
uv run takt-fleet watch --tag api --since 5m

# Query run history
uv run takt-fleet runs list --limit 10
uv run takt-fleet runs show FR-<id>
```

Registry: `~/.config/agent-takt/fleet.yaml` (XDG-aware).
Run logs: `~/.local/share/agent-takt/fleet/runs/` (one `FR-<8hex>.json` per run).

`takt-fleet serve [--host] [--port] [--allow-remote] [--poll-interval] [--demo] [--open]` runs a read-only web UI (live overview, activity feed, project page; SSE at `/api/stream`). It needs the `fleet-ui` extra (`uv sync --extra fleet-ui`), binds to `127.0.0.1` unless `--allow-remote` is given, and `--demo` serves generated data. Browser tests: `uv run playwright install chromium && uv run pytest tests/ -m ui`. See [docs/fleet.md](docs/fleet.md#takt-fleet-serve).

`takt-fleet summary` has a `SCHEDULER` column (`running`/`stale`/`idle`), and `takt-fleet scheduler-runs list` shows `takt run` invocations read from each project's `events.jsonl` — including runs not started by the fleet. `takt-fleet runs` covers only fleet-started `dispatch`/`run` commands. Event shapes and the active-run marker format are in [docs/events.md](docs/events.md).

**v0.1.0 scope**: local filesystem projects only; no cross-project spec management; `dispatch` creates beads but does not trigger execution.

## Version Tracking

`takt init` and `takt upgrade` write `.takt/version.json` to record the installed takt version and timestamp:

```json
{
  "takt_version": "0.x.y",
  "last_upgraded_at": "2026-04-17T14:00:00+00:00"
}
```

`takt summary` calls `check_version_drift()` at startup and emits a console warning when:

- `.takt/version.json` is missing — prompt: `"No .takt/version.json found. Run 'takt upgrade' to record the current version."`
- The recorded version is older than the installed version — prompt names both versions and suggests `takt upgrade`.

No warning is shown when versions match or when the repo version is ahead of the installed version. To clear a drift warning, run `takt upgrade` — it overwrites the file and records the current installed version.

## Multi-Worker CLI Output

`takt run --max-workers N` controls parallelism. Single-worker uses a `Spinner`; multi-worker uses `SpinnerPool` (N reserved terminal lines, ANSI cursor positioning). Both are thread-safe. Non-TTY falls back to line-by-line output.

After `takt run` completes, the CLI prints a cycle summary and emits a JSON block:

```json
{
  "started": ["B-abc...", ...],
  "completed": ["B-abc...", ...],
  "blocked": ["B-abc...", ...],
  "correctives_created": ["B-abc...", ...],
  "deferred_count": 3,
  "final_state": {"done": 2, "blocked": 1, "ready": 0, ...}
}
```

### Quiescence Loop and `--max-cycles`

Each `takt run` is a *scheduler run* (ID `SR-<8hex>`) that records `scheduler_run_started`, `scheduler_cycle_started/completed` and `scheduler_run_finished` events in `.takt/logs/events.jsonl` and keeps an active marker in `.takt/runs/active/`. The finished event's `exit_reason` mirrors the exit conditions below (`quiescence`, `max_cycles`) plus `interrupted`, `terminated`, `error` and `crashed`. See [docs/events.md](docs/events.md) for the full event catalog, the run-context rule and the marker format.

`takt run` does not stop after one pass — it loops until the scheduler has nothing left to dispatch. Each iteration is one *cycle*; the loop exits when a cycle dispatches zero beads.

**Exit conditions:**

- **Quiescence**: A cycle finds no ready beads to dispatch. This is the normal completion path.
- **Deferred beads only**: If all remaining ready beads have unsatisfied dependencies, the scheduler also dispatches nothing and the loop exits. These beads require operator intervention — takt does not spin waiting for them to unblock.
- **`--max-cycles` reached**: The `--max-cycles N` flag caps the number of cycles (default: 50). When the cap is hit the loop stops with a warning even if work remains. Pass `--max-cycles 0` (or any negative value) for an unbounded run.

```bash
uv run takt --runner claude run                      # run to quiescence, up to 50 cycles
uv run takt --runner claude run --max-cycles 10      # stop after at most 10 cycles
uv run takt --runner claude run --max-cycles 0       # truly unbounded — run until quiescence
```

## Conventions

- Guardrail templates are **mandatory**. Missing `templates/agents/{agent_type}.md` fails the bead with `FileNotFoundError`.
- Bead metadata is authoritative; always read/write through `RepositoryStorage`.
- Execution history is append-only (audit trail). A `git_commit_failed` event is recorded when a git auto-commit in `_git_commit_bead` fails — the bead JSON is still persisted to disk so no state is lost. If nothing is staged after `git add` (bead content unchanged), the commit is silently skipped — no event is recorded. Deletion commits log only (no event appended, since the bead file no longer exists). A `dependency_resolution_error` event is appended — and a `logger.warning` emitted with `exc_info=True` — when a dependency lookup throws in `_dep_is_done` (`core.py`) or `_load_dep_handoffs` (`execution.py`); the affected bead is immediately persisted so the error appears in its audit trail. For `_dep_is_done`, the event is only appended when the optional `depending_bead` argument is supplied (callers in the dependency-deferral path pass the bead; callers that only need the boolean do not).
- Operator status updates are restricted: developer beads cannot be manually marked `done` (must go through scheduler to trigger followups).
- File-scope conflicts are checked statically at schedule time. Overlapping `expected_files`/`expected_globs` between in-progress beads in the same feature tree cause blocking.
- **Branch naming**: `feature/{feature_root_id.lower()}` (e.g. `B-a7bc3f91` → `feature/b-a7bc3f91`).
- **Worktree paths**: `.takt/worktrees/{feature_root_id}` (not lowercased). The path is **deterministic** — derive it from the feature root ID rather than running `ls .takt/worktrees/` to discover it. If you have a feature root `B-a7bc3f91`, its worktree is `.takt/worktrees/B-a7bc3f91/`. Agents and operators should not need to enumerate the worktrees directory; if you find yourself reaching for `ls .takt/worktrees/`, you almost certainly have the feature root ID already and can construct the path directly.
- **Bead state exclusion**: Bead state isolation uses two layers. (1) `_write_worktree_exclude` writes `.takt/beads/` to `.git/worktrees/<name>/info/exclude` when a feature worktree is created, hiding untracked bead files from `git status` for operator ergonomics. (2) `WorktreeManager.commit_all()` enumerates changed paths via `git status --porcelain=v1` and filters out any `.takt/beads/` entries before staging, so worker commits never include bead state files regardless of whether `.takt/beads/` is gitignored. Bead state files remain tracked in the feature branch index (inherited from main); isolation is achieved only at the staging layer. The `.gitattributes` rule `.takt/beads/** merge=ours` provides an additional safety net, and `WorktreeManager.merge_main_into_branch()` plus `merge_branch()` now enforce that policy explicitly by auto-resolving any `.takt/beads/` merge conflicts in favor of the current branch before completing the merge. In practice that means preflight merges keep the feature branch's bead snapshot, while final merges on `main` keep `main`'s bead snapshot; the fallback only commits automatically when every remaining conflict is under `.takt/beads/`. `merge_main_into_branch` additionally guards against the "would be overwritten by merge" error: before merging, it saves and removes any untracked `.takt/beads/` files (those not in the git index) via `_save_and_remove_bead_files`, then restores them unconditionally in a `try/finally` block via `_restore_saved_bead_files` — so the feature worktree's local bead snapshot is preserved regardless of whether the merge succeeds or fails. Tracked bead files are left alone and flow through git's normal merge path. If no paths remain after filtering (e.g. when only `.takt/beads/` files changed), `commit_all` returns `None` without attempting a commit. **Finalize-time path stripping**: `BeadFinalizer.finalize()` and `_handle_recovery_completion()` both call `_strip_bead_state_paths()` as a defensive safety net, removing any path starting with `.takt/beads/` before the lists are written to the bead JSON and handoff summary. This prevents bead-state noise from inflating every bead record and propagating through followup scope population. When `common.commit_bead_state` is `false`, `_git_commit_bead` and `_git_commit_bead_deletion` are no-ops; the worktree-exclude and `merge=ours` mechanisms remain active and are still useful for repos that keep the flag on.
- **Bead ID allocation**: Root beads: `B-{first 8 hex chars}`. Child beads append suffixes (`B-abc12def-test`, `B-abc12def-review`).
- **Bead sorting**: By creation timestamp (first `execution_history` entry), falling back to bead ID on tie.
- **Prefix resolution**: `RepositoryStorage.resolve_bead_id(prefix)` resolves partial IDs; raises `ValueError` on zero or multiple matches.

## Testing

Tests run via pytest with `FakeRunner` and `OrchestratorTests` from `tests/helpers.py` mocking agent execution. The scheduler tests are split across `test_scheduler_core.py`, `test_scheduler_execution.py`, `test_scheduler_finalize.py`, `test_scheduler_followups.py`, and `test_scheduler_beads.py`. CLI command tests are split across dedicated `test_cli_*.py` files (`test_cli_bead.py`, `test_cli_merge.py`, `test_cli_run.py`, `test_cli_telemetry.py`, and others); `test_orchestrator.py` covers the remaining integration tests (planner, TUI, prompts, storage). Run with:

```bash
uv run pytest tests/ -n auto -q
```

## No Manual Code Changes

This project is self-hosting — all code changes go through beads, including bug fixes and hotfixes. Do not edit source files directly. Create a bead, let the system implement it, and merge via the normal pipeline. The only exceptions are CLAUDE.md, config files, and spec files.

## Running Commands

All commands must be prefixed with `uv run`. This is the only supported way to run the orchestrator and tests:

```bash
uv run takt ...                             # any takt command
uv run pytest tests/ -n auto -q            # run tests
```

Do not invoke `takt` or `python` directly without `uv run`.

## Working with Beads

Always use the CLI to query bead state — do not read `.takt/beads/*.json` files directly:

```bash
uv run takt bead show <id>          # single bead details (JSON)
uv run takt bead show <id> --field status          # project a single field
uv run takt bead show <id> --field handoff_summary.completed  # dotted path
uv run takt bead show <id> --field execution_history[-1].event  # array index
uv run takt bead history <id>       # formatted execution_history log
uv run takt bead list --plain       # all beads as table
uv run takt bead list --status in_progress --plain         # filter by status
uv run takt bead list --status ready --status blocked --plain  # OR within --status
uv run takt bead list --agent tester --plain               # filter by agent type
uv run takt bead list --feature-root <id> --plain          # filter by feature tree
uv run takt bead list --status ready --agent tester --feature-root <id> --plain  # combined
uv run takt bead graph              # Mermaid diagram of all beads
uv run takt bead graph --feature-root <id>  # scoped to one feature
uv run takt bead graph --output graph.md    # write diagram to file
uv run takt summary                 # counts + next actionable beads
uv run takt summary --feature-root <id>  # scoped to a feature
uv run takt bead delete <id>        # delete a bead (open/ready/blocked only)
uv run takt bead delete <id> --force  # delete regardless of status
```

`bead delete` enforces: bead must exist, have no children, and be in a deletable status (`open`, `ready`, `blocked` without `--force`; `in_progress`, `done`, `handed_off` require `--force`). Deleting a feature root bead also removes the associated Git worktree and feature branch. Artifact directories (`.takt/agent-runs/<id>/`, `.takt/telemetry/<id>/`) are removed. A `bead_deleted` event is appended to `.takt/logs/events.jsonl`.

### Field projection on `bead show`

`takt bead show <id> --field PATH` projects a single field from the bead JSON using a dotted path with bracket-style array indexing:

```bash
uv run takt bead show <id> --field status
uv run takt bead show <id> --field block_reason
uv run takt bead show <id> --field handoff_summary.completed
uv run takt bead show <id> --field handoff_summary.verdict
uv run takt bead show <id> --field handoff_summary.assumptions   # list of {statement, rationale, scope}
uv run takt bead show <id> --field handoff_summary.criteria_status  # list of {index, criterion, status, evidence}
uv run takt bead show <id> --field execution_history[-1].event   # last event
uv run takt bead show <id> --field expected_files[0]
```

Scalar values (`str`, `int`, `float`, `bool`) print as bare values with a newline (`bool` is lowercased: `true`/`false`). Lists and dicts print as pretty JSON (indent=2). A `null` or empty-string field (e.g. `block_reason` on a never-blocked bead) prints an empty line and exits zero — this is not an error. A path that does not exist exits non-zero with `field not found: <path>` on stderr.

### Execution history: `bead history`

`takt bead history <id>` prints a formatted, chronological view of the bead's `execution_history` — the canonical way to inspect lifecycle events without parsing raw JSON:

```bash
uv run takt bead history <id>                         # all events, default format
uv run takt bead history <id> --limit 5               # last 5 entries
uv run takt bead history <id> --event failed          # filter to a specific event type
uv run takt bead history <id> --event failed --event retried  # OR across event types
uv run takt bead history <id> --json                  # raw execution_history as JSON array
uv run takt bead history <id> --plain                 # pipe-friendly, no truncation
```

Default output is one line per entry, timestamp truncated to seconds:

```
[2026-05-05T07:40:01] created            Bead created
[2026-05-05T08:02:51] skills_loaded      Loaded 6 skill(s) for isolated execution
[2026-05-05T08:02:51] started            Worker started
[2026-05-05T08:17:53] failed             Worker execution failed: Agent timed out
```

`--plain` suppresses summary column truncation for pipe-friendly use. `--json` emits the raw `execution_history` array. `--event` is repeatable with OR semantics. Partial bead IDs resolve the same way as other `bead` subcommands.

### Filtering `bead list`

`takt bead list` supports four filter flags that combine AND-wise:

| Flag | Values | Semantics |
|---|---|---|
| `--status STATUS` | `open`, `ready`, `in_progress`, `done`, `blocked`, `handed_off` | Repeatable; OR within `--status` |
| `--agent AGENT` | `planner`, `developer`, `tester`, `documentation`, `review`, `recovery` | Repeatable; OR within `--agent` |
| `--feature-root <id>` | any bead ID or prefix | Single value; restrict to one feature tree |
| `--label LABEL` | any string | Repeatable; AND semantics (all labels must match) |

```bash
# All in-progress beads
uv run takt bead list --status in_progress --plain

# Ready or blocked beads tagged urgent
uv run takt bead list --status ready --status blocked --label urgent --plain

# Tester beads that are ready, scoped to a feature tree
uv run takt bead list --agent tester --status ready --feature-root B-9472cbcc --plain

# All beads in a feature tree
uv run takt bead list --feature-root B-9472cbcc --plain
```

Invalid `--status` or `--agent` values exit non-zero with a message listing the allowed set.

### Labels

Beads support free-form string labels for grouping and filtering.

```bash
# Create a bead with one or more labels
uv run takt bead create --agent developer --title "My task" --description "..." --label urgent --label api

# Add labels to an existing bead (idempotent — safe to repeat)
uv run takt bead label <id> urgent api

# Remove a single label
uv run takt bead unlabel <id> urgent

# Filter bead list to beads carrying ALL specified labels
uv run takt bead list --label urgent --label api
```

Labels are stored as a `list[str]` on the `Bead` model. Adding a label that is already present is a no-op. The `--label` filter on `bead list` requires every specified label to match (AND semantics).

---

## Creating a spec

Use `uv run takt spec` to manage the spec lifecycle (`init`, `create`, `list`, `show`, `set`, `migrate`, `remove`, `validate`); the "skill-spec-management" skill wraps these commands. Do not move spec files or edit managed frontmatter fields by hand. See [docs/documents.md](docs/documents.md).

When a skill has been created, teh following sections are strongly recommended to be part of it:

1. **Objective** — One paragraph: what problem this solves and why it matters
2. **Problems to Fix** — Numbered list of specific issues, with current state described concretely
3. **Changes** — What to build: new files, modified files, new behaviours. Be prescriptive — include function signatures, field names, config keys, CLI flags where known
4. **Files to Modify** — Table: file path → what changes
5. **Acceptance Criteria** — Bullet list of verifiable conditions the implementation must satisfy
6. **Pending Decisions** — Any open questions that must be resolved before planning. Mark resolved decisions inline (strikethrough + resolution)

---

## Planning a Spec (Persisting Beads)

The `takt plan` command supports four modes via mutually exclusive flags:

| Mode | Flag | Calls LLM | Persists beads |
|---|---|---|---|
| Dry-run | _(none)_ | yes | no |
| Persist | `--write` | yes | yes |
| Save only | `--output FILE` | yes | no — writes plan JSON to FILE |
| Promote | `--from-file FILE` | no | yes — reads plan JSON from FILE |

```bash
# Dry run — calls the LLM, prints plan JSON, does NOT create beads
uv run takt plan specs/drafts/my-spec.md

# Persist — creates beads in storage (specs are no longer ingested into memory; use `takt spec search`)
uv run takt plan --write specs/drafts/my-spec.md

# Save plan to file for review — calls the LLM but does NOT create beads
uv run takt plan --output /tmp/my-plan.json specs/drafts/my-spec.md

# Promote a saved plan — creates beads from FILE without calling the LLM
# spec_file argument is not required when using --from-file
uv run takt plan --from-file /tmp/my-plan.json
```

**Scenario coverage check**: when the spec contains a `## Requirements` section, `--write` and `--from-file` refuse to persist a plan that leaves a spec scenario without a matching tester acceptance criterion (`Scenario: <capability> / <requirement> / <scenario>`). Pass `--allow-uncovered-scenarios` to downgrade this to a warning. `--output` records `spec_path` in the plan JSON so `--from-file` can run the same check later (skipped with a notice when `spec_path` is absent or missing on disk). See *Acceptance criteria accounting* under Key Concepts.

**Staged planning workflow** — generate once, review, then promote:
1. Run with `--output FILE` to save the plan JSON to disk.
2. Inspect (and optionally edit) the saved file.
3. Run with `--from-file FILE` to create beads from the reviewed plan.
4. Delete the plan file after promoting — the operator is responsible for cleanup; takt does not remove it automatically.

**Always use `--write` or `--from-file` to persist beads.** Without one of these flags, the planner output is printed but no beads are created.

After persisting, use `takt spec` to transition the spec to `planned`:

```bash
uv run takt spec set status planned spec-a3f19c2b
```

Then commit both the beads and the spec status change together.

---

## Checking Spec / Bead Status

```bash
# Overall counts
uv run takt summary

# Scoped to one feature
uv run takt summary --feature-root <bead_id>

# All beads as table
uv run takt bead list --plain

# Find the feature root ID for a spec
uv run takt bead list --plain | grep -i "<spec keyword>"
```

To find which bead corresponds to a spec, search by title keyword. The feature root bead (where `bead_id == feature_root_id`) is the top-level planner bead.

---

## Moving a Spec to Done

Conditions that must ALL be true:
1. `uv run takt summary --feature-root <id>` shows `ready=0, in_progress=0, blocked=0`
2. The feature branch has been merged to main via `takt merge <id>`
3. Tests pass on main

Then use `takt spec` to transition the spec:

```bash
uv run takt spec set status done spec-a3f19c2b
git add specs/
git commit -m "Move my-spec to done/ after merge"
```

If the spec has a `## Requirements` section, `set status done` validates and merges its requirement deltas into `specs/current/<capability>.md` before moving the spec. If any delta is invalid, the command exits 1 and the spec stays where it is — fix the errors (run `uv run takt spec validate <spec>` to see them) and retry. `git add specs/` picks up both the moved spec and any updated capability files under `specs/current/` in the same commit.

---

## Merging a Feature

Use `takt merge`, never `git merge` directly:

```bash
uv run takt merge <bead_id>
```

This does:
1. Merges `main` into the feature branch (conflict check)
2. If conflict: creates a `merge-conflict` bead, exits with instructions
3. Runs `config.common.test_command` (currently: `uv run pytest tests/ -n auto -q`)
4. If tests fail: creates a `merge-conflict` bead, exits with instructions
5. If all clear: prints a pre-merge summary, writes an audit snapshot, runs `git merge --no-ff` into main, then records a merge record on the feature root bead

**Approver requirement:** every merge records who approved it. The approver is `--approver "Name <email>"` if given, otherwise git `user.name`/`user.email`. If neither is available, `takt merge` exits 1 with `cannot determine approver; set git user.name or pass --approver` before doing anything else.

**Pre-merge summary:** after the gates pass, `takt merge` prints a condensed summary (beads, gates, assumptions, criteria, test gate/preflight, approver). Structural assumptions, unmet criteria and skipped/unconfigured gates are highlighted as warnings. It is informational only and never prompts.

**Merge record and audit snapshot:** the full audit report is written to `.takt/audits/<feature_root_id>/<timestamp>.json` and `.md`. After a successful merge, an entry is appended to `metadata.merge_records` on the feature root bead (approver, SHAs, gate outcomes, snapshot path and SHA-256), and a `feature_merged` event is logged. Gate failures log `merge_gate_failed`. See [docs/audit.md](docs/audit.md).

If a merge-conflict bead is created, run the scheduler then retry:
```bash
uv run takt --runner claude run --max-workers 4
uv run takt merge <bead_id>  # retry
```

**Flags:**
- `--skip-rebase` — skip the main-into-feature sync step
- `--skip-tests` — skip the test gate
- `--approver "Name <email>"` — record this approver instead of the git identity

**IMPORTANT — no manual intervention without explicit user authorisation:**
Never resolve merge conflicts, run `git merge`, or manipulate worktrees manually unless the user has explicitly asked you to. If `takt merge` creates a merge-conflict bead, let the scheduler resolve it — that is exactly what the system is designed for. Manual git operations bypass the pipeline, corrupt state, and create harder problems than the ones they fix. The system is self-hosting and capable of resolving its own conflicts. Be patient and let it.

---

## Common Mistakes to Avoid

- **Running `takt plan` without `--write` or `--from-file`** — looks like it worked but nothing is persisted
- **Leaving plan files on disk after `--from-file`** — takt does not clean up the JSON file; delete it manually once beads are created
- **Moving spec to `planned/` before beads exist** — confusing if beads are later found missing
- **Moving spec to `done/` before merging** — spec says done but code isn't on main
- **Using `git merge` instead of `takt merge`** — bypasses rebase + test gate
- **Manually resolving merge conflicts without user authorisation** — let the scheduler handle merge-conflict beads; manual git operations corrupt state
- **Using `mv` to move spec files** — use `uv run takt spec set status <value> <spec>` instead to keep frontmatter and filesystem in sync
- **Creating beads inside an already-merged feature tree** — those beads need their own merge cycle; use standalone beads (no `--parent-id`) for fixes to merged features
