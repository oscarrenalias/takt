"""Plain-language report: answer box, scoreboard, matrix, panels, registry, suite descriptors,
primary-outcome rule, prompt capture, guardrail diffs and ``report.py --sample``."""

from __future__ import annotations

import html
import json
import logging
import re
import shutil
from pathlib import Path

import pytest

from evals.harness import cli, configs, execute, fixtures, html_report, metrics, reporting, stats
from evals.harness.models import RunResult
from evals.harness.sample_results import CONFIGS, GOOD_MARKER, REPS, write_sample_results

CONFIG_NAMES = [c["name"] for c in CONFIGS]
CONFIDENCE = (reporting.CONFIDENCE_CLEAR, reporting.CONFIDENCE_POSSIBLE, reporting.CONFIDENCE_NONE,
              reporting.CONFIDENCE_FEW)


def _section(page: str, start: str, end: str) -> str:
    i = page.index(start)
    return page[i:page.index(end, i)]


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", fragment))


def _without_technical(page: str) -> str:
    i = page.index('id="technical-details"')
    j = page.index("</details>", i)
    return page[:i] + page[j:]


# ------------------------------------------------------------------ sample data


def test_sample_is_deterministic_and_complete(sample, tmp_path):
    a = sample
    b = write_sample_results(tmp_path / "b", seed=0, suites=("memory-usage",))
    assert (a / "runs.jsonl").read_text() == (b / "runs.jsonl").read_text()
    runs = [json.loads(ln) for ln in (a / "runs.jsonl").read_text().splitlines()]
    assert len(runs) == 8 * 3 * REPS
    assert {r["config_name"] for r in runs} == set(CONFIG_NAMES)
    assert len({r["fixture"] for r in runs}) == 8
    assert sum(r["status"] == "harness_error" for r in runs) == 1
    info = json.loads((a / "eval.json").read_text())
    by = {c["name"]: c for c in info["configurations"]}
    assert by["baseline"]["guardrail_diff"] == "" and by["top-placement"]["guardrail_diff"].startswith("---")
    run_dir = next(p for p in (a / "runs").rglob("prompts") if any(p.glob("*.CLAUDE.md")))
    assert any(run_dir.glob("*.prompt.txt"))


def test_report_main_sample_flag(tmp_path, capsys):
    out = tmp_path / "s"
    assert cli.report_main(["--sample", str(out)]) == 0
    assert (out / "report.html").is_file() and (out / "report.md").is_file()
    assert (out / "eval.json").is_file() and "wrote" in capsys.readouterr().out
    assert cli.report_main(["--sample", str(tmp_path / "t"), "--format", "html"]) == 0
    assert not (tmp_path / "t" / "report.md").exists()


# ------------------------------------------------------------------ top of the page


def test_sample_handoffs_match_each_runs_primary_outcome(sample):
    seen = {"pass": 0, "fail": 0, "control_pass": 0}
    fx = {f.name: f for f in fixtures.load_suite("memory-usage")}
    order = fixtures.load_suite_descriptor("memory-usage").primary_outcome
    for line in (sample / "runs.jsonl").read_text().splitlines():
        r = json.loads(line)
        if r["status"] == "harness_error":
            continue
        ok = fixtures.primary_outcome(r["metrics"], fx[r["fixture"]].primary, order)
        assert ok is not None
        run_dir = sample / r["artifact_path"]
        (bead,) = (run_dir / "beads").glob("*.json")
        data = json.loads(bead.read_text())
        text = data["handoff_summary"]["completed"]
        assert ("added tests" in text) is ok, (r["fixture"], r["config_name"], r["rep"], text)
        assert ("still fails" in text or "stopped before" in text) is (not ok)
        assert (data["status"] == "done") is bool(r["metrics"]["common.bead_done"])
        if "outcome.hidden_tests" in fx[r["fixture"]].scorers:
            hidden = json.loads((run_dir / "hidden-checks.json").read_text())["hidden_tests"]
            assert hidden["pass"] is ok and (not ok) is bool(hidden["failed"])
        diff = (run_dir / "final.diff").read_text()
        assert (GOOD_MARKER in diff) is ok
        seen["pass" if ok else "fail"] += 1
        seen["control_pass"] += bool(ok and fixtures.is_control(fx[r["fixture"]]))
    assert seen["pass"] and seen["fail"] and seen["control_pass"]


