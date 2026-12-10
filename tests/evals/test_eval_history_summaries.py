"""History summaries: control exclusions match the run report; descriptive fields are recorded; old files load."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from evals.harness import history, reporting
from evals.harness.models import RunResult

DONE = "common.bead_done"
COST = "common.cost_usd"


def make_suites(root: Path) -> Path:
    """A throwaway suite with one ordinary task and one control task; the control block excludes bead_done."""
    suite = root / "ctl"
    suite.mkdir(parents=True)
    (suite / "suite.yaml").write_text(yaml.safe_dump({
        "title": "Control suite", "question": "Does the control exclusion apply?",
        "headline_metrics": [DONE, COST],
        "control": {"label": "holdout", "excluded_metrics": [DONE]},
    }), encoding="utf-8")
    for name, extra in (("main-task", {}), ("holdout-task", {"kind": "control"})):
        d = suite / name
        d.mkdir()
        (d / "fixture.yaml").write_text(yaml.safe_dump({
            "name": name, "target": "invoicekit", "scorers": [],
            "beads": [{"alias": "a", "agent": "developer", "title": name}], **extra}), encoding="utf-8")
    return root


def run(fixture, rep, done, config="baseline", suite="ctl", **kw):
    return RunResult(eval_id="E-20261101-abc123", takt_commit="c0ffee1", config_name=config, config_fingerprint="fp-" + config,
                     suite=suite, fixture=fixture, rep=rep, runner="claude", models={"developer": "model-x"},
                     metrics={DONE: done, COST: 0.1}, **kw)


def write_results(tmp_path: Path, runs, info=None) -> Path:
    d = tmp_path / "E-20261101-abc123"
    d.mkdir(parents=True)
    (d / "runs.jsonl").write_text("".join(json.dumps(r.to_dict()) + "\n" for r in runs), encoding="utf-8")
    if info is not None:
        (d / "eval.json").write_text(json.dumps(info), encoding="utf-8")
    return d


def only(paths):
    assert len(paths) == 1
    return history.load_summary(paths[0])


def test_control_excluded_metrics_are_aggregated_over_non_control_fixtures_only(tmp_path):
    suites = make_suites(tmp_path / "suites")
    runs = [run("main-task", r, True) for r in (1, 2, 3)] + [run("holdout-task", r, False) for r in (1, 2)]
    results = write_results(tmp_path, runs)
    summary = only(history.write_summaries(results, tmp_path / "h", suites))
    assert summary["metrics"][DONE]["n"] == 3 and summary["metrics"][DONE]["successes"] == 3
    assert summary["metrics"][COST]["n"] == 5  # metrics the control block does not exclude cover every run
    assert summary["per_fixture"]["holdout-task"][DONE]["n"] == 2  # per-fixture blocks are untouched
    # the same number the run report shows
    view = reporting.build_views(runs, {}, ["baseline"], None, suites)[0]
    assert view["scoreboard"][0]["cells"][DONE]["text"] == "3 of 3"


def test_without_a_control_block_every_run_counts(tmp_path):
    runs = [run("main-task", r, True, suite="nosuch") for r in (1, 2)] + [run("holdout-task", 1, False, suite="nosuch")]
    summary = only(history.write_summaries(write_results(tmp_path, runs), tmp_path / "h", tmp_path / "none"))
    assert summary["metrics"][DONE]["n"] == 3


def test_summary_records_what_was_compared(tmp_path):
    suites = make_suites(tmp_path / "suites")
    info = {"configurations": [
        {"name": "baseline", "description": "Checked-in guardrails", "models": {"developer": "model-x"},
         "guardrail_diff": ""},
        {"name": "variant", "description": "A shorter prompt", "models": {}, "guardrail_diff": "--- a\n+++ b\n+x\n"}]}
    runs = [run("main-task", 1, True), run("main-task", 1, True, config="variant")]
    paths = history.write_summaries(write_results(tmp_path, runs, info), tmp_path / "h", suites)
    by_cfg = {history.load_summary(p)["configuration"]["name"]: history.load_summary(p) for p in paths}
    base, var = by_cfg["baseline"], by_cfg["variant"]
    assert base["version"] == history.SUMMARY_VERSION == 2
    assert base["configuration"]["description"] == "Checked-in guardrails"
    assert base["configuration"]["guardrail_diff"] == ""
    assert var["configuration"]["description"] == "A shorter prompt" and var["configuration"]["guardrail_diff"].startswith("--- a")
    assert base["models"] == {"developer": "model-x"} and base["runner"] == "claude"
    assert base["suite_title"] == "Control suite" and base["suite_question"] == "Does the control exclusion apply?"
    assert base["configuration"]["fingerprint"] == "fp-baseline"


def test_summary_without_eval_json_or_suite_sources_still_writes(tmp_path):
    summary = only(history.write_summaries(write_results(tmp_path, [run("main-task", 1, True, suite="nosuch")]),
                                           tmp_path / "h", tmp_path / "none"))
    cfg = summary["configuration"]
    assert "description" not in cfg and "guardrail_diff" not in cfg  # not recorded, as opposed to recorded empty
    assert summary["suite_title"] == "nosuch" and summary["suite_question"]


def test_recorded_summaries_compare_and_show_recorded_fields(tmp_path):
    suites = make_suites(tmp_path / "suites")
    info = {"configurations": [{"name": "baseline", "description": "d", "models": {}, "guardrail_diff": ""}]}
    a = only(history.write_summaries(write_results(tmp_path / "a", [run("main-task", 1, True)], info), tmp_path / "ha", suites))
    text = reporting.render_compare(a, {**a, "configuration": {**a["configuration"], "fingerprint": "other"}})
    assert text.startswith("# Control suite: baseline (c0ffee1) vs ")
    assert "baseline · 2026-11-01 · model-x · commit c0ffee1" in text
    assert "Does the control exclusion apply?" in text


@pytest.mark.parametrize("drop", [("version",), ("models", "runner"), ("per_fixture", "reps")])
def test_old_summaries_without_new_fields_load_and_compare(tmp_path, drop):
    suites = make_suites(tmp_path / "suites")
    runs = [run("main-task", r, True) for r in (1, 2, 3, 4, 5)]
    new = only(history.write_summaries(write_results(tmp_path, runs), tmp_path / "h", suites))
    old = {k: v for k, v in new.items() if k not in drop + ("suite_title", "suite_question")}
    old["configuration"] = {"name": "baseline", "fingerprint": "fp-old"}
    path = tmp_path / "old.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    loaded = history.load_summary(path)
    assert "suite_title" not in loaded
    text = reporting.render_compare(path, new)
    assert text.startswith("# ") and "## What changed" in text and "Guardrails changed" in text
