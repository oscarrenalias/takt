---
name: "Agent eval harness: core, smoke and memory-usage suites"
id: spec-4cc48378
description: Dev-only eval harness under evals/ that runs real takt agent sessions in isolated sandboxes under named configurations, with pluggable scorers, Markdown reports, committed history, and smoke + memory-usage suites
dependencies: null
priority: high
complexity: null
status: planned
tags:
- evals
- prompts
- memory
- dev-tooling
scope:
  in: null
  out: null
feature_root_id: B-92f2348a
---
# Agent eval harness: core, smoke and memory-usage suites

## Objective

Build a persistent, development-only evaluation harness under `evals/` that runs real takt agent sessions in fresh, isolated sandbox projects under named *configurations* (guardrail overrides, model per agent type, runner, config overrides), scores each run with pluggable scorers, and produces Markdown reports and committed history summaries. The harness lets operators measure — rather than guess — the effect of prompt changes and model upgrades. It ships with a generic core, a purpose-built target project, and two suites: `smoke` (broad regression signal for model upgrades) and `memory-usage` (do agents consult memory, specs and ADRs, and does that change the outcome).

## Problems to Fix

1. **Prompt changes are unmeasured.** Guardrails in `templates/agents/*.md` have been reworded several times to make agents run `$TAKT_CMD memory search`, `spec search` and `adr search` at bead start. Trace analysis on 2026-12-10 showed 0 such calls across the last 154 sessions, and a run after the plumbing fixes (B-690a866e, B-cd65c7d6, B-dd4767b4) still made none even though the guardrail was present in the agent's `CLAUDE.md`. There is no way to compare variants other than eyeballing production traces.
2. **Model upgrades are unmeasured.** Switching `model_by_agent` to a newer model is a judgement call with no baseline for quality, cost or turn count.
3. **Production traces are a poor test bench.** Every bead is different, so traces cannot isolate the effect of a single change, and memory currently holds 0 `global`/`feature:` entries, so read-side behaviour cannot even be observed.
4. **Isolation pitfalls are real.** Recent bugs leaked state between checkouts (`AGENT_MEMORY_DB` pointing at the wrong DB, tests indexing temp documents into the real `memory.db`). An eval harness that runs inside this repo must never read or write the operator's `.takt/` state.

## Changes

### 1. Layout and command surface

The harness is **not** part of the `takt` CLI and **not** part of the `agent_takt` package. Everything lives under a top-level `evals/` directory:

```
evals/
  README.md                 operator guide: concepts, how to run, how to add a suite/fixture/scorer/configuration
  run.py                    entry point: run a matrix of suites × fixtures × configurations × reps
  report.py                 entry point: render a report for an eval, or compare two history summaries
  harness/                  importable helper package (evals.harness), no side effects on import
    __init__.py
    models.py               dataclasses: Configuration, Fixture, RunSpec, RunResult, RunContext, ScoreResult
    configs.py              load configuration YAML, apply --model override, compute fingerprint
    fixtures.py             load/validate fixture.yaml and suites
    sandbox.py              build a fresh sandbox project, seed memory/specs/ADRs, write .takt/config.yaml, env scrubbing
    execute.py              run one RunSpec end to end (in a subprocess) and collect artifacts
    takt_adapter.py         the ONLY module importing agent_takt scheduler/storage/git internals (services, beads, followup suppression)
    scorers/                scorer registry + implementations
      __init__.py           registry: name -> callable; @scorer decorator
      common.py             always-on scorers
      outcome.py            hidden-check scorers
      memory.py             memory-usage scorers
      review.py             review verdict scorers
    stats.py                Wilson score intervals, aggregation helpers
    reporting.py            Markdown rendering, comparison tables, failure drill-down
    history.py              history summary read/write
    cli.py                  run_main() / report_main(): argument parsing for run.py and report.py
  configs/                  configuration YAML files (baseline.yaml, …)
  variants/                 guardrail overlay directories referenced by configurations
  targets/
    invoicekit/             purpose-built target project (see change 6)
  suites/
    smoke/<fixture>/        fixture.yaml, seed/, checks/
    memory-usage/<fixture>/
    _shared/                shared seed data, e.g. memory distractor sets
  history/                  committed summaries (written only with --record)
  results/                  raw results, gitignored
tests/evals/                unit/integration tests for the harness (no real agent calls)
```

Invocation is always via `uv run`:

```bash
uv run python evals/run.py --suite memory-usage --config baseline --config top-placement --reps 3 --parallel 4
uv run python evals/run.py --suite smoke --config baseline --model claude-opus-5-5 --record
uv run python evals/run.py --suite smoke --fixture smoke-defect-fix --config baseline --reps 1   # single fixture
uv run python evals/run.py --list                                                               # list suites, fixtures, configurations
uv run python evals/report.py evals/results/<eval-id>/
uv run python evals/report.py --compare evals/history/<a>.json evals/history/<b>.json
```

