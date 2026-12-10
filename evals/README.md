# Agent eval harness

Measures whether takt's agent guardrails and prompts change agent behaviour, by running real agents (Claude Code by default) against small seeded projects and scoring what they do. It answers questions such as "do agents search memory before editing?" or "does the review agent catch a planted bug?", and lets you compare guardrail variants and models over time.

The harness lives entirely under `evals/` and is not part of the installed `agent_takt` package.

## Concepts

| Concept | Where | Meaning |
|---|---|---|
| **Target** | `evals/targets/invoicekit/` | Small project the agents work on (invoicekit is Python), described by its `target.yaml`. Copied into each sandbox. |
| **Suite** | `evals/suites/<suite>/` | A group of fixtures: `smoke` (one fixture per agent type) and `memory-usage` (memory/ADR/spec lookup behaviour). |
| **Fixture** | `evals/suites/<suite>/<name>/fixture.yaml` | One scenario: target, seed data, the beads to run, planted facts, hidden checks and the scorers to apply. |
| **Scorer** | `evals/harness/scorers/` | A function over a finished run returning named metrics (bool, number or `None`). |
| **Configuration** | `evals/configs/<name>.yaml` | The thing being compared: guardrail template overlay, runner, models and takt config overrides. `baseline` is the checked-in guardrails; `minimal`, `top-placement` and `accountability` overlay variants from `evals/variants/<name>/`. |
| **Run** | | One fixture x one configuration x one repetition ("rep"). |

## Isolation guarantees

Each run happens in a throwaway sandbox so an eval can never touch this repository, your real memory or your real beads:

- **Sandbox outside the repo.** Every run gets a fresh directory from `tempfile.mkdtemp` (prefix `takt-eval-`) holding a copy of the target with its own `git init`, `.takt/` state, memory database and document index. It is deleted after the run unless `--keep-sandboxes` is given.
- **Environment scrubbing.** The executor environment drops `AGENT_MEMORY_DB`, `AGENT_TAKT_RUNNER`, `ORCHESTRATOR_RUNNER`, `TAKT_CMD`, `VIRTUAL_ENV`, `UV_PROJECT_ENVIRONMENT` and anything starting with `TAKT_` or `AGENT_TAKT_`. `AGENT_MEMORY_DB` is then set to the sandbox's own database and the repo's `.venv/bin` is put on `PATH` so agents can run `takt`.
- **`assert_isolated`.** Before a sandbox is used, `sandbox.assert_isolated` raises `IsolationError` if the sandbox root is inside the repository, if `main_checkout_root(sandbox)` does not resolve to the sandbox itself, or if the memory database is outside the sandbox. A run that fails this check is a `harness_error`, not a score.
- **Hidden checks stay out.** Hidden tests and mutants (`checks/`, `mutants/`) are never copied into the sandbox; they are run against the final state afterwards. `assert_no_hidden_checks` verifies this.
- **Embedding model cache is shared.** The operator's model cache is reused (read) so each run does not re-download the ONNX model.

### Accepted risk: `read_outside_sandbox`

Isolation is by directory and environment, not by OS sandboxing. Agents run with normal file access, so an agent could in principle read files outside its sandbox, for example the hidden checks under `evals/suites/*/checks/` in this repository. This is an accepted, monitored risk rather than a prevented one. The always-on metric `common.read_outside_sandbox` is `true` for any run whose Read/Grep/Glob targets or Bash commands reference an absolute path (compared after `Path.resolve()`) outside the sandbox, other than the shared model cache, the takt shim and system paths such as `/usr` or `/etc`. Treat a run with `read_outside_sandbox=true` as suspect and inspect its trace before trusting its outcome score. The metric is `n/a` for Codex runs (no traces).

## Running

```bash
uv run python evals/run.py --list                                  # suites, fixtures, configurations
uv run python evals/run.py --suite smoke --dry-run                 # print the run matrix and count; run nothing
uv run python evals/run.py --suite smoke                           # baseline config, 3 reps per fixture
uv run python evals/run.py --suite memory-usage --config baseline --config minimal --reps 5 --parallel 2
uv run python evals/run.py --suite smoke --fixture smoke-tester --reps 1 --keep-sandboxes
uv run python evals/run.py --suite smoke --model claude-sonnet-5-5 --record
```

