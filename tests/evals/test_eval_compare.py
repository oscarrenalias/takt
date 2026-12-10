"""Plain-language ``report.py --compare``: what changed, the answer, labelled tables, per-task rows, warnings."""

from __future__ import annotations

import json
import re

import pytest

from evals.harness import cli, html_report, reporting, stats

HIT = "outcome.hidden_tests_pass"
DONE = "common.bead_done"
COST = "common.cost_usd"


def bool_agg(successes, n):
    lo, hi = stats.wilson_interval(successes, n)
    return {"kind": "bool", "rate": successes / n, "interval": [lo, hi], "n": n, "successes": successes}


def num(mean, n=25):
    return {"kind": "numeric", "mean": mean, "n": n}


def summary(config="baseline", fp="fp-a", commit="8eb4983deadbeef", models=None, runner="claude", fixtures=("f1",),
            metrics=None, per_fixture=None, suite="smoke", reps=5, date="2026-11-01", **extra):
    s = {
        "version": 2, "eval_id": "E-20261101-aaaaaa", "date": date, "suite": suite, "takt_commit": commit,
        "configuration": {"name": config, "fingerprint": fp},
        "models": models if models is not None else {"developer": "model-x"}, "runner": runner, "reps": reps,
        "fixtures": list(fixtures),
        "metrics": metrics if metrics is not None else {HIT: bool_agg(16, 25), DONE: bool_agg(20, 25), COST: num(0.11)},
        "per_fixture": per_fixture or {},
    }
    s.update(extra)
    return s


def old_summary(**kw):
    """A version 1 summary: no description, models, runner, guardrail diff, suite title or per-fixture data."""
    s = summary(**kw)
    for key in ("version", "date", "models", "runner", "reps", "per_fixture"):
        s.pop(key)
    return s


def split_technical(text):
    head, _, tail = text.partition("Technical details")
    return head, tail


# ---------------------------------------------------------------- labels and title


def test_title_and_label_use_suite_title_and_labels():
    a = summary()
    b = summary(config="top-placement", fp="fp-b", commit="1cbb00cabc", date="2026-12-01",
                models={"developer": "model-y"}, suite_title="Custom title", suite_question="Does it work?")
    text = reporting.render_compare(a, b)
    first = text.splitlines()[0]
    assert first == "# Custom title: baseline vs top-placement"
    assert "- **A**: baseline · 2026-11-01 · model-x · commit 8eb4983" in text
    assert "- **B**: top-placement · 2026-12-01 · model-y · commit 1cbb00c" in text
    page = html_report.render_compare_html(a, b)
    assert "<h1>Custom title: baseline vs top-placement</h1>" in page
    assert "baseline · 2026-11-01 · model-x · commit 8eb4983" in page  # full label only in What changed
    assert page.count("model-x · commit 8eb4983") == 1
    assert "Does it work?" in text.splitlines()[2]


def test_title_uses_commit_when_configuration_names_are_equal():
    d = reporting.build_compare_data(summary(commit="8eb4983deadbeef"), summary(commit="1cbb00cabc", fp="fp-b"))
    assert d["title"].endswith("baseline (8eb4983) vs baseline (1cbb00c)")