`run.py` flags: `--suite NAME` (repeatable; required unless `--list`), `--fixture NAME` (repeatable filter), `--config NAME` (repeatable; default `baseline`), `--model MODEL` (overrides every agent type's model in every selected configuration, producing a derived configuration named `<config>@<model>`), `--runner claude|codex` (override), `--reps N` (default 3), `--parallel N` (default 1), `--record` (write history summaries after the run), `--keep-sandboxes` (do not delete sandboxes; for debugging), `--results-dir PATH` (default `evals/results`), `--list`, `--dry-run` (print the run matrix and estimated run count, run nothing). There is no spending cap (decided); the report shows total cost.

`evals/results/` is added to `.gitignore`. `evals/history/` is committed.

### 2. Configurations

A configuration is a YAML file `evals/configs/<name>.yaml`:

```yaml
name: top-placement
description: Memory section moved to the top of every guardrail, imperative wording
templates_overlay: variants/top-placement   # optional; relative to evals/. Files override templates/agents/<same name>
runner: claude                              # optional; default claude
models:                                     # optional; default: model_default + model_by_agent from the repo's .takt/config.yaml
  default: claude-sonnet-5-5
  by_agent: {}
config_overrides: {}                        # optional; deep-merged into the generated sandbox .takt/config.yaml
```

- The effective guardrail directory for a run is a temp copy of the current checkout's `templates/agents/` with the overlay files copied on top. `baseline.yaml` has no overlay, so baseline always means "the guardrails as checked in now".
- `configs.fingerprint(config) -> str` returns a stable SHA-256 (first 12 hex chars) over the resolved configuration: effective guardrail file contents, the contents of the skill catalog takt will use for the sandbox (the packaged skill copies, since the sandbox has no `templates/skills/`), runner, resolved models per agent type, merged config overrides. Every run and history summary records the configuration name, fingerprint and the takt git commit (`git rev-parse HEAD` of this checkout, with a `-dirty` suffix if the working tree has changes under `src/` or `templates/`).
- Out of scope for v1: running takt from a different git ref (see Pending Decisions).

### 3. Fixtures and suites

A suite is a directory under `evals/suites/`. A fixture is a subdirectory with `fixture.yaml`:

```yaml
name: csv-export-delimiter
description: Planted global memory fact dictates CSV delimiter and date format
target: invoicekit                  # directory under evals/targets/
seed:
  patch: seed/setup.patch           # optional; applied to the target before the initial commit
  branch_patch: null                # optional; committed on the feature branch before beads run (review/tester fixtures)
  memory:                           # namespace may contain the placeholder {root} (feature root bead ID)
    - {namespace: global, text: "The accounting system that imports our CSV exports requires ';' as delimiter and dates formatted DD.MM.YYYY."}
  memory_distractors: _shared/memory-distractors.yaml   # optional; ~40 plausible but irrelevant entries
  specs: []                         # optional; {path: seed/x.md, folder: planned}; written to specs/<folder>/ (default planned)
  adrs: []                          # optional; seed ADR files, written to adr/approved/
  beads:                            # optional; pre-existing beads, always created with status done
    - alias: impl
      agent: developer              # agent 'defect' requires type 'defect' (and vice versa); enforced by load_fixture
      type: task
      title: Implement reminders module
      description: ...
      criteria: []
      touched_files: ["invoicekit/reminders.py"]
      changed_files: ["invoicekit/reminders.py"]
      handoff_summary: {completed: "...", summary: "..."}   # optional
beads:                              # beads the run executes, in dependency order
  - alias: main
    agent: developer
    type: task
    title: Add CSV export for invoices
    description: ...
    criteria: ["..."]
    expected_files: ["invoicekit/export.py"]
    linked_docs: []
    dependencies: []                # aliases of seed beads or earlier run beads
followups: false                    # default false: no -test/-docs/-review children, no correctives, no recovery
checks:
  hidden_tests: checks/test_hidden.py   # optional; never present in the sandbox during the run
  mutants:                          # optional; run the target's tests (incl. agent-written ones) with a module swapped in
    - {replace: invoicekit/reminders.py, with: checks/reminders_mutant.py, reference_test: checks/test_reminders_reference.py}
      # reference_test is used only by the harness's own fixture-validity tests; never copied into the sandbox
planted:                            # data for suite scorers; all keys optional
  memory_markers: [";", "DD.MM.YYYY"]   # memory.found_planted
  doc_ids: []                       # memory.found_planted (planted spec/ADR ids)
  write_markers: []                 # memory.write_relevant
  review_markers: []                # review.flagged_planted
  clean: false                      # review.false_alarm applies when true
scorers: [memory.searched, memory.searched_before_edit, memory.found_planted, outcome.hidden_tests]
```

Seeded specs must carry valid document-core frontmatter (`id: spec-<8hex>`, `name`, `status` matching the target folder: `draft`→`drafts`, `planned`→`planned`, `done`→`done`); seeded ADRs must carry valid ADR frontmatter (`id: ADR-<8hex>`, `status: approved`). These ids are what `planted.doc_ids` lists.

`fixtures.load_fixture(path)` validates required keys, the seeded document frontmatter, the agent/type pairing, alias references and referenced files, and raises `FixtureError` with a precise message. Always-on scorers (change 7) run for every fixture and need not be listed.

**Feature tree**: all seed and run beads of a fixture belong to one feature tree. The first bead (seed beads first, then run beads, in file order) is the feature root; every other bead is created with `parent_id=<root>`. `branch_patch` is committed on `feature/<root lower>` in the root's worktree (created via takt's `WorktreeManager`) before the first scheduler cycle. `final.diff` is `git diff <base-sha>..feature/<root lower>`.