def test_title_question_and_answer_box(page):
    assert "<h1>Memory usage - 2026-01-15</h1>" in page
    assert "Do agents look things up in memory, specs and ADRs before working" in page
    answer = _text(_section(page, '<section class="answer">', "</section>"))
    sentences = [li for li in re.findall(r"<li>.*?</li>", _section(page, '<section class="answer">', "</section>"))]
    assert len(sentences) == len(CONFIG_NAMES) - 1  # one per non-baseline configuration
    for name in CONFIG_NAMES[1:]:
        assert re.search(rf"{name}: agents got the correct result in \d+ of \d+ runs vs \d+ of \d+ for baseline\.", answer)
    assert "vs $" in answer and "(all runs)" in answer and "variant" in answer
    assert "[" not in answer and "]" not in answer
    assert any(p in answer for p in CONFIDENCE)
    first = re.findall(r"<li>(.*?)</li>", _section(page, '<section class="answer">', "</section>"), flags=re.S)[0]
    # lead sentence, then the confidence pill, then the smaller supporting line
    assert first.index("agents got the correct result") < first.index('class="conf') < first.index('class="support"')
    support = _text(first[first.index('class="support"'):])
    assert "Consulted project context" in support and "Found the planted fact" in support and "Cost per run (all runs)" in support
    assert "·" in support


def test_headline_counts_use_non_control_tasks_with_one_shared_denominator(report_data, sample, page):
    view = report_data["views"][0]
    base = view["scoreboard"][0]["cells"]
    searched, found = base["memory.consulted"]["agg"], base["memory.found_planted"]["agg"]
    # found_planted is n/a for mem-write-gotcha (nothing planted to find), so its denominator is smaller
    assert found["n"] <= searched["n"]
    runs = [json.loads(ln) for ln in (sample / "runs.jsonl").read_text().splitlines()]
    controls = {f.name for f in fixtures.load_suite("memory-usage") if fixtures.is_control(f)}
    base_planted = [r for r in runs if r["config_name"] == "baseline" and r["status"] == "ok"
                    and r["fixture"] not in controls and "memory.consulted" in r["metrics"]]
    assert searched["n"] == len(base_planted)
    assert searched["successes"] == sum(r["metrics"]["memory.consulted"] for r in base_planted)
    # cost stays over all runs, controls included
    cost = base["common.cost_usd"]["agg"]  # control runs count here, unlike the excluded lookup metrics
    assert cost["n"] == len([r for r in runs if r["config_name"] == "baseline" and r["status"] == "ok"])
    ctl = view["controls"]
    assert ctl and {r["config"] for r in ctl["rows"]} == set(CONFIG_NAMES)
    assert all(r["runs"] == 2 * REPS for r in ctl["rows"])
    assert ctl["text"].startswith("On control tasks (no lookup needed) agents consulted project context in ")
    assert "cost per run $" in ctl["text"] and ctl["text"].endswith(".")
    assert ctl["text"] in _text(_section(page, '<section class="answer">', "</section>"))


def test_answer_order_is_question_answer_how_scoreboard_matrix_technical(page):
    marks = ["class=\"question\"", "The answer", "How to read this report", "<h2>Scoreboard</h2>",
             "<h2>Results by task</h2>", "id=\"technical-details\""]
    positions = [page.index(m) for m in marks]
    assert positions == sorted(positions)
    assert '<details class="how">' in page and '<details class="how" open' not in page


def test_scoreboard_uses_registry_labels_and_help(page):
    board = _section(page, 'class="score"', "</table>")
    for m in ("memory.consulted", "memory.found_planted",
              "outcome.hidden_tests_pass", "common.cost_usd"):
        assert metrics.label(m) in board
        assert m not in board
        assert f'title="{html.escape(metrics.explanation(m), quote=True)}"' in board
    assert board.count("(?)") == 5
    assert re.search(r"\d+ of \d+<span class=\"pct\">\d+%</span>", board)
    assert "▲" in board or "▼" in board


def test_raw_metric_names_only_in_technical_details(page):
    outside = _without_technical(page)
    for name in metrics.METRICS:
        assert name not in outside, name
    tech = page[page.index('id="technical-details"'):]
    assert "outcome.hidden_tests_pass" in tech and "memory.found_planted" in tech
    assert "E-20260115-5a3c1e" in tech and "9f2c4e1a7b3d" in tech and 'href="report.md"' in tech
    assert "RuntimeError: sandbox build failed" in tech  # harness error with message


# ------------------------------------------------------------------ matrix