| Flag | Meaning |
|---|---|
| `--suite NAME` | Suite to run (repeatable; required unless `--list`). |
| `--fixture NAME` | Restrict to named fixtures (repeatable). |
| `--config NAME` | Configuration(s) to run (repeatable; default `baseline`). |
| `--model MODEL` | Override every agent type's model. The configuration is renamed `<config>@<model>` so results stay distinguishable. |
| `--runner claude\|codex` | Override the configuration's runner. |
| `--reps N` | Repetitions per fixture and configuration (default 3). Agent behaviour is stochastic; use several reps. |
| `--parallel N` | Maximum concurrent runs (default 1). |
| `--record` | After the run, write history summaries (see below). |
| `--keep-sandboxes` | Keep sandbox directories for debugging. |
| `--results-dir DIR` | Results root (default `evals/results`, gitignored). |
| `--list` | List suites, fixtures and configurations, then exit. |
| `--dry-run` | Print the matrix and run count, then exit. |

A run id like `E-20261210-a1b2c3` is allocated and everything is written to `evals/results/<eval-id>/`: `eval.json` (matrix and argv), `runs.jsonl` (one result per run), `report.md` and per-run artifacts. Exit code 2 means a bad selection (unknown suite/fixture/configuration, empty matrix).

### Cost expectations

Runs call real models. **There is no spending cap.** Cost scales with `fixtures x configurations x reps`, so always check `--dry-run` first and start with `--reps 1` on one fixture. The report header shows the total cost (`common.cost_usd`, summed over runs; `n/a` if no run reported one).

### Codex limitations

`--runner codex` works for outcome scoring, but Codex sessions produce no transcript traces. Every trace-derived metric (`common.tool_calls`, `common.tool_errors`, `common.read_outside_sandbox` and all `memory.*` scorers except `memory.writes` and `memory.write_relevant`) is `None` and rendered as `n/a`. Do not compare Codex and Claude on those metrics.

## Reading reports

`run.py` writes `report.md` and a self-contained `report.html` (inline CSS, SVG and a little JS, no external assets, works offline via `file://`, light and dark mode) automatically. Re-render one (or an older results directory) with:

```bash
uv run python evals/report.py evals/results/<eval-id>
uv run python evals/report.py --sample /tmp/eval-sample --open    # synthetic results, for a look at the layout
```

`report.py` takes `--format md|html|both` (default `both`), `--open` (open `report.html` with `open`/`xdg-open`; a missing opener is ignored) and `--sample OUT_DIR` (write a realistic synthetic results directory, built by `harness/sample_results.py`, and render the report there). Open the HTML from the results directory: links to run artifacts are relative to it.

**Guided tour of `report.html`** (top to bottom; `report.md` follows the same order at a coarser level):