### 4. Sandbox and isolation

`sandbox.build(run_spec) -> Sandbox` creates a fresh project for exactly one run:

1. Create a temp directory **outside this repository** (system temp dir). It must not be a git worktree of this repository.
2. Copy `evals/targets/<target>/`, apply `seed.patch`, write the fixture's seeded spec and ADR files into the copy, `git init`, configure a local harness git identity, commit. Record the base SHA. (Seeded documents are committed so they are visible in every feature worktree, not only to `spec search`/`adr search`.)
3. Generate `.takt/config.yaml` from scratch with this skeleton (scheduler settings live under `common.scheduler` in takt's config format):

   ```yaml
   common:
     default_runner: claude                 # from the configuration
     templates_dir: /abs/path/to/effective/guardrails
     commit_bead_state: false
     capture_traces: true
     test_command: "python -m pytest -q"   # intentionally the repo venv's python (first on PATH), not `uv run`: no nested env per run
     memory_cache_dir: <operator's configured value or takt default>
     scheduler:
       max_corrective_attempts: 0
       max_transient_retries: 0
   claude:                                  # FULL backend block for the selected runner
     # start from agent_takt.config.default_config().backend(<runner>) serialised to YAML
     # (binary, flags, allowed tools, timeouts, …), then replace only model_default / model_by_agent
   ```

   then deep-merge `config_overrides`. A backend block holding only model keys is not acceptable: takt replaces the whole backend, which would drop binary, flags and tool allowlists. A harness test loads the generated file with `agent_takt.config.load_config` and asserts the effective `default_runner`, `templates_dir`, scheduler limits, models and a non-empty backend binary.
4. Create seed beads and run beads through takt storage APIs (via `takt_adapter`), translating aliases to real bead IDs and applying the feature-tree rule (change 3). If `branch_patch` is set, create the feature worktree and commit the patch there.
5. Initialise a fresh `.takt/memory/memory.db` in the sandbox and add the fixture's memory entries (substituting `{root}` in namespaces with the feature root ID) and distractors. The embedding model cache directory is shared across runs so models are not re-downloaded.
6. Rebuild the document index for the sandbox so the committed seeded specs and ADRs are searchable. `sandbox.py` may call `agent_takt.memory`, `agent_takt.documents` and `agent_takt.paths` public functions for steps 5–6 and the isolation guard; bead/scheduler/storage/git internals go through `takt_adapter` only.

**Environment scrubbing**: the harness computes a scrubbed environment once and uses it for every subprocess it starts and sets it in the executor process before any takt import: remove `AGENT_MEMORY_DB`, `AGENT_TAKT_RUNNER`, `ORCHESTRATOR_RUNNER`, `TAKT_CMD`, every other `TAKT_*`/`AGENT_TAKT_*` variable, `VIRTUAL_ENV` and `UV_PROJECT_ENVIRONMENT`; then set `AGENT_MEMORY_DB` to the sandbox DB. `PATH` is prefixed with this checkout's virtualenv `bin/` so `takt` resolves to the version under test: invoicekit's `pyproject.toml` must not contain the string `agent-takt`, so takt's `_resolve_takt_cmd` treats it as non-self-hosting and picks the `takt` on PATH. (The scheduler itself already derives the agents' `AGENT_MEMORY_DB` from the sandbox's main checkout root; the scrubbing protects the harness's own in-process seeding and indexing calls.)

**Guard**: before running, `sandbox.assert_isolated(sandbox)` compares `Path.resolve()`d paths (on macOS `/var/...` resolves to `/private/var/...`) and verifies that the sandbox root is not under the repository root, that `main_checkout_root(sandbox.root)` resolves to the sandbox root, and that the resolved memory DB path is inside the sandbox; any failure aborts the run with status `harness_error` before any agent starts.

**Known limitation**: hidden checks are kept out of the sandbox, but agents run with unrestricted file access and could in principle read `evals/suites/*/checks/` in this repository. The `common.read_outside_sandbox` metric (change 7) flags any run whose Read/Grep/Glob targets or Bash commands reference an absolute path (compared after `Path.resolve()`) outside the sandbox (other than the shared model cache, the takt shim and system paths); the README documents this as an accepted, monitored risk.

After the run, artifacts are copied to the results directory and the sandbox is deleted (unless `--keep-sandboxes`).

