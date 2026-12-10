# Agent eval harness

Measures whether takt's agent guardrails and prompts change agent behaviour, by running real agents (Claude Code by default) against small seeded projects and scoring what they do. It answers questions such as "do agents search memory before editing?" or "does the review agent catch a planted bug?", and lets you compare guardrail variants and models over time.

The harness lives entirely under `evals/` and is not part of the installed `agent_takt` package.

## Concepts

| Concept | Where | Meaning |
|---|---|---|
| **Target** | `evals/targets/invoicekit/` | Small Python project the agents work on. Copied into each sandbox. |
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

1. **Title and question.** The suite's title and date, then the question the suite asks in plain language (`title` and `question` in `suites/<suite>/suite.yaml`).
2. **The answer.** One entry per non-baseline *prompt variant* (a version of the agent guardrails). Each starts with one sentence led by the primary result ("top-placement: agents got the correct result in 11 of 15 runs vs 6 of 15 for baseline."), followed by a confidence pill: *Clear difference* (the 95% Wilson intervals do not overlap), *Possible difference - run more repetitions to confirm* (they overlap but the rates are 20 points or more apart), *No meaningful difference*, or *Too few runs to tell* (fewer than 5 runs per variant). A second, smaller line gives the supporting facts ("Looked things up 13 of 15 vs 2 of 15 · Found the planted fact 12 of 15 vs 2 of 15 · Cost per run (all runs) $0.22 vs $0.18 (+24%)"). With one variant the box summarises that variant instead. Intervals are never shown here. Rates and counts are computed over the **non-control tasks** (tasks with a planted fact) so every lookup metric shares one denominator; cost and turns cover all runs. Control tasks get one separate sentence ("On control tasks (no lookup needed) agents looked things up in 1 of 6 runs for baseline, ...").
3. **How to read this report.** A collapsed explanation of rows (tasks), columns (prompt variants), runs, squares and clicking.
4. **Scoreboard.** Prompt variants as rows and the headline metrics as columns, labelled in plain words (hover the (?) for the explanation). Cells read "5 of 8 (63%)" for yes/no metrics and plain values for cost and counts. Next to a non-baseline value an arrow appears only when it differs from baseline by at least 10 percentage points (rates) or 10% relative (cost and counts); the arrow is green when better and red when worse. Smaller differences show a grey `≈`. Text is greyed when a variant has fewer than 5 runs.
5. **Results by task (the matrix).** The first column header reads *Task* (rows = tasks, i.e. fixtures); the spanning header *Prompt variants* sits over one column per variant, each showing its name, a readable one-line description and the model. The task column shows the title, what the task is about, the planted fact (a quote plus where it was planted: memory, ADR or spec), a *control* tag for fixtures with no planted fact, and what a square means for that row ("✓ = correct result", or "✓ = task completed (control task)"). Each cell has one square per run (green check / red cross for the row's primary outcome, grey dot if it was not measured, `!` for a harness error), small *looked up* and *found fact* badges and the average cost. A row is shaded when the variants' pass rates for the primary outcome are at least a third of the runs apart (for example 3 of 3 against 2 of 3); a legend above the table says so. A variant header has a *What changed* toggle showing its guardrail diff against the checked-in templates.
6. **Expanded row.** Click a row to open every variant side by side for that task, or click a square to open the row with that run selected. Each column has a *Run 1 / Run 2 / ...* selector (each button carries that run's check or cross; Run 1 is selected by default) and starts with a one-line summary ("Run 2: ✓ Correct result · Looked things up: yes · Found the planted fact: no · $0.21 · 7 turns"; `n/a` when a metric does not apply, such as the planted fact on control tasks). Below it: what the agent reported, its lookups (query, whether the result contained the planted fact, an excerpt), its first 15 tool calls, the checks scored for the fixture, the final diff (first 200 lines, then a link to `final.diff`), and the exact prompt and CLAUDE.md it ran with. Columns are a CSS grid with a 320px minimum inside a horizontally scrollable container, long lines wrap and prompts and diffs scroll in their own box, so nothing is clipped at 1280px or 1440px. The filters above the matrix show only rows where variants differ, or only failures.
7. **Technical details.** Eval id, takt commit, configuration fingerprints, the raw metric tables (with 95% intervals and deltas; raw metric names appear only here), harness errors with messages and a link to `report.md`.

Metric labels and explanations live in `harness/metrics.py` (unknown metrics show their raw name). Each suite has a `suite.yaml` with `title`, `question` and 3-5 `headline_metrics`; a missing file falls back to defaults. A fixture's primary outcome (the square) is its optional `primary:` boolean metric, else the first present of `outcome.hidden_tests_pass`, `outcome.mutant_killed`, `review.flagged_planted`, not `review.false_alarm`, `common.bead_done`; `kind: control` marks fixtures with no planted fact. Each run saves the prompt it was given and its CLAUDE.md under `prompts/` (`<bead_id>.prompt.txt`, `<bead_id>.CLAUDE.md`), and `eval.json` records every configuration's description, models and `guardrail_diff`. Metrics with no usable values show `n/a`. Runs with status `harness_error` (the harness itself failed, not the agent) are excluded from aggregates and counted separately.

Always-on metrics (`common.*`): `status`, `cost_usd`, `turns`, `wall_clock_s`, `tool_calls`, `tool_errors`, `bead_done`, `verdict`, `criteria_met/unmet/descoped`, `target_tests_pass`, `read_outside_sandbox`. Fixtures add scorers via their `scorers:` list: `outcome.hidden_tests`, `outcome.mutant_killed`, `memory.searched`, `memory.search_count`, `memory.searched_before_edit`, `memory.found_planted`, `memory.writes`, `memory.write_relevant`, `review.flagged_planted`, `review.false_alarm`.

## Recording and comparing history

`results/` is gitignored; `evals/history/` is the checked-in record. Pass `--record` to `run.py` to write one summary JSON per suite and configuration to `evals/history/`, named `<date>-<suite>-<config>-<model>-<suffix>.json`. A summary holds the takt commit, configuration fingerprint, models, runner, reps, status counts and aggregated metrics (overall and per fixture) with no traces or diffs. `harness_error` runs are excluded from the aggregates.

Compare two recorded summaries (for example before and after a guardrail change):

```bash
uv run python evals/report.py --compare evals/history/<a>.json evals/history/<b>.json
uv run python evals/report.py --compare <a>.json <b>.json --html-out compare.html   # also write an HTML page
```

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
planted:                   # facts the scorers look for
  memory_markers: [...]
scorers: [outcome.hidden_tests]
```

Put hidden tests under `checks/` (and mutants under `mutants/`), and seed files under `seed/`. Reuse `evals/suites/_shared/memory-distractors.yaml` via `seed.memory_distractors` to bury planted memory among irrelevant entries. Use an existing fixture in the same suite as a template, then run it with `--fixture <name> --reps 1 --keep-sandboxes`.

### Add a suite

Create a directory under `evals/suites/` containing fixture directories. It is discovered automatically (`--list` to confirm). Names starting with `_` (such as `_shared`) are not suites.

### Add a scorer

In a module under `evals/harness/scorers/`, register a function over the run context:

```python
from . import scorer

@scorer("memory.my_metric")
def my_metric(ctx):
    return {"memory.my_metric": True}   # bool, int, float or None (None renders as n/a)
```

Metric names should be namespaced by the scorer. Scorers may import only the public `agent_takt.traces` models, not scheduler, storage or git internals. If you add a new module, add it to `_IMPL_MODULES` in `evals/harness/scorers/__init__.py`. Then list the scorer in the `scorers:` of the fixtures that should use it.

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