def test_not_meaningful_differences_render_neutral_and_clear_ones_keep_colour():
    quiet_a = {COST: num(0.139), DONE: bool_agg(20, 25)}
    quiet_b = {COST: num(0.141), DONE: bool_agg(20, 25)}
    d = reporting.build_compare_data(summary(metrics=quiet_a), summary(fp="x", metrics=quiet_b))
    cost = next(x for x in d["answers"] if x["metric"] == COST)
    assert "no meaningful difference" in cost["text"] and cost["tone"] == "neutral"
    page = html_report.render_compare_html(summary(metrics=quiet_a), summary(fp="x", metrics=quiet_b))
    assert 'class="better"' not in page and 'class="worse"' not in page
    assert 'class="arrow better' not in page and 'class="arrow worse' not in page
    few_a, few_b = {COST: num(0.10, 2)}, {COST: num(0.20, 2)}
    row = reporting.build_compare_data(summary(metrics=few_a), summary(fp="x", metrics=few_b))["headline"][0]
    assert row["arrow"] == "≈" and row["tone"] == "neutral"
    clear_a = {HIT: bool_agg(5, 25), COST: num(0.10)}
    clear_b = {HIT: bool_agg(24, 25), COST: num(0.20)}
    page = html_report.render_compare_html(summary(metrics=clear_a), summary(fp="x", metrics=clear_b))
    assert '<li class="better">' in page and '<li class="worse">' in page
    assert 'class="arrow better' in page and 'class="arrow worse' in page


def test_title_falls_back_to_suite_descriptor_title_and_question():
    d = reporting.build_compare_data(summary(), summary(fp="fp-b"))
    assert d["title"].startswith("Smoke: ") and "complete ordinary tasks" in d["question"]


# ---------------------------------------------------------------- what changed


@pytest.mark.parametrize("field,kwargs,expected", [
    ("configuration", {"config": "other"}, "Configuration changed (baseline -> other)"),
    ("guardrails", {"fp": "fp-b"}, "Guardrails changed"),
    ("models", {"models": {"developer": "model-y"}}, "Model changed (model-x -> model-y)"),
    ("runner", {"runner": "codex"}, "Runner changed (claude -> codex)"),
    ("commit", {"commit": "1cbb00cabc"}, "takt commit 8eb4983 -> 1cbb00c"),
])
def test_what_changed_detects_each_field(field, kwargs, expected):
    d = reporting.build_compare_data(summary(), summary(**kwargs))
    changed = {i["key"] for i in d["changed"]["items"] if i["state"] == "changed"}
    assert changed == {field}
    assert expected in d["changed"]["sentence"]
    assert "unchanged" in d["changed"]["sentence"]


def test_what_changed_sentence_reads_in_plain_words():
    d = reporting.build_compare_data(summary(), summary(fp="fp-b", commit="1cbb00cabc"))
    assert d["changed"]["sentence"] == "Guardrails changed; configuration, model, runner unchanged; takt commit 8eb4983 -> 1cbb00c"
    text = reporting.render_compare(summary(), summary(fp="fp-b", commit="1cbb00cabc"))
    assert "## What changed" in text and text.index("## What changed") < text.index("## The answer")


def test_what_changed_marks_old_summaries_not_recorded():
    d = reporting.build_compare_data(old_summary(), old_summary(fp="fp-b"))
    assert "model, runner not recorded" in d["changed"]["sentence"]
    assert "Guardrails changed" in d["changed"]["sentence"]


def test_guardrail_diffs_shown_with_colouring_and_not_recorded():
    diff = "--- templates/agents/developer.md\n+++ v/developer.md\n@@ -1 +1 @@\n-old line\n+new line\n"
    a = summary()
    b = summary(fp="fp-b")
    b["configuration"]["guardrail_diff"] = diff
    a["configuration"]["guardrail_diff"] = ""
    md = reporting.render_compare(a, b)
    assert "```diff" in md and "+new line" in md and "**A**: no changes" in md
    page = html_report.render_compare_html(a, b)
    assert "<details><summary>Guardrail changes versus the checked-in templates</summary>" in page
    assert '<span class="add">+new line</span>' in page and '<span class="del">-old line</span>' in page
    none = reporting.build_compare_data(summary(), summary(fp="fp-b"))
    assert none["guardrail_diffs"] == {"a": None, "b": None}
    assert "Guardrail changes" not in reporting.render_compare(summary(), summary(fp="fp-b"))
    half = reporting.render_compare(old_summary(), b)
    assert "**A**: not recorded" in half


# ---------------------------------------------------------------- the answer


