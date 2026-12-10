"""HTML report: self-contained output, parity with the Markdown numbers, escaping, links and CLI flags."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from evals.harness import cli, html_report, reporting, stats
from evals.harness.models import RunResult


def _run(fixture="f1", config="baseline", status="ok", metrics=None, suite="smoke", rep=1, **kw) -> RunResult:
    return RunResult(eval_id="E-20260101-abc123", takt_commit="c0ffee", config_name=config,
                     config_fingerprint=f"fp-{config}", suite=suite, fixture=fixture, status=status,
                     metrics=metrics or {}, rep=rep, **kw)


def _write(tmp_path: Path, runs: list[RunResult], info: dict | None = None) -> Path:
    d = tmp_path / "E-20260102-abc123"
    d.mkdir(parents=True, exist_ok=True)
    (d / "runs.jsonl").write_text("".join(json.dumps(r.to_dict()) + "\n" for r in runs), encoding="utf-8")
    if info is not None:
        (d / "eval.json").write_text(json.dumps(info), encoding="utf-8")
    return d


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.hrefs: list[str] = []
        self.attrs: list[tuple[str, str | None]] = []
        self.scripts: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += attrs
        self.hrefs += [v for k, v in attrs if k == "href" and v]
        self._in_script = tag == "script"

    def handle_endtag(self, tag):
        self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.scripts.append(data)


def _parse(page: str) -> _Collector:
    c = _Collector()
    c.feed(page)
    c.close()
    return c


def _results(tmp_path: Path, with_artifacts=True) -> Path:
    results = tmp_path / "E-20260102-abc123"
    run_dir = results / "runs" / "smoke" / "f1" / "baseline" / "1"
    tdir = run_dir / "traces" / "B-1"
    tdir.mkdir(parents=True)
    events = [
        {"kind": "tool_call", "tool": "Bash", "input": {"command": '$TAKT_CMD memory search "<script>alert(1)</script>"'},
         "result_excerpt": "<script>alert(1)</script>"},
        {"kind": "tool_call", "tool": "Read", "input": {"file_path": "/a/b.py"}},
    ]
    (tdir / "1.events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    if with_artifacts:
        for name in ("final.diff", "harness.log", "run.json"):
            (run_dir / name).write_text("x", encoding="utf-8")
        (run_dir / "hidden-checks.json").write_text(
            json.dumps({"hidden_tests": {"pass": False, "output": "boom <b>bold</b>"}}), encoding="utf-8")
    runs = [
        _run(metrics={"common.bead_done": False, "common.cost_usd": 1.5, "common.turns": 10},
             artifact_path=str(run_dir)),
        _run(rep=2, metrics={"common.bead_done": True, "common.cost_usd": 0.5, "common.turns": 6}),
        _run(fixture="f2", config="minimal", metrics={"common.bead_done": True, "common.cost_usd": 2.0, "common.turns": 4}),
        _run(config="minimal", rep=1, metrics={"common.bead_done": True, "common.cost_usd": 1.0, "common.turns": 5}),
        _run(config="minimal", status="harness_error", rep=3, error="sandbox <i>exploded</i>"),
    ]
    _write(tmp_path, runs, {"matrix": {"configs": ["baseline", "minimal"]}})
    return results


def test_html_is_parseable_and_contains_configs_fixtures_and_columns(tmp_path):
    page = html_report.render_report_html(_results(tmp_path))
    c = _parse(page)
    assert "table" in c.tags and "svg" in c.tags and "details" in c.tags
    for name in ("baseline", "minimal", "f1", "f2", "fp-baseline", "fp-minimal"):
        assert name in page
    for col in ("common.bead_done", "common.cost_usd", "common.turns"):
        assert col in page
    assert "prefers-color-scheme:dark" in page
    assert "sandbox &lt;i&gt;exploded&lt;/i&gt;" in page


def test_html_and_markdown_show_same_numbers(tmp_path):
    results = _results(tmp_path)
    md = reporting.render_report(results)
    page = html_report.render_report_html(results)
    data = reporting.build_report_data(results)
    (sd,) = data["suites"]
    for row in sd["rows"]:
        for m in sd["metrics"]:
            agg = row["cells"][m]["agg"]
            if agg and agg["kind"] == "bool":
                assert f"{agg['rate'] * 100:.1f}%" in md and f"{agg['rate'] * 100:.1f}%" in page
            elif agg and agg["mean"] is not None:
                assert reporting._num(agg["mean"]) in md and reporting._num(agg["mean"]) in page
    # headline: configurations are rows and the always-on metrics are columns
    header = next(ln for ln in md.splitlines() if ln.startswith("| Configuration") and "common.bead_done" in ln)
    assert "common.bead_done" in header and "common.cost_usd" in header and "common.turns" in header
    assert any(ln.startswith("| baseline") for ln in md.splitlines())
    minimal = next(ln for ln in md.splitlines() if ln.startswith("| minimal") and "(Δ " in ln)
    assert "(Δ " in minimal  # delta vs baseline
    wlo, whi = stats.wilson_interval(1, 2)
    assert f"[{wlo * 100:.0f}–{whi * 100:.0f}]" in md and f"[{wlo * 100:.0f}–{whi * 100:.0f}]" in page


def test_delta_tone_lower_is_better_for_cost():
    lo = {"kind": "numeric", "mean": 1.0, "n": 2}
    hi = {"kind": "numeric", "mean": 2.0, "n": 2}
    assert reporting.delta_tone(lo, hi, "common.cost_usd") == "worse"
    assert reporting.delta_tone(hi, lo, "common.turns") == "better"
    assert reporting.delta_tone(lo, hi, "common.other") == "neutral"
    assert reporting.delta_tone(None, hi, "common.cost_usd") == "neutral"


def test_trace_text_is_escaped_and_no_external_assets(tmp_path):
    page = html_report.render_report_html(_results(tmp_path))
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>alert(1)" not in page
    assert "boom &lt;b&gt;bold&lt;/b&gt;" in page
    assert not re.search(r"https?://", page)
    c = _parse(page)
    assert not any(k in ("src",) for k, _ in c.attrs)
    assert len(c.scripts) == 1  # only the inline JS


def test_failure_drilldown_collapsible_with_relative_links(tmp_path):
    results = _results(tmp_path)
    page = html_report.render_report_html(results)
    assert "<details class=\"run\"" not in page  # drill-down moved into the matrix panels
    c = _parse(page)
    base = "runs/smoke/f1/baseline/1/"
    for name in ("final.diff", "harness.log", "hidden-checks.json", "run.json"):
        assert base + name in c.hrefs
    assert base + "traces/" in c.hrefs
    assert not any(h.startswith("/") or "://" in h for h in c.hrefs)
    assert str(tmp_path) not in " ".join(c.hrefs)


def test_failure_section_survives_missing_artifacts(tmp_path):
    runs = [_run(suite="nosuch", fixture="ghost", metrics={"common.bead_done": False},
                 artifact_path=str(tmp_path / "missing"))]
    d = _write(tmp_path, runs)
    page = html_report.render_report_html(d)
    assert "ghost" in page and "no trace events available" in page
    _parse(page)


def test_compare_html_has_deltas_overlap_and_warnings():
    def agg(s, n):
        lo, hi = stats.wilson_interval(s, n)
        return {"kind": "bool", "rate": s / n, "interval": [lo, hi], "n": n, "successes": s}

    def summ(fixtures, m, fp="same", config="baseline"):
        return {"eval_id": "E-<1>", "suite": "smoke", "takt_commit": "c", "configuration": {"name": config, "fingerprint": fp},
                "fixtures": fixtures, "metrics": m}

    a = summ(["f1", "f2"], {"m": agg(0, 10), "common.cost_usd": {"kind": "numeric", "mean": 1.0, "n": 3}})
    b = summ(["f1"], {"m": agg(10, 10), "common.cost_usd": {"kind": "numeric", "mean": 2.0, "n": 3}})
    page = html_report.render_compare_html(a, b)
    _parse(page)
    assert 'class="warn"' in page and "fixture sets differ" in page and "fingerprints are identical" in page
    assert "+100.0pp" in page and "+1" in page
    assert '>no<' in page and 'class="delta worse"' in page
    assert "E-&lt;1&gt;" in page and not re.search(r"https?://", page)


def test_report_main_format_flags_and_open(tmp_path, capsys, monkeypatch):
    results = _results(tmp_path)
    opened: list[Path] = []
    monkeypatch.setattr(cli, "_open_in_browser", lambda p: opened.append(p))
    assert cli.report_main([str(results)]) == 0
    out = capsys.readouterr().out
    assert (results / "report.md").is_file() and (results / "report.html").is_file()
    assert f"wrote {results / 'report.html'}" in out and not opened

    (results / "report.md").unlink()
    (results / "report.html").unlink()
    assert cli.report_main([str(results), "--format", "html", "--open"]) == 0
    assert not (results / "report.md").exists() and (results / "report.html").is_file()
    assert opened == [results / "report.html"]

    (results / "report.html").unlink()
    assert cli.report_main([str(results), "--format", "md", "--open"]) == 0
    assert (results / "report.md").is_file() and not (results / "report.html").exists()
    assert len(opened) == 1  # nothing to open for md-only

    with pytest.raises(SystemExit):
        cli.report_main([str(results), "--format", "pdf"])


def test_open_failure_never_fails_command(tmp_path, capsys, monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("no opener")

    monkeypatch.setattr(cli.subprocess, "Popen", boom)
    results = _results(tmp_path)
    assert cli.report_main([str(results), "--open"]) == 0
    assert "could not open" in capsys.readouterr().err


def test_open_uses_platform_opener(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cli.subprocess, "Popen", lambda cmd, **k: calls.append(cmd))
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    cli._open_in_browser(tmp_path / "r.html")
    monkeypatch.setattr(cli.sys, "platform", "linux")
    cli._open_in_browser(tmp_path / "r.html")
    assert [c[0] for c in calls] == ["open", "xdg-open"]


def test_report_main_compare_html_out(tmp_path, capsys):
    s = {"eval_id": "E-1", "suite": "smoke", "takt_commit": "c", "configuration": {"name": "baseline", "fingerprint": "a"},
         "fixtures": ["f1"], "metrics": {"m": {"kind": "numeric", "mean": 1.0, "n": 2}}}
    a, b, out = tmp_path / "a.json", tmp_path / "b.json", tmp_path / "cmp.html"
    a.write_text(json.dumps(s), encoding="utf-8")
    b.write_text(json.dumps({**s, "configuration": {"name": "x", "fingerprint": "b"}}), encoding="utf-8")
    assert cli.report_main(["--compare", str(a), str(b), "--html-out", str(out)]) == 0
    assert out.is_file() and "<table" in out.read_text(encoding="utf-8")
    assert f"wrote {out}" in capsys.readouterr().out
