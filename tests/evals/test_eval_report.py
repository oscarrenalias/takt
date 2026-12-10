"""Stats, history, report rendering and the run.py / report.py command lines."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import pytest

from evals.harness import cli, execute, history, reporting, stats
from evals.harness.models import RunResult, RunSpec

# ---------------------------------------------------------------- stats


def test_wilson_interval_edges():
    lo, hi = stats.wilson_interval(3, 3)
    assert hi == 1.0 and 0.4 < lo < 0.5
    lo, hi = stats.wilson_interval(0, 3)
    assert lo == 0.0 and 0.5 < hi < 0.6
    assert stats.wilson_interval(0, 0) == (0.0, 1.0)
    lo, hi = stats.wilson_interval(1, 2)
    assert lo < 0.5 < hi and 0.0 < lo and hi < 1.0
    assert stats.wilson_interval(10, 3) == stats.wilson_interval(3, 3)  # successes clamped to n
    assert stats.wilson_interval(-4, 3) == stats.wilson_interval(0, 3)
    for s, n in [(0, 1), (1, 1), (5, 9)]:
        lo, hi = stats.wilson_interval(s, n)
        assert 0.0 <= lo <= hi <= 1.0


def test_aggregate_metric_bool_numeric_none():
    b = stats.aggregate_metric([True, False, None, True])
    assert b["kind"] == "bool" and b["n"] == 3 and b["successes"] == 2 and b["rate"] == pytest.approx(2 / 3)
    assert b["interval"] == stats.wilson_interval(2, 3)
    n = stats.aggregate_metric([1, 2, 3, None])
    assert n == {"kind": "numeric", "mean": 2.0, "n": 3}
    assert stats.aggregate_metric([None, None]) == {"kind": "numeric", "mean": None, "n": 0}
    assert stats.aggregate_metric([]) == {"kind": "numeric", "mean": None, "n": 0}
    mixed = stats.aggregate_metric([True, 3, 1.0])  # mixed bool and numeric are numeric
    assert mixed["kind"] == "numeric" and mixed["n"] == 3 and mixed["mean"] == pytest.approx((1 + 3 + 1) / 3)


def _run(fixture="f1", config="baseline", status="ok", metrics=None, suite="smoke", rep=1, **kw) -> RunResult:
    return RunResult(eval_id="E-20260101-abc123", takt_commit="c0ffee", config_name=config, config_fingerprint="fp1",
                     suite=suite, fixture=fixture, status=status, metrics=metrics or {}, rep=rep, **kw)


def test_aggregate_runs_excludes_harness_errors_groups_and_accepts_dicts():
    runs = [
        _run(metrics={"m": True}), _run(metrics={"m": True}, rep=2), _run(metrics={"m": False}, rep=3),
        _run(status="harness_error", metrics={"m": False}, rep=4),
        _run(fixture="f2", metrics={"m": True}),
    ]
    agg = stats.aggregate_runs(runs)
    assert set(agg) == {("smoke", "baseline")}
    assert agg[("smoke", "baseline")]["m"]["n"] == 4 and agg[("smoke", "baseline")]["m"]["successes"] == 3
    by_fx = stats.aggregate_runs(runs, by_fixture=True)
    assert by_fx[("smoke", "baseline", "f1")]["m"]["n"] == 3
    assert by_fx[("smoke", "baseline", "f2")]["m"]["n"] == 1
    as_dicts = stats.aggregate_runs([r.to_dict() for r in runs])
    assert as_dicts == agg
    kept = stats.aggregate_runs(runs, exclude_status=())
    assert kept[("smoke", "baseline")]["m"]["n"] == 5


def test_intervals_overlap_boundaries():
    assert stats.intervals_overlap((0.0, 0.5), (0.5, 1.0))  # touching counts
    assert not stats.intervals_overlap((0.0, 0.4), (0.5, 1.0))
    assert stats.intervals_overlap((0.2, 0.8), (0.3, 0.4))


# ---------------------------------------------------------------- history


def write_results(tmp_path: Path, runs: list[RunResult], info: dict | None = None, name="E-20260102-abc123") -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "runs.jsonl").write_text("".join(json.dumps(r.to_dict()) + "\n" for r in runs), encoding="utf-8")
    if info is not None:
        (d / "eval.json").write_text(json.dumps(info), encoding="utf-8")
    return d


def test_history_filename_one_file_per_suite_and_config_and_excludes_errors(tmp_path):
    models = {"developer": "claude-sonnet-5-5", "review": "claude-sonnet-5-5"}
    runs = [
        _run(metrics={"m": True, "n": 2.0}, models=models), _run(metrics={"m": True, "n": 4.0}, models=models, rep=2),
        _run(metrics={"m": False, "n": 3.0}, models=models, rep=3),
        _run(status="harness_error", metrics={"m": False}, models=models, rep=4, error="boom"),
        _run(config="minimal", metrics={"m": True}, models=models),
        _run(suite="memory-usage", metrics={"m": False}, models={"a": "x", "b": "y"}),
    ]
    results = write_results(tmp_path, runs, {"eval_id": "E-20260102-abc123"})
    out = history.write_summaries(results, tmp_path / "hist")
    names = sorted(p.name for p in out)
    assert names == [
        "20260101-memory-usage-baseline-mixed-abc123.json",
        "20260101-smoke-baseline-claude-sonnet-5-5-abc123.json",
        "20260101-smoke-minimal-claude-sonnet-5-5-abc123.json",
    ]
    summary = history.load_summary(tmp_path / "hist" / "20260101-smoke-baseline-claude-sonnet-5-5-abc123.json")
    assert summary == json.loads((tmp_path / "hist" / names[1]).read_text(encoding="utf-8"))
    assert summary["status_counts"] == {"harness_error": 1, "ok": 3}
    assert summary["metrics"]["m"]["n"] == 3 and summary["metrics"]["n"]["mean"] == 3.0
    assert summary["per_fixture"]["f1"]["m"]["n"] == 3
    assert summary["reps"] == 3 and summary["date"] == "2026-01-01" and summary["fixtures"] == ["f1"]
    assert summary["configuration"] == {"name": "baseline", "fingerprint": "fp1"}
    assert isinstance(summary["metrics"]["m"]["interval"], list)


def test_history_model_slug_default_and_reps_is_max_non_error(tmp_path):
    runs = [_run(fixture="a", metrics={"m": True}), _run(fixture="a", rep=2, metrics={"m": True}),
            _run(fixture="b", metrics={"m": True}), _run(fixture="b", rep=2, status="harness_error")]
    (path,) = history.write_summaries(write_results(tmp_path, runs), tmp_path / "h")
    assert "-default-" in path.name
    assert history.load_summary(path)["reps"] == 2


def test_read_runs_missing_files(tmp_path):
    with pytest.raises(FileNotFoundError):
        history.read_runs(tmp_path)
    d = write_results(tmp_path, [_run()])
    runs, info = history.read_runs(d)
    assert info == {} and len(runs) == 1


# ---------------------------------------------------------------- reporting


def _write_trace(results: Path, rel: str, events: list[dict]) -> Path:
    run_dir = results / rel
    tdir = run_dir / "traces" / "B-1"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "1.events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return run_dir


# Scenario: eval-harness / Reports and history / Report excludes harness errors from rates
def test_report_excludes_harness_errors_from_rates(tmp_path):
    results = tmp_path / "E-20260102-abc123"
    runs = [_run(metrics={"common.bead_done": True}, rep=i) for i in (1, 2, 3)]
    runs[2].metrics["common.bead_done"] = False
    runs.append(_run(status="harness_error", rep=4, error="sandbox exploded", metrics={"common.bead_done": False}))
    write_results(tmp_path, runs, {"matrix": {"configs": ["baseline"]}})
    text = reporting.render_report(results)
    row = next(ln for ln in text.splitlines() if ln.startswith("| baseline") and "(n=" in ln)
    assert "66.7%" in row and "(n=3)" in row
    errors = text.split("## Harness errors", 1)[1]
    assert "sandbox exploded" in errors and "f1" in errors
    assert "harness_error=1" in text and "ok=3" in text


def test_report_baseline_choice_and_na_for_codex(tmp_path):
    runs = [
        _run(config="zeta", metrics={"common.tool_calls": None, "common.bead_done": True}, runner="codex"),
        _run(config="alpha", metrics={"common.tool_calls": 4, "common.bead_done": True}),
    ]
    d = write_results(tmp_path, runs, {"matrix": {"configs": ["zeta", "alpha"]}})
    text = reporting.render_report(d)
    assert "**Baseline configuration**: zeta" in text  # no 'baseline' config -> first listed
    codex_rows = [ln for ln in text.splitlines() if ln.startswith("| zeta")]
    assert any("n/a" in ln for ln in codex_rows)
    runs.append(_run(config="baseline", metrics={"common.bead_done": True}))
    d2 = write_results(tmp_path / "x", runs, None)
    assert "**Baseline configuration**: baseline" in reporting.render_report(d2)


def test_report_drilldown_limits_and_content(tmp_path):
    results = tmp_path / "E-20260102-abc123"
    events = [{"kind": "tool_call", "tool": "Read", "input": {"file_path": f"/x/f{i}.py"}, "result_excerpt": ""}
              for i in range(15)]
    events.insert(2, {"kind": "tool_call", "tool": "Bash", "input": {"command": '$TAKT_CMD memory search "gotcha"'},
                      "result_excerpt": "found the INVOICEKIT_TZ entry"})
    run_dir = _write_trace(results, "runs/smoke/f1/baseline/1", events)
    (run_dir / "hidden-checks.json").write_text(
        json.dumps({"hidden_tests": {"pass": False, "output": "AssertionError: tax wrong"}}), encoding="utf-8")
    runs = [_run(suite="memory-usage", metrics={"common.bead_done": False}, artifact_path=str(run_dir))]
    write_results(tmp_path, runs, None)
    text = reporting.render_report(results)
    drill = text.split("## Failure drill-down", 1)[1].split("## Harness errors", 1)[0]
    listed = [ln for ln in drill.splitlines() if re.match(r"^\d+\. `", ln)]
    assert len(listed) == 10
    assert "memory search" in drill and "found the INVOICEKIT_TZ entry" in drill
    assert "AssertionError: tax wrong" in drill
    assert str(run_dir) in drill


def test_report_survives_missing_artifacts_and_fixtures(tmp_path):
    results = tmp_path / "E-20260102-abc123"
    runs = [_run(suite="nosuch", fixture="ghost", metrics={"common.bead_done": False},
                 artifact_path=str(tmp_path / "does-not-exist"))]
    write_results(tmp_path, runs, None)
    text = reporting.render_report(results)
    assert "ghost" in text and "no trace events available" in text
    runs2 = [_run(metrics={"common.bead_done": False}, artifact_path=None)]
    write_results(tmp_path / "y", runs2, None)
    assert "Failure drill-down" in reporting.render_report(tmp_path / "y" / "E-20260102-abc123")


def _summary(config="baseline", fp="aaa", fixtures=("f1",), metrics=None, suite="smoke", eval_id="E-1"):
    return {"eval_id": eval_id, "suite": suite, "takt_commit": "c", "configuration": {"name": config, "fingerprint": fp},
            "fixtures": list(fixtures), "metrics": metrics or {}}


def _bool(successes, n):
    lo, hi = stats.wilson_interval(successes, n)
    return {"kind": "bool", "rate": successes / n, "interval": [lo, hi], "n": n, "successes": successes}


# Scenario: eval-harness / Reports and history / Compare two history summaries
def test_compare_prints_a_b_and_delta_per_metric(tmp_path):
    a = _summary(metrics={"memory.searched": _bool(1, 3), "common.cost_usd": {"kind": "numeric", "mean": 1.0, "n": 3}})
    b = _summary(config="top-placement", fp="bbb", eval_id="E-2",
                 metrics={"memory.searched": _bool(3, 3), "common.cost_usd": {"kind": "numeric", "mean": 1.5, "n": 3}})
    text = reporting.render_compare(a, b)
    assert "baseline" in text and "top-placement" in text
    row = next(ln for ln in text.splitlines() if ln.startswith("| memory.searched"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[1].startswith("33.3%") and cells[2].startswith("100.0%")
    assert cells[3] == "+66.7pp"
    cost = next(ln for ln in text.splitlines() if ln.startswith("| common.cost_usd"))
    assert "+0.5" in cost and cost.strip().endswith("n/a |")
    # works from files too
    pa, pb = tmp_path / "a.json", tmp_path / "b.json"
    pa.write_text(json.dumps(a), encoding="utf-8")
    pb.write_text(json.dumps(b), encoding="utf-8")
    assert reporting.render_compare(pa, pb) == text


def test_compare_warnings_and_overlap():
    a = _summary(fixtures=("f1", "f2"), metrics={"m": _bool(0, 10)})
    b = _summary(fixtures=("f1",), metrics={"m": _bool(10, 10)})
    text = reporting.render_compare(a, b)
    assert "fixture sets differ" in text and "f2" in text
    assert "fingerprints are identical" in text
    row = next(ln for ln in text.splitlines() if ln.startswith("| m "))
    assert row.rstrip().endswith("no |")
    same = reporting.render_compare(_summary(metrics={"m": _bool(2, 3)}), _summary(fp="zzz", metrics={"m": _bool(3, 3)}))
    assert next(ln for ln in same.splitlines() if ln.startswith("| m ")).rstrip().endswith("yes |")
    assert "differ" not in same


# ---------------------------------------------------------------- CLI


def _fake_proc(returncode=0):
    class P:
        def __init__(self):
            self.returncode = returncode

        def communicate(self):
            return ("", None)

    return P()


@pytest.fixture
def stub_spawn(monkeypatch):
    """Replace execute.spawn: records calls, optionally writes run.json like the executor would."""
    state = {"calls": [], "active": 0, "peak": 0, "write": True, "status": "ok", "lock": threading.Lock()}

    def spawn(spec_path, repo_root, env=None):
        with state["lock"]:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            state["calls"].append(Path(spec_path))
        time.sleep(0.05)
        spec = RunSpec.from_dict(json.loads(Path(spec_path).read_text(encoding="utf-8")))
        if state["write"]:
            run_dir = execute.run_dir_for(spec)
            run_dir.mkdir(parents=True, exist_ok=True)
            res = RunResult(eval_id=spec.eval_id, takt_commit="c0ffee", config_name=spec.configuration.name,
                            config_fingerprint="fp", suite=spec.suite, fixture=Path(spec.fixture_path).name,
                            status=state["status"], rep=spec.rep, metrics={"common.bead_done": True},
                            models={"developer": "claude-x"}, artifact_path=str(run_dir))
            (run_dir / "run.json").write_text(json.dumps(res.to_dict()), encoding="utf-8")
        with state["lock"]:
            state["active"] -= 1
        return _fake_proc()

    monkeypatch.setattr(execute, "spawn", spawn)
    return state


def test_list_shows_two_suites_thirteen_fixtures_five_configs(capsys):
    assert cli.run_main(["--list"]) == 0
    out = capsys.readouterr().out
    suite_lines = re.findall(r"^  (\S+) \((\d+) fixtures\)$", out, re.M)
    assert [(s, int(n)) for s, n in suite_lines] == [("memory-usage", 8), ("smoke", 5)]
    assert sum(int(n) for _, n in suite_lines) == 13
    config_section = out.split("Configurations:", 1)[1]
    assert re.findall(r"^  - (\S+)$", config_section, re.M) == [
        "accountability",
        "baseline",
        "minimal",
        "top-minimal",
        "top-placement",
    ]


# Criterion 16
def test_documented_dry_run_reports_78_runs_and_runs_nothing(capsys, stub_spawn):
    argv = ["--suite", "smoke", "--suite", "memory-usage", "--dry-run", "--config", "baseline",
            "--config", "top-placement", "--reps", "3"]
    assert cli.run_main(argv) == 0
    out = capsys.readouterr().out
    assert "Total runs: 78" in out
    assert stub_spawn["calls"] == []


def test_dry_run_with_model_names_derived_configuration(capsys):
    assert cli.run_main(["--suite", "smoke", "--fixture", "smoke-tester", "--dry-run", "--reps", "2",
                         "--model", "claude-opus-5-5"]) == 0
    out = capsys.readouterr().out
    assert "baseline@claude-opus-5-5" in out and "Total runs: 2" in out


def test_eval_id_format():
    assert re.fullmatch(r"E-\d{8}-[0-9a-f]{6}", cli.new_eval_id())


@pytest.mark.parametrize(("argv", "message"), [
    (["--suite", "nope", "--dry-run"], "unknown suite"),
    (["--suite", "smoke", "--fixture", "ghost", "--dry-run"], "ghost"),
    (["--suite", "smoke", "--config", "nonexistent", "--dry-run"], "configuration not found"),
])
def test_selection_errors_exit_2(argv, message, capsys):
    assert cli.run_main(argv) == 2
    assert message in capsys.readouterr().err


def test_suite_required_without_list():
    with pytest.raises(SystemExit) as exc:
        cli.run_main([])
    assert exc.value.code == 2


def test_run_writes_runs_jsonl_eval_json_report_and_respects_parallel_cap(tmp_path, capsys, stub_spawn):
    argv = ["--suite", "smoke", "--fixture", "smoke-tester", "--fixture", "smoke-feature", "--reps", "3",
            "--parallel", "2", "--results-dir", str(tmp_path / "res")]
    assert cli.run_main(argv) == 0
    (eval_dir,) = (tmp_path / "res").iterdir()
    assert re.fullmatch(r"E-\d{8}-[0-9a-f]{6}", eval_dir.name)
    lines = (eval_dir / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 6 and all(json.loads(ln)["status"] == "ok" for ln in lines)
    info = json.loads((eval_dir / "eval.json").read_text(encoding="utf-8"))
    assert info["matrix"]["runs"] == 6 and info["parallel"] == 2 and info["finished_at"]
    assert info["matrix"]["configs"] == ["baseline"]
    assert (eval_dir / "report.md").read_text(encoding="utf-8").startswith("# Smoke")
    assert 1 < stub_spawn["peak"] <= 2
    assert len(stub_spawn["calls"]) == 6


def test_missing_run_json_becomes_harness_error(tmp_path, stub_spawn):
    stub_spawn["write"] = False
    assert cli.run_main(["--suite", "smoke", "--fixture", "smoke-tester", "--reps", "1",
                         "--results-dir", str(tmp_path / "res")]) == 0
    (eval_dir,) = (tmp_path / "res").iterdir()
    (rec,) = [json.loads(ln) for ln in (eval_dir / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rec["status"] == "harness_error" and "no run.json" in rec["error"]


def test_record_writes_history_and_report_main_roundtrip(tmp_path, capsys, stub_spawn, monkeypatch):
    hist = tmp_path / "history"
    monkeypatch.setattr(cli, "HISTORY_DIR", hist)
    assert cli.run_main(["--suite", "smoke", "--fixture", "smoke-tester", "--reps", "2", "--record",
                         "--results-dir", str(tmp_path / "res")]) == 0
    written = list(hist.glob("*.json"))
    assert len(written) == 1 and "smoke-baseline" in written[0].name
    assert history.load_summary(written[0])["metrics"]["common.bead_done"]["n"] == 2
    (eval_dir,) = (tmp_path / "res").iterdir()
    (eval_dir / "report.md").unlink()
    capsys.readouterr()
    assert cli.report_main([str(eval_dir)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Smoke")
    assert (eval_dir / "report.md").read_text(encoding="utf-8") in out
    assert (eval_dir / "report.html").is_file() and "report.html" in out


def test_report_main_compare_and_errors(tmp_path, capsys):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(_summary(metrics={"m": _bool(1, 3)})), encoding="utf-8")
    b.write_text(json.dumps(_summary(fp="x", config="minimal", metrics={"m": _bool(3, 3)})), encoding="utf-8")
    assert cli.report_main(["--compare", str(a), str(b)]) == 0
    out = capsys.readouterr().out
    assert "| m " in out and "+66.7pp" in out
    assert cli.report_main([str(tmp_path / "nowhere")]) == 2
    with pytest.raises(SystemExit) as exc:
        cli.report_main([])
    assert exc.value.code == 2


def test_numeric_means_are_rounded_sensibly_in_markdown_and_html():
    from evals.harness import html_report

    turns = {"kind": "numeric", "mean": 15.066666, "n": 3}
    cost = {"kind": "numeric", "mean": 0.18237, "n": 3}
    assert reporting._fmt_agg(turns, "common.turns") == "15.1 (n=3)"
    assert reporting._fmt_agg(cost, "common.cost_usd") == "$0.18 (n=3)"
    assert reporting._fmt_agg({"kind": "numeric", "mean": 12.0, "n": 2}, "common.turns") == "12 (n=2)"
    assert reporting._fmt_agg({"kind": "numeric", "mean": 12345.6, "n": 2}, "common.tool_calls") == "12,346 (n=2)"
    assert "15.1" in html_report._agg_cell(turns, metric="common.turns") and "15.07" not in html_report._agg_cell(turns, metric="common.turns")
    assert "$0.18" in html_report._agg_cell(cost, metric="common.cost_usd")
    assert "$0.18" in html_report._heat_cell(cost, "common.cost_usd")