1. **Title and question.** The suite's title and date, then the question the suite asks in plain language (`title` and `question` in `suites/<suite>/suite.yaml`). When one results directory holds several suites, the page title is *Eval report - <date>*, followed by a short summary (each suite's question and one-line answer, linking to its section) and then one full section per suite (answer, scoreboard, matrix), each using that suite's own declarations.
2. **The answer.** One entry per non-baseline *prompt variant* (a version of the agent guardrails). Each starts with one sentence led by the primary result ("top-placement: agents got the correct result in 11 of 15 runs vs 6 of 15 for baseline."), followed by a confidence pill: *Clear difference* (the 95% Wilson intervals do not overlap), *Possible difference - run more repetitions to confirm* (they overlap but the rates are 20 points or more apart), *No meaningful difference*, or *Too few runs to tell* (fewer than 5 runs per variant). A second, smaller line gives the supporting facts ("Looked things up 13 of 15 vs 2 of 15 · Found the planted fact 12 of 15 vs 2 of 15 · Cost per run (all runs) $0.22 vs $0.18 (+24%)"). With one variant the box summarises that variant instead. Intervals are never shown here. If the suite declares a `control` block, fixtures with `kind: control` are left out of the rates of the block's `excluded_metrics` (so those metrics share one denominator), every other metric covers all runs, and the control fixtures get one separate sentence built from the block's `label` and `description` (for example "On control tasks (no lookup needed) agents looked things up in 1 of 6 runs for baseline, ..."). Suites without a control block have no control behaviour or wording.
3. **How to read this report.** A collapsed explanation of rows (tasks), columns (prompt variants), runs, squares, shading, filters, arrows and *What changed*. Paragraphs about badges and the control block appear only when the suite declares them, and the suite's `explainer` is appended.
4. **Scoreboard.** Prompt variants as rows and the headline metrics as columns, labelled in plain words (hover the (?) for the explanation). Cells read "5 of 8 (63%)" for yes/no metrics and plain values for cost and counts. Next to a non-baseline value an arrow appears only when it differs from baseline by at least 10 percentage points (rates) or 10% relative (cost and counts); the arrow is green when better and red when worse. Smaller differences show a grey `≈`. Text is greyed when a variant has fewer than 5 runs.
5. **Results by task (the matrix).** The first column header reads *Task* (rows = tasks, i.e. fixtures); the spanning header *Prompt variants* sits over one column per variant, each showing its name, a readable one-line description and the model. The task column shows the title, what the task tests (the fixture's `shows:` quote plus its source, as a muted line), a tag with the control label for control fixtures, and what a square means for that row ("✓ = correct result", or "✓ = task completed (control)"). Each cell has one square per run (green check / red cross for the row's primary outcome, grey dot if it was not measured, `!` for a harness error), the suite's badges ("<metric label> x/n") and the average cost. The column header shows the model(s) actually used for the agent types of the beads in that suite's runs. A row is shaded when the variants' pass rates for the primary outcome are at least a third of the runs apart (for example 3 of 3 against 2 of 3); a legend above the table says so. A variant header has a *What changed* toggle showing its guardrail diff against the checked-in templates.
6. **Expanded row.** Click a row to open every variant side by side for that task, or click a square to open the row with that run selected. Each column has a *Run 1 / Run 2 / ...* selector (each button carries that run's check or cross; Run 1 is selected by default) and starts with a one-line summary ("Run 2: ✓ Correct result · <badge label>: yes · $0.21 · 7 turns"; `n/a` when a metric does not apply and `n/a (control)` for a metric the suite's control block excludes on a control fixture - shown grey, never as a failure). Below it come the suite's `panel_sections` in order (see *Run-detail sections* below): by default what the agent reported, its first 15 tool calls, the checks scored for the fixture, the final diff (first 200 lines, then a link to `final.diff`), the exact prompt and CLAUDE.md it ran with, and links to the run's artifacts. Columns are a CSS grid with a 320px minimum inside a horizontally scrollable container, long lines wrap and prompts and diffs scroll in their own box, so nothing is clipped at 1280px or 1440px. The filters above the matrix show only rows where variants differ, or only failures.
7. **Technical details.** Eval id, takt commit, configuration fingerprints, the raw metric tables (with 95% intervals and deltas; raw metric names appear only here), harness errors with messages and a link to `report.md`.

Metric labels and explanations are declared by the scorer modules that emit the metrics; `harness/metrics.py` is only the registry (unknown metrics show their raw name). Each suite has a `suite.yaml` (see *suite.yaml reference*); a missing file falls back to defaults. A fixture's primary outcome (the square) is its optional `primary:` boolean metric, else the first metric of the suite's `primary_outcome` list that the fixture's runs produce, else `common.bead_done`. Each run saves the prompt it was given and its CLAUDE.md under `prompts/` (`<bead_id>.prompt.txt`, `<bead_id>.CLAUDE.md`), and `eval.json` records every configuration's description, models and `guardrail_diff`. Metrics with no usable values show `n/a`. Runs with status `harness_error` (the harness itself failed, not the agent) are excluded from aggregates and counted separately.