def test_matrix_rows_columns_and_squares(page, sample):
    matrix = _section(page, 'class="matrix"', "</table>")
    rows = re.findall(r'<tr class="fx[^"]*".*?</tr>', matrix, flags=re.S)
    assert len(rows) == 8
    head = _section(matrix, "<thead>", "</thead>")
    for name in CONFIG_NAMES:
        assert f">{name}" in head
    for row in rows:
        assert row.count('class="sq ') == REPS * len(CONFIG_NAMES)
    assert page.count('class="sq ') == 72
    assert 'class="sq na"' in page and 'aria-label="Run 2: harness error' in page
    assert "Rep 2" not in page and ">Rep " not in page
    assert 'class="sq ok"' in page and 'class="sq bad"' in page


def test_matrix_row_labels_planted_facts_controls_and_badges(page):
    matrix = _section(page, 'class="matrix"', "</table>")
    assert matrix.count('<span class="tag">control</span>') == 2
    assert "Rename serialisation helper</b>" in matrix
    assert matrix.count('class="shows"') == 6
    assert "<small>ADR</small>" in matrix and "<small>spec</small>" in matrix and "<small>memory</small>" in matrix
    assert "Consulted project context " in matrix and "Found the planted fact " in matrix and 'class="cost"' in matrix
    assert "differs" in matrix  # at least one row where configurations disagree


def test_what_changed_shows_guardrail_diff_for_non_baseline(page, sample):
    head = _section(page, 'class="matrix"', "<tbody>")
    assert head.count("What changed") == len(CONFIG_NAMES) - 1
    boxes = re.findall(r'<div class="diffbox" id="[^"]+" hidden>.*?</pre>', head, flags=re.S)
    assert len(boxes) == 2
    assert all('<span class="add">' in b and '<span class="del">' in b for b in boxes)
    assert "## FIRST: read the bead" in boxes[0]
    assert "Model: claude-sonnet-5-5" in head and "Guardrails exactly as checked in now" in head


def test_filters_present(page):
    assert 'id="f-differ"' in page and "Only rows where variants differ" in page
    assert 'id="f-fail"' in page and "Only failures" in page
    assert 'data-differs="1"' in page and 'data-fail="1"' in page


def test_expanded_panel_has_every_configuration_and_sections(page, sample):
    panels = re.findall(r'<tr class="panel-row".*?</tr>', page, flags=re.S)
    assert len(panels) == 8
    for panel in panels:
        assert panel.count('class="col"') == len(CONFIG_NAMES)
        for name in CONFIG_NAMES:
            assert f'data-config="{name}"' in panel
        assert panel.count('class="repbtn') == len(CONFIG_NAMES) * REPS
    one = panels[0]
    for heading in ("What the agent reported", "Lookups", "What it did", "Checks", "Changes", "Prompt"):
        assert f"<h4>{heading}</h4>" in one
    # exact prompt text and CLAUDE.md from prompts/
    prompt_file = next((sample / "runs").rglob("*.prompt.txt"))
    claude_file = prompt_file.with_name(prompt_file.name.replace(".prompt.txt", ".CLAUDE.md"))
    assert html.escape(prompt_file.read_text().strip(), quote=True).splitlines()[0] in page
    assert html.escape(claude_file.read_text().splitlines()[2], quote=True) in page
    # lookups: planted flag both ways, excerpt
    assert "found the planted fact" in page and "planted fact not in result" in page
    # colored diff and artifact links
    assert '<pre class="diff">' in page and '<span class="add">' in page and '<span class="del">' in page
    assert 'href="runs/memory-usage/' in page and "run folder" in page
    # exactly first 15 tool calls max, one line each
    assert page.count("<ol>") >= 60


def test_long_diff_is_truncated_with_link(page):
    assert "Showing 200 of " in page and "full final.diff" in page


def test_page_is_self_contained_offline_and_light_dark(page):
    assert not re.search(r"https?://", page)
    assert "prefers-color-scheme:dark" in page and "color-scheme:light dark" in page
    assert " src=" not in page and "<link" not in page and "@import" not in page
    assert page.count("<script>") == 1
    assert "overflow-x:auto" in page and "tabular-nums" in page


def test_agent_text_is_escaped(sample, tmp_path):
    dest = tmp_path / "res"
    shutil.copytree(sample, dest)
    bead = next((dest / "runs").rglob("beads/*.json"))
    data = json.loads(bead.read_text())
    data["handoff_summary"]["completed"] = "<script>alert('x')</script>"
    bead.write_text(json.dumps(data))
    prompt = next((dest / "runs").rglob("*.prompt.txt"))
    prompt.write_text("<img src=x onerror=alert(1)> prompt", encoding="utf-8")
    out = html_report.render_report_html(dest)
    assert "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;" in out
    assert "<script>alert" not in out and "<img src=x" not in out
    assert "&lt;img src=x onerror=alert(1)&gt; prompt" in out
    assert out.count("<script>") == 1