def test_answer_sentences_use_labels_counts_and_confidence_without_intervals():
    a = summary(metrics={HIT: bool_agg(16, 25), DONE: bool_agg(20, 25), COST: num(0.11), "common.turns": num(12.0)})
    b = summary(fp="fp-b", metrics={HIT: bool_agg(24, 24), DONE: bool_agg(20, 25), COST: num(0.11),
                                    "common.turns": num(20.0)})
    d = reporting.build_compare_data(a, b)
    sentences = {x["metric"]: x["text"] for x in d["answers"]}
    assert sentences[HIT] == "Got the correct result in 24 of 24 runs (was 16 of 25) — clear difference."
    assert sentences[DONE] == "Completed the task in 20 of 25 runs (was 20 of 25) — no meaningful difference."
    assert sentences[COST] == "Cost per run $0.11 (was $0.11) — no meaningful difference."
    assert sentences["common.turns"] == "Agent turns 20 (was 12) — 67% higher."
    block = reporting.render_compare(a, b).split("## The answer")[1].split("## Headline results")[0]
    assert not re.search(r"[\[\]]|n=|%\s*\[", block) and "common." not in block and "outcome." not in block


def test_answer_confidence_phrases():
    def conf(a, b):
        return reporting.build_compare_data(summary(metrics={HIT: a}), summary(fp="x", metrics={HIT: b}))["answers"][0]["confidence"]

    assert conf(bool_agg(2, 10), bool_agg(9, 10)) == "clear difference"
    assert conf(bool_agg(5, 10), bool_agg(7, 10)) == "possible difference - run more repetitions to confirm"
    assert conf(bool_agg(5, 10), bool_agg(5, 10)) == "no meaningful difference"
    assert conf(bool_agg(1, 3), bool_agg(3, 3)) == "too few runs to tell"


def test_answer_handles_a_metric_missing_on_one_side():
    d = reporting.build_compare_data(summary(metrics={DONE: bool_agg(2, 5)}), summary(fp="x", metrics={HIT: bool_agg(3, 5), DONE: bool_agg(2, 5)}))
    text = next(x["text"] for x in d["answers"] if x["metric"] == HIT)
    assert text == "Got the correct result in 3 of 5 runs (not measured in A)."


# ---------------------------------------------------------------- tables


def test_headline_table_first_with_labels_and_raw_names_only_in_technical_details():
    metrics_a = {HIT: bool_agg(16, 25), DONE: bool_agg(20, 25), COST: num(0.11), "common.turns": num(12.0),
                 "common.tool_calls": num(30.0)}
    metrics_b = {**metrics_a, HIT: bool_agg(24, 24), COST: num(0.2), "common.tool_calls": num(31.0)}
    a, b = summary(metrics=metrics_a), summary(fp="fp-b", metrics=metrics_b)
    text = reporting.render_compare(a, b)
    head, tail = split_technical(text)
    assert text.index("## The answer") < text.index("## Headline results") < text.index("## All metrics") \
        < text.index("## Results by task") < text.index("## Technical details")
    table = head.split("## Headline results")[1].split("## All metrics")[0]
    rows = [ln.split("|")[1].strip() for ln in table.splitlines() if ln.startswith("| ") and "Measure" not in ln]
    assert rows == ["Correct result", "Task completed", "Cost per run", "Agent turns"]
    assert "| Correct result | 16 of 25 (64%) | 24 of 24 (100%) | ▲ better |" in table
    assert "| Cost per run | $0.11 | $0.20 | ▲ worse |" in table  # lower is better, so a rise is worse
    assert "| Task completed | 20 of 25 (80%) | 20 of 25 (80%) | ≈ |" in table
    assert "The hidden check written for this task passed." in table  # the (?) explanation
    other = head.split("## All metrics")[1].split("## Results by task")[0]
    assert "Tool calls" in other and "Correct result" not in other
    for raw in (HIT, DONE, COST, "common.turns", "common.tool_calls"):
        assert raw not in head, raw
        assert raw in tail, raw


