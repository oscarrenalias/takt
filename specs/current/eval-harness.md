# eval-harness

## Requirement: Isolated sandbox per run
<!-- source: spec-4cc48378 -->
The harness SHALL execute every run in a freshly created sandbox project outside the repository and MUST NOT read or write the operator's `.takt/` state or memory database.

### Scenario: Inherited memory DB variable is ignored
- **WHEN** the harness is started with `AGENT_MEMORY_DB` pointing at the repository's `.takt/memory/memory.db`
- **THEN** the run's takt processes use the sandbox's own `memory.db`
- **AND** the repository's `memory.db` is unchanged after the run

### Scenario: Sandbox inside the repository is rejected
- **WHEN** `sandbox.assert_isolated` is called for a sandbox whose root is under the repository root
- **THEN** the run ends with status `harness_error` and no agent is started

### Scenario: Generated config round-trips through takt
- **WHEN** the sandbox `.takt/config.yaml` is generated for a configuration with runner `claude` and model `claude-opus-5-5`
- **THEN** `agent_takt.config.load_config` on the sandbox returns `default_runner == "claude"`, `scheduler.max_corrective_attempts == 0`, `scheduler.max_transient_retries == 0`, the effective guardrail directory as `templates_dir`, the configured model, and a non-empty backend binary

## Requirement: Configurations with fingerprints
<!-- source: spec-4cc48378 -->
The harness SHALL apply each configuration's guardrail overlay, models, runner and config overrides to the sandbox and MUST record a fingerprint that changes whenever any of them changes.

### Scenario: Overlay overrides a single guardrail
- **WHEN** a configuration's overlay contains only `developer.md`
- **THEN** the sandbox guardrail directory contains the overlay's `developer.md` and the checked-in versions of every other template

### Scenario: Model override derives a new configuration
- **WHEN** `run.py` is invoked with `--config baseline --model claude-opus-5-5`
- **THEN** runs are recorded under configuration `baseline@claude-opus-5-5` with a fingerprint different from `baseline`

## Requirement: Only fixture beads execute
<!-- source: spec-4cc48378 -->
When a fixture sets `followups: false`, the harness SHALL execute exactly the fixture's beads and MUST NOT create follow-up, corrective or recovery beads.

### Scenario: Developer bead completes without children
- **WHEN** a fixture with one developer bead and `followups: false` completes
- **THEN** the sandbox contains no `-test`, `-docs`, `-review`, `-corrective` or `-recovery` beads

### Scenario: Failed bead creates no corrective or recovery
- **WHEN** a fake runner returns a failure without structured output for the only bead of a fixture with `followups: false`
- **THEN** the bead ends `blocked`, no `-recovery` or `-corrective` bead exists, and `RunResult.status` is `agent_blocked`

### Scenario: Seed and run beads share one feature tree
- **WHEN** a fixture has one seed done developer bead, one run review bead and a `branch_patch`
- **THEN** both beads share the same `feature_root_id` and the review bead runs on the feature branch containing the `branch_patch` commit

## Requirement: Hidden checks
<!-- source: spec-4cc48378 -->
The harness SHALL keep a fixture's hidden checks outside the sandbox during the run and MUST evaluate them only against the final state after the run.

### Scenario: Hidden test is invisible to the agent
- **WHEN** a fixture declares `checks.hidden_tests`
- **THEN** the hidden test file does not exist anywhere in the sandbox while beads run
- **AND** `outcome.hidden_tests_pass` reflects the result of running it against the final state

## Requirement: Memory usage scoring
<!-- source: spec-4cc48378 -->
The memory scorers SHALL detect memory, spec and ADR searches from trace tool calls regardless of how the takt command is written and MUST report whether a search returned the planted fact.

### Scenario: Search through TAKT_CMD is detected
- **WHEN** a trace contains a Bash tool call `$TAKT_CMD memory search "csv export" --namespace global` whose result excerpt contains a planted marker
- **THEN** `memory.searched` and `memory.found_planted` are true

### Scenario: Search through the expanded takt shim is detected
- **WHEN** a trace contains a Bash tool call `/tmp/takt-shims-501/takt-ab12cd34 adr search "money rounding"`
- **THEN** `memory.searched` is true

### Scenario: Planted marker beyond the truncated excerpt
- **WHEN** a search's `result_excerpt` (1000 characters) lacks the planted marker but the full tool result in `raw.jsonl` for the same `call_id` contains it
- **THEN** `memory.found_planted` is true

### Scenario: Search after first edit
- **WHEN** a trace's first Edit tool call precedes its first `adr search` call
- **THEN** `memory.searched` is true and `memory.searched_before_edit` is false

## Requirement: Reports and history
<!-- source: spec-4cc48378 -->
The harness SHALL render per-configuration rates with 95% Wilson intervals and deltas against the baseline configuration, and with `--record` MUST write per-suite, per-configuration history summaries that `report.py --compare` can diff.

### Scenario: Report excludes harness errors from rates
- **WHEN** a results directory contains 3 `ok` runs and 1 `harness_error` run for the same configuration and fixture
- **THEN** the rates for that configuration are computed over 3 runs and the harness error is listed in a separate section

### Scenario: Compare two history summaries
- **WHEN** `report.py --compare A.json B.json` is run on two summaries for the same suite
- **THEN** it prints each metric's value in A and B and the delta