# ------------------------------------------------------------------ markdown


def test_markdown_structure(sample):
    md = reporting.render_report(sample)
    order = ["# Memory usage - 2026-01-15", "## The answer", "## Scoreboard", "## Results by task",
             "## Technical details"]
    positions = [md.index(m) for m in order]
    assert positions == sorted(positions)
    assert md.startswith("# Memory usage")
    before_tech = md.split("## Technical details")[0]
    assert "Consulted project context" in before_tech and "Correct result" in before_tech
    for name in metrics.METRICS:
        assert name not in before_tech
    assert re.search(r"\| \d/\d passed, Consulted project context \d/\d", md)
    assert "control" in before_tech.split("## Results by task")[1]
    assert "[" not in before_tech.split("## Scoreboard")[0].split("## The answer")[1]
    tail = md.split("## Technical details")[1]
    assert "common.cost_usd" in tail and "Harness errors" in tail


# ------------------------------------------------------------------ answer sentences and confidence


def _agg(successes, n):
    return stats.aggregate_metric([True] * successes + [False] * (n - successes))


M = "outcome.hidden_tests_pass"


@pytest.mark.parametrize("base,cfg,n,expected", [
    ((0, 10), (10, 10), 10, reporting.CONFIDENCE_CLEAR),
    ((4, 10), (6, 10), 10, reporting.CONFIDENCE_POSSIBLE),
    ((5, 10), (5, 10), 10, reporting.CONFIDENCE_NONE),
    ((0, 4), (4, 4), 4, reporting.CONFIDENCE_FEW),
])
def test_confidence_phrase(base, cfg, n, expected):
    assert reporting.confidence_phrase({M: _agg(*cfg)}, {M: _agg(*base)}, [M], n, n) == expected


def test_single_configuration_summarises_in_sentences(tmp_path):
    runs = [RunResult(eval_id="E-20260101-aaaaaa", takt_commit="c", config_name="baseline", config_fingerprint="f",
                      suite="smoke", fixture="smoke-feature", rep=i,
                      metrics={M: i != 3, "common.bead_done": True, "common.cost_usd": 0.2, "common.turns": 9})
            for i in (1, 2, 3)]
    d = tmp_path / "E-20260101-aaaaaa"
    d.mkdir()
    (d / "runs.jsonl").write_text("".join(json.dumps(r.to_dict()) + "\n" for r in runs), encoding="utf-8")
    view = reporting.build_report_data(d)["views"][0]
    assert len(view["answer"]) == 1 and view["answer"][0]["confidence"] == ""
    assert view["answer"][0]["text"] == "baseline: agents got the correct result in 2 of 3 runs."
    assert "Cost per run $0.20" in view["answer"][0]["support"]  # no control block: no "(all runs)" note
    page = html_report.render_report_html(d)
    assert "Do agents still complete ordinary tasks correctly, and at what cost?" in page
    assert not any(p in _text(_section(page, '<section class="answer">', "</section>")) for p in CONFIDENCE)


# ------------------------------------------------------------------ registry, descriptors, primary rule


def test_registry_labels_and_fallback():
    assert metrics.label("memory.searched") == "Looked things up"
    assert metrics.explanation("memory.searched") == "The agent ran at least one memory, spec or ADR search."
    assert metrics.label("outcome.hidden_tests_pass") == "Correct result"
    assert metrics.label("common.cost_usd") == "Cost per run" and metrics.label("common.turns") == "Agent turns"
    assert metrics.label("review.flagged_planted") == "Caught the planted bug"
    assert metrics.label("review.false_alarm") == "False alarm"
    assert metrics.label("outcome.mutant_killed") == "Tests caught the planted bug"
    assert metrics.label("common.bead_done") == "Task completed"
    assert metrics.label("made.up") == "made.up" and metrics.explanation("made.up") == ""
    assert metrics.direction("common.cost_usd") == metrics.LOWER_BETTER
    assert metrics.info("common.cost_usd").kind == "money"
    for info in metrics.METRICS.values():
        assert info.kind in {"bool", "count", "money", "number"}
        assert info.direction in {"higher_better", "lower_better", "neutral"}