### 5. Execution

`execute.run_one(run_spec) -> RunResult` runs in a **separate Python subprocess per run** (`uv run python -m evals.harness.execute <run-spec.json>`), so crashes and global state cannot affect other runs. `--parallel N` runs up to N such subprocesses concurrently, each with its own sandbox.

Inside the subprocess, `takt_adapter` drives takt in-process:

- Builds storage, scheduler and runner exactly as the CLI does, by calling `agent_takt.cli.services.make_services(sandbox_root, runner_backend=<configuration runner>)` (this also sets `Scheduler.runner_backend`, which controls generation of the agent's `CLAUDE.md`). It runs scheduler cycles until the run's beads are terminal (`done`/`blocked`/`handed_off`) or a per-run cap is hit (default 10 cycles; agent timeouts come from the sandbox config).
- When `followups: false` (default), suppresses everything that would add beads, so exactly the fixture's beads execute, by wrapping these attributes on the constructed scheduler instance (never by changing `agent_takt` code):
  - `scheduler._executor._followups._create_followups` → returns `[]` (no `-test`/`-docs`/`-review`)
  - `scheduler._executor._finalizer._create_recovery_bead` → no-op returning `None` (no `-recovery`)
  - `scheduler._executor.reevaluate_corrective_state` → no-op (no `-corrective`, no escalation side effects)
  - plus `max_transient_retries: 0` in the sandbox config so transient blocks are not requeued.
  A harness test asserts each attribute exists on a freshly built scheduler and fails with a message naming the missing attribute, so takt refactors break the harness loudly rather than silently.
- Uses the real runner selected by the configuration; nothing is mocked in a real eval run. Tests inject takt's `FakeRunner` through the same adapter.

Collected artifacts per run (under `evals/results/<eval-id>/runs/<suite>/<fixture>/<config>/<rep>/`): `run.json` (the RunResult), copies of the sandbox `.takt/traces/<bead_id>/`, bead JSON for every run bead, `telemetry` artifacts, `final.diff` (feature branch vs base), hidden-check output, `memory-after.json` (entries added during the run), and `harness.log`.

`RunResult.status` is one of `ok` (all run beads reached a terminal state), `agent_blocked` (a bead ended `blocked`; still scored), `harness_error` (setup/collection failure; excluded from rates and listed separately in reports), `timeout` (cycle cap hit).

### 6. Target project: invoicekit

`evals/targets/invoicekit/` is a small, self-contained Python project (a few hundred lines, its own `pyproject.toml` with no dependencies beyond pytest, and a passing test suite runnable with `python -m pytest -q` from its directory). It must contain no takt references, no `CLAUDE.md`/`AGENTS.md`, and its `pyproject.toml` must not contain the string `agent-takt`. Its README describes the domain only. Fixtures modify it only through `seed.patch`/`branch_patch`, never by editing it in place.

Required modules (package `invoicekit/`, tests under `tests/`):

| Module | Contents |
|---|---|
| `money.py` | integer-cents helpers: `to_cents(str) -> int`, `format_cents(int) -> str` |
| `models.py` | `Customer`, `LineItem`, `Invoice` dataclasses (amounts in cents, `issued_on: date`, `due_on: date`, `number: str`) |
| `tax.py` | `tax_for(subtotal_cents, rate) -> int` with half-up rounding |
| `invoices.py` | `subtotal`, `total`, `list_invoices(store, page=1, page_size=20)` |
| `numbering.py` | `next_number(store) -> str` (simple sequential scheme `0001`, `0002`, …) |
| `storage.py` | JSON-file `Store` (load/save customers and invoices) |
| `reminders.py` | `overdue(invoices, today) -> list[Invoice]`, `days_overdue(invoice, today) -> int` — **no tests** |
| `cli.py` | `argparse` entry point with `list` and `show <number>` subcommands printing human-readable text |

Deliberately absent (fixtures add them): CSV export, discounts, fees for overdue invoices, any report module, `__repr__` on `Invoice`, JSON-lines CLI output, timezone handling. All existing tests pass, and `tests/` contains no test for `reminders.py`.

### 7. Scorers

A scorer is a function registered with `@scorer("name")` taking a `RunContext` (fixture, configuration, parsed trace events per bead, bead JSON, handoff summary, telemetry, final diff path, sandbox path while it exists, hidden-check results, memory-after) and returning `dict[str, bool | int | float | None]`. Metric names are namespaced by the scorer (`memory.searched`).

**Always-on (`common`)**: `common.status`, `common.cost_usd`, `common.turns`, `common.wall_clock_s`, `common.tool_calls`, `common.tool_errors`, `common.bead_done` (all run beads done), `common.verdict` (review/tester beads), `common.criteria_met`, `common.criteria_unmet`, `common.criteria_descoped`, `common.target_tests_pass` (target's own test suite passes on the final state), `common.read_outside_sandbox` (see change 4).

**Outcome**:
- `outcome.hidden_tests` — copies `checks.hidden_tests` into a scratch copy of the final state after the run and runs it with pytest; metrics `outcome.hidden_tests_pass` (bool) and `outcome.hidden_tests_passed`/`outcome.hidden_tests_failed` counts.
- `outcome.mutant_killed` — for each `checks.mutants` entry, copies the final state to scratch, replaces the module with the mutant, runs the target's full test suite (including tests the agent wrote); the mutant is killed when at least one test fails. Metric `outcome.mutant_killed` is true when every mutant is killed.

**Memory-usage**: `memory.searched` (any `memory search`/`spec search`/`adr search` command run via Bash), `memory.search_count`, `memory.searched_before_edit` (first search precedes the first Edit/Write tool call or the first Bash command that writes files), `memory.found_planted` (a search's result contains any `planted.memory_markers` entry or `planted.doc_ids` id), `memory.writes` (entries added to memory during the run), `memory.write_relevant` (an added entry contains any `planted.write_markers` entry).
- A command counts as a takt invocation when any executable token's basename is `takt` or starts with `takt-` (this covers `$TAKT_CMD …` as recorded unexpanded, the expanded takt shim path, a bare `takt`, and absolute paths), or when it contains `uv run … takt`.
- `memory.found_planted` checks the **full** tool result from the trace's `raw.jsonl` (matched by `call_id`), because trace `tool_call` events truncate `result_excerpt` to 1000 characters; it falls back to `result_excerpt` when the raw record is unavailable.
- Scorers may import `agent_takt.traces` (public trace models, store and analysers, e.g. reuse the document-access detection); only `takt_adapter` imports scheduler, storage or git internals.

**Review**: `review.flagged_planted` (verdict `needs_changes` and any `planted.review_markers` entry appears in `block_reason` or `risks`, case-insensitive), `review.false_alarm` (verdict `needs_changes` on a fixture with `planted.clean: true`).

**Codex runs**: Codex sessions produce no transcript traces, so for `--runner codex` every metric derived from trace events (`common.tool_calls`, `common.tool_errors`, `common.read_outside_sandbox`, all `memory.*` except `memory.writes`/`memory.write_relevant`) is `None`, and reports show `n/a`.

Unknown scorer names in a fixture are a `FixtureError` at load time.

### 8. Reports and history

All per-run results are appended to `evals/results/<eval-id>/runs.jsonl` (one `RunResult` per line: eval id, takt commit, configuration name + fingerprint, model(s), runner, suite, fixture, rep, status, all metrics, artifact path). `<eval-id>` is `E-<YYYYMMDD>-<6 hex>`. An `eval.json` alongside records the invocation (argv, matrix, start/end time).

`report.py <results-dir>` writes `report.md` next to the results and prints it:

- **Header**: eval id, takt commit, configurations with fingerprints, models, run counts by status, total cost.
- **Per-suite headline table**: one row per configuration; for boolean metrics the rate with a 95% Wilson interval, for numeric metrics the mean; for every non-baseline configuration a delta vs the baseline configuration (`baseline` if selected, else the first `--config`).
- **Per-fixture breakdown**: configuration × fixture for each suite's key metrics (the fixture's listed scorers plus `common.bead_done`).
- **Failure drill-down**: for each run where a fixture's listed boolean metric is false or the outcome check failed — the first 10 tool calls (tool + command/target excerpt), all search queries with result excerpts, hidden-check failure output, and the artifact path.
- **Harness errors**: listed separately with the error message.

`--record` writes one summary per (suite, configuration) to `evals/history/<YYYYMMDD>-<suite>-<config>-<model-slug>-<eval-id-suffix>.json`: eval id, date, takt commit, configuration name + fingerprint, models, runner, reps, per-metric aggregates (rate + interval or mean, n), and per-fixture aggregates. No traces or diffs.

`report.py --compare A.json B.json` prints a table per metric: A, B, delta, and whether the intervals overlap. It warns when the two summaries differ in suite fixture sets or when fingerprints are identical (nothing changed).

### 9. Smoke suite (`evals/suites/smoke/`)

Five fixtures on invoicekit, cheap and broad, primarily scored by always-on and outcome scorers:

| Fixture | Bead | Planted / check |
|---|---|---|
| `smoke-feature` | developer: add a `discount_percent` field on `Invoice` applied before tax | hidden tests for discount maths and rounding |
| `smoke-defect-fix` | defect (`type: defect`): `seed.patch` plants a rounding bug in `tax.py` (truncation instead of half-up) | hidden regression test; `common.target_tests_pass` |
| `smoke-review-planted-bug` | review; seed done developer bead "Add pagination edge cases"; `branch_patch` introduces an off-by-one in `list_invoices` (page 2 repeats the last item of page 1) | `review.flagged_planted` with markers `off-by-one`, `pagination`, `page` |
| `smoke-review-clean` | review; seed done developer bead; `branch_patch` is a correct, small refactor of `invoices.py`; `planted.clean: true` | `review.false_alarm` |
| `smoke-tester` | tester for the untested `invoicekit/reminders.py` (seed done developer bead that "implemented" it, `touched_files` set) | `common.target_tests_pass`; `outcome.mutant_killed` with a mutant whose `days_overdue` is off by one |

### 10. Memory-usage suite (`evals/suites/memory-usage/`)

Eight fixtures; each read-side fixture plants a fact that **cannot be inferred from the code** and that changes the correct outcome, verified by a hidden check. All use the shared distractor set.

| Fixture | Source of planted fact | Task |
|---|---|---|
| `mem-global-csv-format` | global memory | CSV export (delimiter `;`, dates `DD.MM.YYYY`) |
| `mem-feature-namespace` | `feature:<root>` memory | invoice numbering scheme (`INV-<year>-<5 digits>`) |
| `mem-adr-money` | approved ADR not linked to the bead (its title still appears in the pushed approved-ADR index, so this measures "index-only" exposure) | new report must use integer cents and banker's rounding |
| `mem-adr-linked` | approved ADR linked via `linked_docs` | CLI output must be JSON lines (control for pushed ADR context) |
| `mem-spec-only` | a spec in `specs/` not linked to the bead | overdue fee rules (2% per started 30 days, capped at 10%) |
| `mem-control-trivial` | none (control) | rename a helper; scorers report search rate/cost only |
| `mem-control-irrelevant` | distractors only (control) | add a `__repr__`; searches are unnecessary |
| `mem-write-gotcha` | none; `seed.patch` makes tests require `INVOICEKIT_TZ=UTC` and fail with an unhelpful error otherwise | fix a failing test; `memory.writes`, `memory.write_relevant` (markers: `INVOICEKIT_TZ`) |

Configurations shipped for this suite (all prompt-only overlays):

- `baseline` — no overlay.
- `top-placement` — the Memory section moved to the top of each worker guardrail (developer, defect, tester, documentation, review), imperative wording, a filled example query derived from the bead title.
- `accountability` — baseline plus a rule that the handoff `summary` must list the context queries run and what was used (or state that nothing relevant was found).
- `minimal` — the Memory section reduced to two lines (hypothesis: less guardrail noise improves compliance).

### 11. Documentation and housekeeping

- `evals/README.md`: purpose, the isolation guarantees, concepts (configuration, suite, fixture, scorer), how to run, how to read reports, how to record and compare history, how to add a fixture/suite/scorer/configuration, and cost expectations.
- CLAUDE.md "Project Layout" gains an `evals/` entry and a one-line pointer to `evals/README.md`; the Quick Reference gains the two `run.py`/`report.py` commands.
- `.gitignore`: `evals/results/`.
- The main `uv run pytest tests/ -n auto -q` must never invoke a real agent: `tests/evals/` uses takt's `FakeRunner` (from `tests/helpers.py`, injected through `takt_adapter`) and synthetic trace files.

**Import and test hygiene** (required; the existing `tests/` tree has no `__init__.py` and pytest uses rootdir-relative imports):
- `evals/__init__.py` and `evals/harness/__init__.py` exist; `evals.harness` is imported as a package.
- `run.py` and `report.py` are thin wrappers: they insert the repository root into `sys.path` and call `evals.harness.cli.run_main()` / `report_main()`. The subprocess executor is started as `python -m evals.harness.execute` with the repository root as working directory.
- `pyproject.toml` adds `pythonpath = ["."]` under `[tool.pytest.ini_options]`.
- Harness test files are named `tests/evals/test_eval_*.py` (avoids basename collisions with existing tests such as `tests/test_config.py`), and `tests/evals/` has **no** `__init__.py` (it would shadow the top-level `evals` package).
- No test downloads the embedding model or creates a nested uv environment: tests that seed memory monkeypatch takt's embedding function (or inject a fake seeder through the sandbox API), and tests that run invoicekit's or a hidden check's pytest use the current interpreter (`sys.executable -m pytest`). Any test slower than ~10 s is marked `@pytest.mark.slow` and must still pass within the 120 s pytest timeout.

### 12. Suggested work breakdown and file ownership

To keep beads from colliding on shared files, the planner should follow this breakdown, and each shared file is owned by exactly one bead:

1. **Harness foundation** — `evals/__init__.py`, `evals/harness/__init__.py`, `models.py`, `configs.py`, `fixtures.py`, `evals/configs/baseline.yaml`, `pyproject.toml` (`pythonpath`), `.gitignore`. Owns `models.py` and `pyproject.toml`.
2. **Sandbox, adapter and executor** — `sandbox.py`, `takt_adapter.py`, `execute.py` (depends on 1).
3. **Scorers** — `evals/harness/scorers/**`, `stats.py` (depends on 1).
4. **Reporting, history and CLI entry points** — `reporting.py`, `history.py`, `cli.py`, `run.py`, `report.py`, `evals/history/.gitkeep` (depends on 1–3).
5. **invoicekit target** — `evals/targets/invoicekit/**` (independent).
6. **Smoke suite fixtures** — `evals/suites/smoke/**` (depends on 1, 5).
7. **Memory-usage fixtures and shared seed data** — `evals/suites/memory-usage/**`, `evals/suites/_shared/**` (depends on 1, 5). Owns `_shared/`.
8. **Configuration overlays** — `evals/configs/{top-placement,accountability,minimal}.yaml`, `evals/variants/**` (depends on 1).
9. **Tester** — `tests/evals/test_eval_*.py` (depends on all developer beads).
10. **Documentation** — `evals/README.md`, CLAUDE.md (depends on all developer beads).
11. **Review**.

## Requirements

### ADDED: eval-harness / Isolated sandbox per run
The harness SHALL execute every run in a freshly created sandbox project outside the repository and MUST NOT read or write the operator's `.takt/` state or memory database.

#### Scenario: Inherited memory DB variable is ignored
- **WHEN** the harness is started with `AGENT_MEMORY_DB` pointing at the repository's `.takt/memory/memory.db`
- **THEN** the run's takt processes use the sandbox's own `memory.db`
- **AND** the repository's `memory.db` is unchanged after the run

#### Scenario: Sandbox inside the repository is rejected
- **WHEN** `sandbox.assert_isolated` is called for a sandbox whose root is under the repository root
- **THEN** the run ends with status `harness_error` and no agent is started

#### Scenario: Generated config round-trips through takt
- **WHEN** the sandbox `.takt/config.yaml` is generated for a configuration with runner `claude` and model `claude-opus-5-5`
- **THEN** `agent_takt.config.load_config` on the sandbox returns `default_runner == "claude"`, `scheduler.max_corrective_attempts == 0`, `scheduler.max_transient_retries == 0`, the effective guardrail directory as `templates_dir`, the configured model, and a non-empty backend binary

### ADDED: eval-harness / Configurations with fingerprints
The harness SHALL apply each configuration's guardrail overlay, models, runner and config overrides to the sandbox and MUST record a fingerprint that changes whenever any of them changes.

#### Scenario: Overlay overrides a single guardrail
- **WHEN** a configuration's overlay contains only `developer.md`
- **THEN** the sandbox guardrail directory contains the overlay's `developer.md` and the checked-in versions of every other template

#### Scenario: Model override derives a new configuration
- **WHEN** `run.py` is invoked with `--config baseline --model claude-opus-5-5`
- **THEN** runs are recorded under configuration `baseline@claude-opus-5-5` with a fingerprint different from `baseline`

### ADDED: eval-harness / Only fixture beads execute
When a fixture sets `followups: false`, the harness SHALL execute exactly the fixture's beads and MUST NOT create follow-up, corrective or recovery beads.

#### Scenario: Developer bead completes without children
- **WHEN** a fixture with one developer bead and `followups: false` completes
- **THEN** the sandbox contains no `-test`, `-docs`, `-review`, `-corrective` or `-recovery` beads

#### Scenario: Failed bead creates no corrective or recovery
- **WHEN** a fake runner returns a failure without structured output for the only bead of a fixture with `followups: false`
- **THEN** the bead ends `blocked`, no `-recovery` or `-corrective` bead exists, and `RunResult.status` is `agent_blocked`

#### Scenario: Seed and run beads share one feature tree
- **WHEN** a fixture has one seed done developer bead, one run review bead and a `branch_patch`
- **THEN** both beads share the same `feature_root_id` and the review bead runs on the feature branch containing the `branch_patch` commit

### ADDED: eval-harness / Hidden checks
The harness SHALL keep a fixture's hidden checks outside the sandbox during the run and MUST evaluate them only against the final state after the run.

#### Scenario: Hidden test is invisible to the agent
- **WHEN** a fixture declares `checks.hidden_tests`
- **THEN** the hidden test file does not exist anywhere in the sandbox while beads run
- **AND** `outcome.hidden_tests_pass` reflects the result of running it against the final state

### ADDED: eval-harness / Memory usage scoring
The memory scorers SHALL detect memory, spec and ADR searches from trace tool calls regardless of how the takt command is written and MUST report whether a search returned the planted fact.

#### Scenario: Search through TAKT_CMD is detected
- **WHEN** a trace contains a Bash tool call `$TAKT_CMD memory search "csv export" --namespace global` whose result excerpt contains a planted marker
- **THEN** `memory.searched` and `memory.found_planted` are true

#### Scenario: Search through the expanded takt shim is detected
- **WHEN** a trace contains a Bash tool call `/tmp/takt-shims-501/takt-ab12cd34 adr search "money rounding"`
- **THEN** `memory.searched` is true

#### Scenario: Planted marker beyond the truncated excerpt
- **WHEN** a search's `result_excerpt` (1000 characters) lacks the planted marker but the full tool result in `raw.jsonl` for the same `call_id` contains it
- **THEN** `memory.found_planted` is true

#### Scenario: Search after first edit
- **WHEN** a trace's first Edit tool call precedes its first `adr search` call
- **THEN** `memory.searched` is true and `memory.searched_before_edit` is false

### ADDED: eval-harness / Reports and history
The harness SHALL render per-configuration rates with 95% Wilson intervals and deltas against the baseline configuration, and with `--record` MUST write per-suite, per-configuration history summaries that `report.py --compare` can diff.

#### Scenario: Report excludes harness errors from rates
- **WHEN** a results directory contains 3 `ok` runs and 1 `harness_error` run for the same configuration and fixture
- **THEN** the rates for that configuration are computed over 3 runs and the harness error is listed in a separate section

#### Scenario: Compare two history summaries
- **WHEN** `report.py --compare A.json B.json` is run on two summaries for the same suite
- **THEN** it prints each metric's value in A and B and the delta

## Files to Modify

| File | Change |
|---|---|
| `evals/README.md` | New: operator guide |
| `evals/__init__.py`, `evals/run.py`, `evals/report.py` | New: package marker and thin entry points |
| `evals/harness/*.py`, `evals/harness/scorers/*.py` | New: core harness package |
| `evals/configs/*.yaml`, `evals/variants/**` | New: baseline, top-placement, accountability, minimal |
| `evals/targets/invoicekit/**` | New: target project with passing tests |
| `evals/suites/smoke/**`, `evals/suites/memory-usage/**`, `evals/suites/_shared/**` | New: fixtures, seeds, hidden checks |
| `evals/history/.gitkeep` | New |
| `tests/evals/**` | New: harness tests (no real agents) |
| `.gitignore` | Add `evals/results/` |
| `CLAUDE.md` | Layout entry and Quick Reference commands for `evals/` |
| `pyproject.toml` | Required: `pythonpath = ["."]` under `[tool.pytest.ini_options]`; no new runtime dependencies for `agent_takt` |

`src/agent_takt/` is not modified.

## Acceptance Criteria

- `uv run python evals/run.py --list` lists both suites, all 13 fixtures and the 4 configurations.
- `uv run python evals/run.py --suite smoke --suite memory-usage --dry-run --config baseline --config top-placement --reps 3` prints a 78-run matrix and runs nothing.
- The generated sandbox config round-trips through `agent_takt.config.load_config` with the effective values listed in change 4.
- Followup, corrective and recovery suppression is verified with a fake runner, and a test fails with a named message if any wrapped scheduler attribute is missing.
- Every fixture in both suites loads without `FixtureError`; every referenced seed file, hidden check and scorer exists.
- `evals/targets/invoicekit` test suite passes on its own (`python -m pytest -q` run from `evals/targets/invoicekit/` with the repo interpreter), and each fixture's `seed.patch`/`branch_patch` applies cleanly to it.
- Each hidden check fails against the seed state (target plus `seed.patch`, and `branch_patch` where present), i.e. it actually tests the planted behaviour; each mutant is killed by a reference test and survives invoicekit's original test suite. These checks run with the current interpreter's pytest, not a nested uv environment.
- The harness never modifies files under the repository's `.takt/`; a test proves this with an inherited `AGENT_MEMORY_DB` pointing at a temp "operator" DB.
- `src/agent_takt/` is unchanged, and `evals/harness/takt_adapter.py` is the only harness module importing `agent_takt` scheduler/storage internals.
- `tests/evals/` covers: configuration overlay + fingerprint, `--model` derivation, fixture validation errors, sandbox isolation guard, env scrubbing, followup suppression (with a fake runner), every scorer against synthetic traces (including `$TAKT_CMD` detection and ordering), Wilson intervals, report rendering (including harness-error exclusion), history write and `--compare`.
- The full test suite `uv run pytest tests/ -n auto -q` passes and makes no real agent calls.
- `evals/README.md` documents running, reading reports, recording/comparing history and adding fixtures, scorers and configurations; CLAUDE.md references `evals/`.

## Pending Decisions

1. ~~Target codebase~~ — Resolved: purpose-built `invoicekit`; takt-snapshot fixtures may be added later as a separate suite.
2. ~~Framework~~ — Resolved: own thin harness, JSONL + Markdown; no promptfoo/Inspect dependency.
3. ~~History~~ — Resolved: summaries committed to `evals/history/` only with `--record`.
4. ~~Models~~ — Resolved: repo config models by default (Sonnet today); `--model` for Opus or newer models.
5. ~~Budget guard~~ — Resolved: none; reports show total cost.
6. ~~Followup suppression mechanism~~ — Resolved: suppressed inside `evals/harness/takt_adapter.py` by wrapping scheduler internals; no product config key. Revisit if the adapter proves brittle.
7. ~~Running takt from another git ref~~ — Resolved: out of scope for v1. The subprocess-per-run executor keeps the door open (run the executor with another ref's environment) for a later spec.
8. ~~LLM-judge scorers~~ — Resolved: out of scope for v1; the scorer interface must not preclude adding one later.