The report core, `harness/reporting.py` and `harness/html_report.py` know no suite: everything suite-specific is declared by a suite or contributed by the scorer module that owns it, and `tests/evals/test_eval_genericity.py` enforces that. Always-on metrics (`common.*`): `status`, `cost_usd`, `turns`, `wall_clock_s`, `tool_calls`, `tool_errors`, `bead_done`, `verdict`, `criteria_met/unmet/descoped`, `target_tests_pass`, `read_outside_sandbox`. Fixtures add scorers via their `scorers:` list: `outcome.hidden_tests`, `outcome.mutant_killed`, `memory.consulted` (any search, takt spec/adr show/list, or read of `specs/`/`adr/`), `memory.consulted_before_edit`, `memory.searched` (searches only), `memory.search_count`, `memory.searched_before_edit`, `memory.found_planted` (checked against the full result of every consultation), `memory.writes`, `memory.write_relevant`, `review.flagged_planted`, `review.false_alarm`.

## Recording and comparing history

`results/` is gitignored; `evals/history/` is the checked-in record. Pass `--record` to `run.py` to write one summary JSON per suite and configuration to `evals/history/`, named `<date>-<suite>-<config>-<model>-<suffix>.json`. A summary (format `version` 2) holds the takt commit, configuration fingerprint, description and guardrail diff, models, runner, suite title and question, reps, status counts and aggregated metrics (overall and per fixture), with no traces or run diffs. `harness_error` runs are excluded from the aggregates, and metrics a suite's `control.excluded_metrics` lists are aggregated over non-control fixtures only, so a summary shows the same numbers as the run report. Version 1 summaries (without the descriptive fields) still load and compare; the missing items show as "not recorded".

### Comparing runs

Compare two recorded summaries (for example before and after a guardrail change or a model upgrade):

```bash
uv run python evals/report.py --compare evals/history/<a>.json evals/history/<b>.json
uv run python evals/report.py --compare <a>.json <b>.json --html-out cmp.html --open
```

The command prints a Markdown comparison and also writes `compare.html` next to B (or to `--html-out FILE`); `--open` opens the page. Both outputs are built from the same data and read top to bottom:

1. **Title and question**: `<suite title>: <A> vs <B>`, where each side is its configuration name (`<configuration> (<short sha>)` when both names are equal); the full label `<configuration> · <date> · <model(s)> · commit <short sha>` is shown in the body. The title is followed by the suite's question.
2. **Warnings** in plain words: different suites, different fixture sets (which tasks were added or removed), identical guardrail fingerprints ("nothing changed between these runs") and fewer than 5 runs per task.
3. **What changed**: which of configuration, guardrails, model, runner and takt commit differ, for example "Guardrails changed; model, runner unchanged; takt commit 8eb4983 -> 1cbb00c", with each side's guardrail diff (versus the checked-in templates) in a collapsible block.
4. **The answer**: one sentence per headline metric of the suite, for example "Got the correct result in 24 of 24 runs (was 16 of 25) — clear difference." The confidence phrase is the same one the run report uses (clear difference / possible difference / no meaningful difference / too few runs to tell).
5. **Headline results**: the suite's headline metrics with their labels, "x of n (p%)" for yes/no metrics, and a B-vs-A arrow (▲/▼ only past 10 points or 10%, otherwise ≈; green is better). Then a collapsible **All metrics** table with the remaining metrics, still labelled.
6. **Results by task**: one row per fixture with its main result for A and B; rows whose pass rates differ by at least a third of the runs are highlighted.
7. **Technical details**: raw metric names, intervals and the summary header fields. Raw names appear nowhere else.

The headline metrics, labels, wording and explanations all come from the suite's `suite.yaml` and the scorer-declared metric registry, so the comparison needs no suite-specific code.

## Extending

### Add a fixture

Create `evals/suites/<suite>/<name>/fixture.yaml`:

```yaml
name: my-fixture
description: One line on what is being tested
target: invoicekit
seed:                      # optional: patch, branch_patch, memory, memory_distractors, specs, adrs, beads
  patch: seed/setup.patch
beads:
  - alias: work
    agent: developer
    type: task
    title: ...
    description: ...
    criteria: [...]
    expected_files: [...]
followups: false
checks:                    # hidden, never copied into the sandbox
  hidden_tests: checks/test_hidden.py
shows:                     # optional: what this task tests, shown as a muted quote under the task title
  text: "The fact or bug the task is built around"
  source: "where it lives, e.g. ADR, branch patch"
planted:                   # optional: opaque data only the fixture's scorers read
  review_markers: [...]
kind: control              # optional: lets the suite's control block treat this fixture separately
primary: <metric>          # optional: boolean metric that defines this fixture's main result
scorers: [outcome.hidden_tests]
```