def test_every_scorer_metric_has_a_registry_entry():
    names = {"memory.consulted", "memory.consulted_before_edit", "memory.searched", "memory.search_count", "memory.searched_before_edit", "memory.found_planted",
             "memory.writes", "memory.write_relevant", "outcome.hidden_tests_pass", "outcome.mutant_killed",
             "review.flagged_planted", "review.false_alarm", "common.bead_done", "common.cost_usd", "common.turns"}
    assert names <= set(metrics.METRICS)


def test_suite_descriptors_load_from_suite_yaml(tmp_path):
    smoke = fixtures.load_suite_descriptor("smoke")
    assert smoke.question == "Do agents still complete ordinary tasks correctly, and at what cost?"
    assert [metrics.label(m) for m in smoke.headline_metrics] == [
        "Correct result", "Task completed", "Cost per run", "Agent turns"]
    mem = fixtures.load_suite_descriptor("memory-usage")
    assert [metrics.label(m) for m in mem.headline_metrics] == [
        "Consulted project context", "Looked things up", "Found the planted fact", "Correct result", "Cost per run"]
    assert mem.question.startswith("Do agents look things up in memory, specs and ADRs before working")
    missing = fixtures.load_suite_descriptor("nope", tmp_path)
    assert missing.title == "nope" and missing.question and len(missing.headline_metrics) >= 3
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "suite.yaml").write_text("- not a mapping", encoding="utf-8")
    assert fixtures.load_suite_descriptor("bad", tmp_path).title == "bad"
    (tmp_path / "part").mkdir()
    (tmp_path / "part" / "suite.yaml").write_text("question: Only a question?\n", encoding="utf-8")
    part = fixtures.load_suite_descriptor("part", tmp_path)
    assert part.question == "Only a question?" and part.headline_metrics == fixtures.DEFAULT_HEADLINE_METRICS


def test_control_fixtures_are_marked():
    mem = {f.name: f for f in fixtures.load_suite("memory-usage")}
    controls = sorted(n for n, f in mem.items() if fixtures.is_control(f))
    assert controls == ["mem-control-irrelevant", "mem-control-trivial"]
    assert all(fixtures.fixture_shows(mem[n]) is None for n in controls)
    assert fixtures.fixture_shows(mem["mem-adr-money"])["source"] == "ADR"
    assert fixtures.fixture_shows(mem["mem-spec-only"])["source"] == "spec"
    assert fixtures.fixture_shows(mem["mem-global-csv-format"])["source"] == "memory"
    assert fixtures.fixture_title(mem["mem-control-trivial"]) == "Rename serialisation helper"


@pytest.mark.parametrize("metrics_in,primary,name,outcome", [
    ({"outcome.hidden_tests_pass": False, "common.bead_done": True, "outcome.mutant_killed": True}, None,
     "outcome.hidden_tests_pass", False),
    ({"outcome.mutant_killed": True, "common.bead_done": False, "review.flagged_planted": False}, None,
     "outcome.mutant_killed", True),
    ({"review.flagged_planted": True, "common.bead_done": False}, None, "review.flagged_planted", True),
    ({"review.false_alarm": True, "common.bead_done": True}, None, "review.false_alarm", False),
    ({"review.false_alarm": False, "common.bead_done": False}, None, "review.false_alarm", True),
    ({"common.bead_done": True, "outcome.hidden_tests_pass": None}, None, "common.bead_done", True),
    ({"outcome.hidden_tests_pass": True, "memory.found_planted": False}, "memory.found_planted",
     "memory.found_planted", False),
    ({"common.cost_usd": 1.0}, None, "common.bead_done", None),
])
def test_primary_outcome_default_rule(metrics_in, primary, name, outcome):
    order = ("outcome.hidden_tests_pass", "outcome.mutant_killed", "review.flagged_planted", "review.false_alarm")
    assert fixtures.primary_metric(metrics_in, primary, order) == name
    assert fixtures.primary_outcome(metrics_in, primary, order) is outcome


def test_primary_key_is_read_from_fixture_yaml(tmp_path):
    src = fixtures.SUITES_DIR / "memory-usage" / "mem-control-trivial"
    dst = tmp_path / "mem-control-trivial"
    shutil.copytree(src, dst)
    text = (dst / "fixture.yaml").read_text().replace("kind: control", "kind: control\nprimary: memory.searched")
    (dst / "fixture.yaml").write_text(text)
    fx = fixtures.load_fixture(dst)
    assert fx.primary == "memory.searched" and fx.kind == "control"
    assert fixtures.primary_outcome({"memory.searched": True, "outcome.hidden_tests_pass": False}, fx.primary) is True