def test_html_leads_with_what_changed_and_keeps_raw_names_in_technical_details():
    metrics = {HIT: bool_agg(16, 25), DONE: bool_agg(20, 25), COST: num(0.11), "common.tool_calls": num(30.0)}
    page = html_report.render_compare_html(summary(metrics=metrics),
                                           summary(fp="fp-b", metrics={**metrics, HIT: bool_agg(24, 24)}))
    assert page.index("What changed") < page.index("The answer") < page.index("Headline results") \
        < page.index("<summary>All metrics</summary>") < page.index("Results by task") < page.index("Technical details")
    head, tail = page.split('<details class="tech">')
    assert "Correct result" in head and "Got the correct result in 24 of 24 runs (was 16 of 25)" in head
    assert 'title="The hidden check written for this task passed."' in head
    for raw in (HIT, DONE, COST, "common.tool_calls"):
        assert raw not in head, raw
        assert raw in tail, raw
    assert "Tool calls" in head.split("<summary>All metrics</summary>")[1]
    assert not re.search(r"https?://", page)


# ---------------------------------------------------------------- per-task rows


def per_fixture_pair():
    a = {"alpha": {HIT: bool_agg(3, 3)}, "beta": {HIT: bool_agg(3, 3)}, "gamma": {HIT: bool_agg(1, 3)}}
    b = {"alpha": {HIT: bool_agg(1, 3)}, "beta": {HIT: bool_agg(2, 3)}, "gamma": {HIT: bool_agg(1, 3)}}
    return a, b


def test_per_task_rows_and_highlight():
    pa, pb = per_fixture_pair()
    a, b = summary(per_fixture=pa, fixtures=("alpha", "beta", "gamma")), summary(fp="x", per_fixture=pb, fixtures=("alpha", "beta", "gamma"))
    d = reporting.build_compare_data(a, b)
    rows = {t["name"]: t for t in d["tasks"]}
    assert set(rows) == {"alpha", "beta", "gamma"}
    assert (rows["alpha"]["a"], rows["alpha"]["b"], rows["alpha"]["differs"]) == ("3 of 3", "1 of 3", True)
    assert rows["beta"]["differs"] is True  # 3/3 vs 2/3 is exactly a third apart
    assert rows["gamma"]["differs"] is False
    assert rows["alpha"]["result"] == "Correct result"
    md = reporting.render_compare(a, b).split("## Results by task")[1].split("## Technical details")[0]
    assert re.search(r"\| alpha \| Correct result \| 3 of 3 \| 1 of 3 \| yes \|", md)
    assert re.search(r"\| gamma \| Correct result \| 1 of 3 \| 1 of 3 \|  \|", md)
    page = html_report.render_compare_html(a, b)
    assert page.count('<tr class="differs">') == 2 and '<tr class="">' in page


def test_per_task_falls_back_to_task_completed_and_handles_one_sided_fixture():
    a = summary(per_fixture={"only-a": {DONE: bool_agg(2, 2)}, "both": {DONE: bool_agg(2, 2)}})
    b = summary(fp="x", per_fixture={"both": {DONE: bool_agg(2, 2)}})
    rows = {t["name"]: t for t in reporting.build_compare_data(a, b)["tasks"]}
    assert rows["only-a"]["result"] == "Task completed" and rows["only-a"]["b"] == "n/a" and not rows["only-a"]["differs"]


def test_per_task_not_recorded_for_old_summaries():
    text = reporting.render_compare(old_summary(), old_summary(fp="x"))
    assert "Per-task results not recorded." in text
    assert "not recorded" in html_report.render_compare_html(old_summary(), old_summary(fp="x"))


# ---------------------------------------------------------------- warnings


def warnings_of(a, b):
    return reporting.build_compare_data(a, b)["warnings"]


def test_warning_different_suites():
    w = warnings_of(summary(suite="smoke"), summary(fp="x", suite="other-suite"))
    assert any("different suites (smoke and other-suite)" in x and "not directly comparable" in x for x in w)