`checks:` and `planted:` are owned by the scorer modules (their keys are validated by the scorer that defines them, at load time). `shows:` is generic: `text` is required, `source` optional. Put hidden checks under `checks/` (and mutants under `mutants/`), and seed files under `seed/`. Sandbox seeding of takt project state (memory entries, specs, ADRs, beads, patches) is a generic takt capability available to every suite; reuse `evals/suites/_shared/memory-distractors.yaml` via `seed.memory_distractors` to bury seeded memory among irrelevant entries. Use an existing fixture in the same suite as a template, then run it with `--fixture <name> --reps 1 --keep-sandboxes`.

### Add a suite

Adding a suite for a new area (review quality, tester quality, corrective scope, planner output, ...) needs only fixtures, a `suite.yaml` and, optionally, a scorer module. No core or report code changes. Create a directory under `evals/suites/` containing the fixture directories and a `suite.yaml`. It is discovered automatically (`--list` to confirm). Names starting with `_` (such as `_shared`) are not suites.

#### suite.yaml reference

Validated at load time: an unknown key, metric name or section name is an error (`SuiteError`) that names it. Every key is optional; a missing file falls back to defaults.

| Key | Meaning |
|---|---|
| `title` | Page title of the suite (default: the directory name). |
| `question` | The plain-language question the report answers. |
| `headline_metrics` | Metrics shown in the scoreboard and answer, in order (default: `common.bead_done`, `common.cost_usd`, `common.turns`). |
| `primary_outcome` | Ordered list of boolean metrics. A fixture's main result (its square) is its own `primary:` if set, else the first metric in this list that its runs produce, else `common.bead_done`. Metrics registered as inverted (False is good) are flipped. |
| `badges` | Boolean metrics shown as small "label x/n" badges in matrix cells and as "label: yes/no" in the run summary line. The how-to-read text mentions badges only when this is set. |
| `panel_sections` | Ordered run-detail sections of the side-by-side panel (default: `agent_report`, `result_line`, `actions`, `checks`, `changes`, `prompt`, `artifacts`). Core sections are those seven; scorer modules add more. |
| `explainer` | Optional suite-specific paragraph(s) appended to the generic "How to read this report" (a string, or a list of strings). |
| `control` | Optional `{label, excluded_metrics, description}`. Fixtures with `kind: control` are left out of the rates of `excluded_metrics`, shown as grey `n/a (<label>)` in run details and checks (never as a red cross), and summarised separately using `description`. Suites without this block have no control behaviour or wording. |
| `scorer_modules` | Optional list of Python files (relative to the suite directory) or dotted module names imported before the suite is loaded, so a suite can ship its own scorers, metrics and sections. |

Example:

```yaml
title: Review quality
question: Do review agents catch planted bugs without raising false alarms?
headline_metrics: [review.flagged_planted, review.false_alarm, common.cost_usd]
primary_outcome: [review.flagged_planted, review.false_alarm]
badges: []
panel_sections: [result_line, agent_report, verdict_findings, actions, checks, changes, prompt, artifacts]
explainer: A reviewer that flags everything would score well on the first column, so read it with the second.
```

#### Run-detail sections