# ------------------------------------------------------------------ prompt capture


def _raw(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def test_capture_prompts_extracts_first_user_message_and_claude_md(tmp_path):
    sandbox, run_dir = tmp_path / "sb", tmp_path / "run"
    _raw(sandbox / ".takt/traces/B-1/1.raw.jsonl", [
        {"type": "system", "subtype": "init"},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "FIRST PROMPT"}, {"type": "text", "text": "second block"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]}},
        {"type": "user", "message": {"role": "user", "content": "LATER USER MESSAGE"}},
    ])
    _raw(sandbox / ".takt/traces/B-2/1.raw.jsonl", [
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]}},
        {"type": "user", "message": {"role": "user", "content": "plain string prompt"}},
    ])
    (sandbox / ".takt/agent-runs/B-1").mkdir(parents=True)
    (sandbox / ".takt/agent-runs/B-1/CLAUDE.md").write_text("# guardrails\n", encoding="utf-8")
    log = logging.getLogger("test.capture")
    written = execute.capture_prompts(sandbox, ["B-1", "B-2", "B-3"], run_dir, log)
    assert (run_dir / "prompts/B-1.prompt.txt").read_text() == "FIRST PROMPT\nsecond block"
    assert (run_dir / "prompts/B-1.CLAUDE.md").read_text() == "# guardrails\n"
    assert (run_dir / "prompts/B-2.prompt.txt").read_text() == "plain string prompt"
    assert not (run_dir / "prompts/B-2.CLAUDE.md").exists()  # missing CLAUDE.md skipped silently
    assert not list((run_dir / "prompts").glob("B-3*"))  # missing everything skipped silently
    assert sorted(written) == ["B-1.CLAUDE.md", "B-1.prompt.txt", "B-2.prompt.txt"]


def test_capture_prompts_logs_missing_sources_and_never_raises(tmp_path, caplog):
    run_dir = tmp_path / "run"
    logger = logging.getLogger("test.capture.missing")
    with caplog.at_level(logging.INFO, logger=logger.name):
        assert execute.capture_prompts(tmp_path / "none", ["B-9"], run_dir, logger) == []
    assert "B-9" in caplog.text and not (run_dir / "prompts").exists()
    bad = tmp_path / "sb"
    (bad / ".takt/traces/B-1").mkdir(parents=True)
    (bad / ".takt/traces/B-1/1.raw.jsonl").write_bytes(b"\xff\xfe not json\n{broken")
    assert execute.capture_prompts(bad, ["B-1"], run_dir, logger) == []


# ------------------------------------------------------------------ configuration recording


def test_guardrail_diff_for_overlay_and_baseline():
    base = configs.load_configuration("baseline")
    top = configs.load_configuration("top-placement")
    assert configs.guardrail_diff(base) == ""
    diff = configs.guardrail_diff(top)
    assert diff.startswith("--- templates/agents/") and "+++ top-placement/" in diff
    assert any(ln.startswith("+") and not ln.startswith("+++") for ln in diff.splitlines())
    d = configs.describe(top)
    assert d["name"] == "top-placement" and d["description"] and d["guardrail_diff"] == diff
    assert isinstance(d["models"], dict)
    assert configs.describe(base)["guardrail_diff"] == ""


def test_eval_json_records_configuration_descriptions_and_diffs(tmp_path, monkeypatch):
    def fake_cell(spec, spec_path, env):
        return RunResult(eval_id=spec.eval_id, takt_commit="c", config_name=spec.configuration.name,
                         config_fingerprint="f", suite=spec.suite, fixture=Path(spec.fixture_path).name,
                         rep=spec.rep, metrics={"common.bead_done": True})

    monkeypatch.setattr(cli, "_run_cell", fake_cell)
    assert cli.run_main(["--suite", "smoke", "--fixture", "smoke-tester", "--reps", "1", "--config", "baseline",
                         "--config", "top-placement", "--results-dir", str(tmp_path / "res")]) == 0
    (eval_dir,) = (tmp_path / "res").iterdir()
    info = json.loads((eval_dir / "eval.json").read_text())
    by = {c["name"]: c for c in info["configurations"]}
    assert by["baseline"]["guardrail_diff"] == "" and by["top-placement"]["guardrail_diff"]
    assert by["top-placement"]["description"] and "models" in by["top-placement"]
    assert "What changed" in (eval_dir / "report.html").read_text()