def test_warning_different_fixture_sets_lists_added_and_removed():
    w = warnings_of(summary(fixtures=("f1", "f2")), summary(fp="x", fixtures=("f1", "f3")))
    text = " ".join(w)
    assert "different tasks" in text and "only in A: f2" in text and "only in B: f3" in text


def test_warning_identical_fingerprints_and_none_otherwise():
    assert any("Nothing changed between these runs" in x for x in warnings_of(summary(), summary()))
    assert not any("Nothing changed" in x for x in warnings_of(summary(), summary(fp="other")))


def test_warning_small_samples():
    w = warnings_of(summary(reps=3), summary(fp="x", reps=10))
    assert any("Fewer than 5 runs per task (A: 3, B: 10)" in x for x in w)
    assert not any("Fewer than" in x for x in warnings_of(summary(reps=5), summary(fp="x", reps=5)))
    assert not any("Fewer than" in x for x in warnings_of(old_summary(), old_summary(fp="x")))


def test_warnings_render_at_the_top_in_markdown_and_html():
    a, b = summary(reps=2, fixtures=("f1",)), summary(reps=2, fixtures=("f2",))
    text = reporting.render_compare(a, b)
    assert text.index("> **Warning**") < text.index("## What changed")
    page = html_report.render_compare_html(a, b)
    assert page.count('class="warn"') == 3 and page.index('class="warn"') < page.index("What changed</h2>")


# ---------------------------------------------------------------- old summaries, escaping


def test_old_format_summaries_still_compare_in_markdown_and_html():
    a, b = old_summary(), old_summary(fp="fp-b", config="variant")
    text = reporting.render_compare(a, b)
    assert "variant · 2026-11-01 · commit 8eb4983" in text and "model, runner not recorded" in text
    page = html_report.render_compare_html(a, b)
    assert "<table" in page and "Got the correct result" in page


def test_html_escapes_summary_strings():
    page = html_report.render_compare_html(summary(config="<script>x</script>"), summary(fp="x", suite_title="<b>t</b>"))
    assert "<script>x</script>" not in page
    assert "&lt;script&gt;x&lt;/script&gt;" in page and "&lt;b&gt;t&lt;/b&gt;" in page


# ---------------------------------------------------------------- CLI


def write_pair(tmp_path):
    a, b = tmp_path / "a" / "a.json", tmp_path / "b" / "b.json"
    for p in (a, b):
        p.parent.mkdir()
    a.write_text(json.dumps(summary()), encoding="utf-8")
    b.write_text(json.dumps(summary(fp="fp-b")), encoding="utf-8")
    return a, b


def test_cli_writes_compare_html_next_to_b_by_default(tmp_path, capsys, monkeypatch):
    opened = []
    monkeypatch.setattr(cli, "_open_in_browser", lambda p: opened.append(p))
    a, b = write_pair(tmp_path)
    assert cli.report_main(["--compare", str(a), str(b)]) == 0
    out = capsys.readouterr().out
    page = b.parent / "compare.html"
    assert page.is_file() and "<h1>" in page.read_text(encoding="utf-8")
    assert "## What changed" in out and f"wrote {page.resolve()}" in out
    assert not (a.parent / "compare.html").exists() and not opened


def test_cli_html_out_and_open(tmp_path, capsys, monkeypatch):
    opened = []
    monkeypatch.setattr(cli, "_open_in_browser", lambda p: opened.append(p))
    a, b = write_pair(tmp_path)
    target = tmp_path / "custom.html"
    assert cli.report_main(["--compare", str(a), str(b), "--html-out", str(target), "--open"]) == 0
    assert target.is_file() and not (b.parent / "compare.html").exists()
    assert opened == [target]
    assert cli.report_main(["--compare", str(a), str(b), "--open"]) == 0
    assert opened[-1] == (b.parent / "compare.html").resolve()