Core sections: `agent_report` (handoff summary, verdict), `result_line` (the one-line result summary), `actions` (first 15 tool calls), `checks` (every metric of the fixture's scorers with its label and pass / fail / n/a), `changes` (coloured diff), `prompt` (prompt and CLAUDE.md), `artifacts` (links). Scorer modules contribute `lookups` (memory scorers), `verdict_findings` (review scorers) and `hidden_checks` (outcome scorers).

### Add a scorer

In a module under `evals/harness/scorers/` (or one listed in a suite's `scorer_modules`), declare the metadata of the metrics the scorer emits next to the scorer, and register a function over the run context:

```python
from evals.harness.extensions import esc, register_sample_hook, register_section
from evals.harness.metrics import HIGHER_BETTER, metric
from evals.harness.scorers import scorer

@scorer("toy.check", metrics=[
    metric("toy.passed", "Toy passed", "The toy check passed.", "bool", HIGHER_BETTER,
           phrase="passed the toy check"),       # phrase: "agents <phrase> in N of M runs"
])
def toy_check(ctx):
    return {"toy.passed": True}   # bool, int, float or None (None renders as n/a)

# optional: an extra run-detail section; render(detail) returns an HTML fragment, escape everything with esc()
register_section("toy_section", "Toy section", lambda detail: "<p>" + esc(detail["run"].fixture) + "</p>")

# optional: flavour for the synthetic sample data (see harness/sample_results.py)
register_sample_hook("toy.check", metrics=lambda ctx: None, artifacts=lambda ctx: None)
```

`metric(name, label, explanation, kind, direction, phrase="", inverted=False, outcome_label="")` takes `kind` of `bool`, `count`, `money` or `number` and `direction` of `higher_better`, `lower_better` or `neutral`. Metric names should be namespaced by the scorer. `detail` (given to section renderers) holds `run`, `fixture`, `metrics`, `run_dir`, `events` (tool-call events), `handoffs` (summary, verdict, block reason, risks), `codex` and `rep`. A section may also pass `render_text(detail) -> list[str]` to appear in the Markdown failure drill-down. `register_fixture_validator(fn)` lets a scorer module validate the fixture keys it owns. Sample hooks receive a mutable context (`fixture`, `rng`, `metrics`, `events`, `artifacts`, `handoff`, `strength`, `control`, and `ok` for the artifacts phase) and only run for fixtures that list the scorer. Scorers may import only the public `agent_takt.traces` models, not scheduler, storage or git internals. A new built-in module must be added to `_IMPL_MODULES` in `evals/harness/scorers/__init__.py`. Then list the scorer in the `scorers:` of the fixtures that should use it.

### Add a target

A target is the project agents work on: `evals/targets/<target>/`. The harness assumes no language or test runner; everything about the toolchain is in `evals/targets/<target>/target.yaml`:

| Key | Meaning |
|---|---|
| `language` | Language name written to the sandbox's takt config. |
| `test_command` | Runs the project's tests in the target root; pass = exit code 0. Used for `common.target_tests_pass`, for the sandbox's takt config and by the mutant scorer (which runs it with the module swapped). |
| `build_check_command` | Build/syntax check command written to the sandbox's takt config. |
| `hidden_check_command` | Command template that runs one hidden check file, with a `{file}` placeholder (path relative to the scratch copy); pass = exit code 0. |
| `result_counts` | Optional `{passed: <regex>, failed: <regex>}`; the first group of each regex is summed over the command output. Counts are `null` when absent. |
| `ignore` | Glob patterns excluded when the target is copied into a sandbox or scratch copy and from `final.diff`. |
| `hidden_check_dest` | Directory inside the scratch copy where hidden check files are placed (default `tests/`). |

`invoicekit` declares the Python values (`python -m pytest -q`, `python -m pytest -q -p no:cacheprovider {file}`, `(\d+) passed` / `(\d+) (?:failed|errors?)`, ignoring `__pycache__`, `*.pyc`, `.pytest_cache`, `.venv`). A shell-script project would declare `test_command: sh run_tests.sh` and `hidden_check_command: sh {file}`.

### Add a configuration

Create `evals/configs/<name>.yaml`:

```yaml
name: my-variant
description: What differs from baseline
runner: claude
templates_overlay: variants/my-variant   # optional; relative to evals/
config_overrides: {}                      # merged over the generated takt config
```

An overlay directory holds `<agent_type>.md` files (`developer`, `tester`, `documentation`, `review`, `defect`) that replace the checked-in `templates/agents/` guardrails for that configuration only; agent types without an overlay file use the checked-in template. Optional `model_default` and `model_by_agent` pin models. A configuration fingerprint is recorded with every run so history comparisons show when the guardrails changed.
