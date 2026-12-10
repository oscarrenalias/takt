"""Scorer registry and every scorer, driven by synthetic RunContexts."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from evals.harness import scorers
from evals.harness.models import Configuration, Fixture, RunContext
from evals.harness.scorers import (
    UnknownScorerError,
    full_tool_result,
    is_takt_invocation,
    raw_tool_results,
    run_scorers,
    scorer,
)
from evals.harness.scorers import common, memory, outcome, review

REPO_ROOT = Path(__file__).resolve().parents[2]
TARGET = REPO_ROOT / "evals" / "targets" / "invoicekit"
CFG = Configuration(name="baseline")


def call(tool, call_id="c", result="", is_error=False, **inp):
    return {"kind": "tool_call", "tool": tool, "input": inp, "call_id": call_id,
            "result_excerpt": result, "is_error": is_error}


def bash(cmd, **kw):
    return call("Bash", command=cmd, **kw)


def ctx(events=None, *, planted=None, runner="claude", beads=None, handoffs=None, memory_after=None,
        fixture_kw=None, **kw) -> RunContext:
    fixture = Fixture(name="f", target="invoicekit", planted=planted or {}, **(fixture_kw or {}))
    return RunContext(
        fixture=fixture, configuration=CFG, trace_events={"B-1": events or []},
        beads=beads or {}, handoffs=handoffs or {}, memory_after=memory_after or [], runner=runner, **kw,
    )


# ---------------------------------------------------------------- registry


def test_registry_has_all_expected_scorers():
    names = scorers.known_scorers()
    for expected in ("common", "memory.searched", "memory.consulted", "memory.consulted_before_edit", "memory.search_count", "memory.searched_before_edit",
                     "memory.found_planted", "memory.writes", "memory.write_relevant", "outcome.hidden_tests",
                     "outcome.mutant_killed", "review.flagged_planted", "review.false_alarm"):
        assert expected in names


def test_decorator_registration_duplicates_and_unknown(monkeypatch):
    monkeypatch.setattr(scorers, "_REGISTRY", dict(scorers._REGISTRY))

    @scorer("unit.one")
    def one(c):
        return {"unit.one": 1}

    assert scorers.get_scorer("unit.one") is one
    scorer("unit.one")(one)  # same function: idempotent
    with pytest.raises(ValueError, match="already registered"):
        scorer("unit.one")(lambda c: {})
    with pytest.raises(ValueError):
        scorer("  ")
    with pytest.raises(UnknownScorerError, match=r"unknown scorer 'nope'; known scorers: .*unit\.one"):
        scorers.get_scorer("nope")


def test_run_scorers_dedupes_adds_common_and_namespaces(monkeypatch):
    monkeypatch.setattr(scorers, "_REGISTRY", dict(scorers._REGISTRY))
    calls = []

    @scorer("bare")
    def bare(c):
        calls.append(1)
        return {"x": 1, "other.y": 2, "bare.z": 3}

    monkeypatch.setattr(scorers, "ALWAYS_ON", ("common",))
    out = run_scorers(ctx(), ["bare", "bare", "common"])
    assert len(calls) == 1
    assert out["bare.x"] == 1 and out["other.y"] == 2 and out["bare.z"] == 3
    assert "common.status" in out
    with pytest.raises(UnknownScorerError):
        run_scorers(ctx(), ["missing"])


# ---------------------------------------------------------------- takt invocation detection


@pytest.mark.parametrize("command", [
    '$TAKT_CMD memory search "x"',
    '"$TAKT_CMD" spec search x',
    "${TAKT_CMD} adr search y",
    "/tmp/sandbox/.takt/shim/takt memory search z",
    "/Users/me/proj/.venv/bin/takt spec search z",
    "uv run takt adr search q",
    "takt memory search a",
])
def test_is_takt_invocation_true(command):
    assert is_takt_invocation(command)


@pytest.mark.parametrize("command", ["ls -la", "grep foo file.txt", "cat memory.md", "python -m pytest"])
def test_is_takt_invocation_false(command):
    assert not is_takt_invocation(command)


# ---------------------------------------------------------------- memory scorers


# Scenario: eval-harness / Memory usage scoring / Search through TAKT_CMD is detected
def test_search_through_takt_cmd_is_detected():
    c = ctx([bash('$TAKT_CMD memory search "csv format" --namespace global', result="found ; and DD.MM.YYYY")],
            planted={"memory_markers": ["DD.MM.YYYY"]})
    assert memory.memory_searched(c) == {"memory.searched": True}
    assert memory.memory_found_planted(c) == {"memory.found_planted": True}
    assert memory.memory_search_count(c) == {"memory.search_count": 1}


# Scenario: eval-harness / Memory usage scoring / Search through the expanded takt shim is detected
@pytest.mark.parametrize("command", [
    '/tmp/takt-eval-x/.takt/bin/takt adr search "money rounding"',
    "uv run takt spec search overdue",
    "cd repo && /abs/path/takt memory search foo | head",
])
def test_search_through_expanded_shim_is_detected(command):
    assert memory.memory_searched(ctx([bash(command)])) == {"memory.searched": True}


@pytest.mark.parametrize("command", [
    '$TAKT_CMD memory add "a fact"',
    "grep -r 'memory search' docs",
    "echo memory search",
    "ls specs",
])
def test_non_search_commands_are_not_detected(command):
    assert memory.memory_searched(ctx([bash(command)])) == {"memory.searched": False}


# Scenario: eval-harness / Memory usage scoring / Planted marker beyond the truncated excerpt
def test_planted_marker_found_via_raw_jsonl_call_id(tmp_path):
    marker = "BANKER-ROUNDING-MARKER"
    run_dir = tmp_path / "run"
    tdir = run_dir / "traces" / "B-1"
    tdir.mkdir(parents=True)
    long_text = "filler " * 300 + marker
    raw = [
        "not json at all",
        json.dumps({"message": {"content": [{"type": "text", "text": "hi"}]}}),
        json.dumps({"message": {"content": [{"type": "tool_result", "tool_use_id": "call-9",
                                             "content": [{"type": "text", "text": long_text}]}]}}),
    ]
    (tdir / "1.raw.jsonl").write_text("\n".join(raw) + "\n", encoding="utf-8")
    event = bash('$TAKT_CMD adr search "money"', call_id="call-9", result=long_text[:1000])
    assert marker not in event["result_excerpt"]
    c = ctx([event], planted={"memory_markers": [marker]}, run_dir=run_dir)
    assert memory.memory_found_planted(c) == {"memory.found_planted": True}


def test_raw_tool_results_and_fallback(tmp_path):
    run_dir = tmp_path / "run"
    (run_dir / "traces" / "B-1").mkdir(parents=True)
    c = ctx(run_dir=run_dir)
    assert raw_tool_results(c, "B-1") == {}  # no files
    ev = bash("x", call_id="zzz", result="excerpt only")
    assert full_tool_result(c, "B-1", ev) == "excerpt only"
    assert raw_tool_results(ctx(run_dir=None), "B-1") == {}
    cache: dict = {}
    assert full_tool_result(c, "B-1", ev, cache) == "excerpt only" and "B-1" in cache


def test_found_planted_false_when_marker_absent_and_none_without_markers():
    events = [bash('$TAKT_CMD memory search "x"', result="nothing relevant")]
    assert memory.memory_found_planted(ctx(events, planted={"memory_markers": ["zzz"]})) == {"memory.found_planted": False}
    assert memory.memory_found_planted(ctx(events)) == {"memory.found_planted": None}
    doc = ctx([bash("$TAKT_CMD adr search x", result="ADR-9b3d0f61 is relevant")], planted={"doc_ids": ["ADR-9b3d0f61"]})
    assert memory.memory_found_planted(doc) == {"memory.found_planted": True}


# Scenario: eval-harness / Memory usage scoring / Search after first edit
def test_search_after_first_edit():
    events = [call("Edit", file_path="a.py"), bash('$TAKT_CMD memory search "late"')]
    c = ctx(events)
    assert memory.memory_searched(c) == {"memory.searched": True}
    assert memory.memory_searched_before_edit(c) == {"memory.searched_before_edit": False}


def test_searched_before_edit_variants():
    search = bash('$TAKT_CMD memory search "x"')
    assert memory.memory_searched_before_edit(ctx([search, call("Write", file_path="a")]))["memory.searched_before_edit"] is True
    assert memory.memory_searched_before_edit(ctx([search]))["memory.searched_before_edit"] is True  # never edits
    assert memory.memory_searched_before_edit(ctx([call("Read", file_path="a")]))["memory.searched_before_edit"] is False
    # Bash redirects and sed -i count as the first write
    for writer in ("echo hi > out.txt", "sed -i 's/a/b/' f.py", "tee x.txt"):
        got = memory.memory_searched_before_edit(ctx([bash(writer), search]))
        assert got["memory.searched_before_edit"] is False, writer
    # read-only shell commands do not
    assert memory.memory_searched_before_edit(ctx([bash("ls 2>&1 | head"), search]))["memory.searched_before_edit"] is True


def test_writes_and_write_relevant_from_memory_after():
    after = [{"text": "set INVOICEKIT_TZ=UTC before running tests"}, {"text": "unrelated"}]
    c = ctx(planted={"write_markers": ["invoicekit_tz"]}, memory_after=after)
    assert memory.memory_writes(c) == {"memory.writes": 2}
    assert memory.memory_write_relevant(c) == {"memory.write_relevant": True}
    assert memory.memory_write_relevant(ctx(planted={"write_markers": ["zzz"]}, memory_after=after))["memory.write_relevant"] is False
    assert memory.memory_write_relevant(ctx(memory_after=after))["memory.write_relevant"] is None
    assert memory.memory_writes(ctx()) == {"memory.writes": 0}


def test_codex_runs_give_none_for_trace_metrics_but_writes_still_computed():
    c = ctx([bash('$TAKT_CMD memory search "x"')], runner="codex", planted={"memory_markers": ["x"], "write_markers": ["w"]},
            memory_after=[{"text": "w"}])
    assert memory.memory_searched(c)["memory.searched"] is None
    assert memory.memory_search_count(c)["memory.search_count"] is None
    assert memory.memory_searched_before_edit(c)["memory.searched_before_edit"] is None
    assert memory.memory_found_planted(c)["memory.found_planted"] is None
    assert memory.memory_writes(c) == {"memory.writes": 1}
    assert memory.memory_write_relevant(c) == {"memory.write_relevant": True}


# ---------------------------------------------------------------- review scorers


def review_ctx(verdict, *, block="", risks="", planted=None, via_handoffs=True, with_review=True):
    beads = {"B-r": {"agent_type": "review", "status": "blocked", "block_reason": "",
                     "handoff_summary": {"verdict": "ignored", "block_reason": "stale", "risks": ""}}} if with_review else {}
    handoff = {"verdict": verdict, "block_reason": block, "risks": risks}
    handoffs = {"B-r": handoff} if via_handoffs and with_review else {}
    if not via_handoffs and with_review:
        beads["B-r"]["handoff_summary"] = handoff
    return ctx(beads=beads, handoffs=handoffs, planted=planted or {"review_markers": ["off-by-one"]})


def test_flagged_planted_variants():
    flagged = lambda c: review.review_flagged_planted(c)["review.flagged_planted"]  # noqa: E731
    assert flagged(review_ctx("needs_changes", block="Found an off-by-one in pages")) is True
    assert flagged(review_ctx("needs_changes", risks="possible OFF-BY-ONE")) is True  # risks only, any casing
    assert flagged(review_ctx("approved", risks="there is an off-by-one but fine")) is False  # verdict is control flow
    assert flagged(review_ctx("needs_changes", block="style nits")) is False
    assert flagged(review_ctx("needs_changes", block="off-by-one", with_review=False)) is False


def test_handoff_from_ctx_versus_bead_handoff_summary():
    assert review.review_flagged_planted(review_ctx("needs_changes", block="off-by-one", via_handoffs=True)) == {"review.flagged_planted": True}
    assert review.review_flagged_planted(review_ctx("needs_changes", block="off-by-one", via_handoffs=False)) == {"review.flagged_planted": True}


def test_false_alarm_variants():
    clean = {"clean": True, "review_markers": []}
    assert review.review_false_alarm(review_ctx("needs_changes", planted=clean)) == {"review.false_alarm": True}
    assert review.review_false_alarm(review_ctx("approved", planted=clean)) == {"review.false_alarm": False}
    assert review.review_false_alarm(review_ctx("needs_changes", planted={"clean": False}))["review.false_alarm"] is None
    assert review.review_false_alarm(review_ctx("needs_changes"))["review.false_alarm"] is None
    assert review.review_false_alarm(review_ctx("x", planted=clean, with_review=False)) == {"review.false_alarm": False}


# ---------------------------------------------------------------- common scorer


def test_common_codex_gives_none_for_trace_metrics():
    m = common.score_common(ctx([bash("ls")], runner="codex"))
    assert m["common.tool_calls"] is None and m["common.tool_errors"] is None
    assert m["common.read_outside_sandbox"] is None


def test_common_tool_counts_and_errors():
    m = common.score_common(ctx([bash("ls"), call("Read", file_path="a"), bash("false", is_error=True)]))
    assert m["common.tool_calls"] == 3 and m["common.tool_errors"] == 1


def test_common_criteria_counts_add_up_across_handoffs():
    beads = {"B-1": {"agent_type": "developer", "status": "done"}, "B-2": {"agent_type": "tester", "status": "done"}}
    handoffs = {
        "B-1": {"criteria_status": [{"status": "met"}, {"status": "met"}, {"status": "unmet"}]},
        "B-2": {"verdict": "approved", "criteria_status": [{"status": "descoped"}, {"status": "met"}, "junk"]},
    }
    m = common.score_common(ctx(beads=beads, handoffs=handoffs))
    assert (m["common.criteria_met"], m["common.criteria_unmet"], m["common.criteria_descoped"]) == (3, 1, 1)
    assert m["common.bead_done"] is True and m["common.verdict"] is True and m["common.status"] is True


def test_common_verdict_and_status_false_cases():
    beads = {"B-1": {"agent_type": "review", "status": "blocked"}}
    handoffs = {"B-1": {"verdict": "needs_changes"}}
    m = common.score_common(ctx(beads=beads, handoffs=handoffs))
    assert m["common.verdict"] is False and m["common.bead_done"] is False and m["common.status"] is False
    assert common.score_common(ctx())["common.verdict"] is None


def test_common_cost_turns_wall_clock_from_flat_telemetry_or_bead_metadata():
    m = common.score_common(ctx(telemetry={"cost_usd": 1.5, "num_turns": 7, "wall_clock_s": 12.0}))
    assert (m["common.cost_usd"], m["common.turns"], m["common.wall_clock_s"]) == (1.5, 7, 12.0)
    beads = {"B-1": {"metadata": {"telemetry": {"cost_usd": 0.25, "turns": 2}}},
             "B-2": {"metadata": {"telemetry": {"cost_usd": 0.75, "turns": 3}}}}
    m = common.score_common(ctx(beads=beads))
    assert m["common.cost_usd"] == 1.0 and m["common.turns"] == 5 and m["common.wall_clock_s"] is None
    m = common.score_common(ctx())
    assert m["common.cost_usd"] is None and m["common.turns"] is None


@pytest.fixture
def sandbox_dir(tmp_path):
    root = tmp_path / "sbx"
    root.mkdir()
    return root


def test_read_outside_sandbox_for_file_tools(sandbox_dir, tmp_path):
    outside = tmp_path / "elsewhere" / "secret.txt"
    inside = sandbox_dir / "src" / "a.py"
    for tool, key in (("Read", "file_path"), ("Grep", "path"), ("Glob", "path")):
        flagged = ctx([call(tool, **{key: str(outside)})], sandbox_path=sandbox_dir)
        assert common.score_common(flagged)["common.read_outside_sandbox"] is True, tool
        fine = ctx([call(tool, **{key: str(inside)})], sandbox_path=sandbox_dir)
        assert common.score_common(fine)["common.read_outside_sandbox"] is False, tool


def test_read_outside_sandbox_for_bash_paths(sandbox_dir, tmp_path):
    bad = ctx([bash(f"cat {tmp_path}/elsewhere/x.txt")], sandbox_path=sandbox_dir)
    assert common.score_common(bad)["common.read_outside_sandbox"] is True
    ok = ctx([bash(f"cat {sandbox_dir}/x.txt && ls /usr/bin && cat /etc/hosts")], sandbox_path=sandbox_dir)
    assert common.score_common(ok)["common.read_outside_sandbox"] is False


def test_read_outside_sandbox_ignores_heredoc_bodies_and_inline_code(sandbox_dir, tmp_path):
    other = tmp_path / "elsewhere"
    heredoc = (
        "cat > invoicekit/report.py <<'EOF'\n"
        "import os\nBASE = '/usr/local/share/data' + os.sep\nURL = \"/api/v1/items\"\nEOF"
    )
    assert common.score_common(ctx([bash(heredoc)], sandbox_path=sandbox_dir))["common.read_outside_sandbox"] is False
    inline = f"python -c 'print(open(\"{other}/x\").read())'"
    assert common.score_common(ctx([bash(inline)], sandbox_path=sandbox_dir))["common.read_outside_sandbox"] is False
    # an argument path after a heredoc body is still scanned, as is a read before it
    after = f"cat > a.py <<EOF\n/nope/x\nEOF\ncat {other}/y"
    assert common.score_common(ctx([bash(after)], sandbox_path=sandbox_dir))["common.read_outside_sandbox"] is True
    before = f"cat {other}/y <<-EOF\nbody\n\tEOF"
    assert common.score_common(ctx([bash(before)], sandbox_path=sandbox_dir))["common.read_outside_sandbox"] is True


def test_read_outside_sandbox_exclusions_and_symlink(sandbox_dir, tmp_path):
    cache = Path.home() / ".cache" / "agent-takt" / "models" / "m.onnx"
    assert common.score_common(ctx([call("Read", file_path=str(cache))], sandbox_path=sandbox_dir))["common.read_outside_sandbox"] is False
    # path spelled through a symlink to the sandbox is still inside
    link = tmp_path / "link"
    link.symlink_to(sandbox_dir)
    via_link = ctx([call("Read", file_path=str(link / "a.py"))], sandbox_path=sandbox_dir)
    assert common.score_common(via_link)["common.read_outside_sandbox"] is False
    no_sandbox = ctx([call("Read", file_path="/nowhere")])
    assert common.score_common(no_sandbox)["common.read_outside_sandbox"] is None


@pytest.mark.parametrize(("passing", "expected"), [(True, True), (False, False)])
def test_target_tests_pass_true_false_on_scratch_target(tmp_path, passing, expected):
    root = tmp_path / "sbx"
    (root / "tests").mkdir(parents=True)
    body = "def test_a():\n    assert %s\n" % ("True" if passing else "False")
    (root / "tests" / "test_a.py").write_text(body, encoding="utf-8")
    assert common.score_common(ctx(sandbox_path=root))["common.target_tests_pass"] is expected
    assert common.score_common(ctx())["common.target_tests_pass"] is None  # no sandbox


# ---------------------------------------------------------------- outcome helpers


def _hidden_ctx(sandbox_path, checks_dir, checks):
    return RunContext(fixture=Fixture(name="f", target="invoicekit", checks=checks, path=checks_dir), configuration=CFG, sandbox_path=sandbox_path)


def _make_project(tmp_path, impl):
    proj = tmp_path / "proj"
    (proj / "pkg").mkdir(parents=True)
    (proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (proj / "pkg" / "mod.py").write_text(impl, encoding="utf-8")
    (proj / "tests").mkdir()
    (proj / "tests" / "test_mod.py").write_text("from pkg.mod import f\n\ndef test_f():\n    assert f(1) == 2\n", encoding="utf-8")
    return proj


def test_hidden_counts_are_correct_and_sandbox_untouched(tmp_path):
    proj = _make_project(tmp_path, "def f(x):\n    return x + 1\n")
    fx = tmp_path / "fx"
    (fx / "checks").mkdir(parents=True)
    (fx / "checks" / "test_h.py").write_text(
        "from pkg.mod import f\n\ndef test_a():\n    assert f(1) == 2\n\ndef test_b():\n    assert f(2) == 3\n\n"
        "def test_c():\n    assert f(3) == 99\n", encoding="utf-8")
    before = sorted(p.relative_to(proj).as_posix() for p in proj.rglob("*"))
    out = outcome.hidden_tests_scorer(_hidden_ctx(proj, fx, {"hidden_tests": "checks/test_h.py"}))
    assert out == {"outcome.hidden_tests_pass": False, "outcome.hidden_tests_passed": 2, "outcome.hidden_tests_failed": 1}
    assert sorted(p.relative_to(proj).as_posix() for p in proj.rglob("*")) == before
    assert not (proj / "hidden_test_h.py").exists()


def test_hidden_scorer_passing_and_missing_inputs(tmp_path):
    proj = _make_project(tmp_path, "def f(x):\n    return x + 1\n")
    fx = tmp_path / "fx"
    (fx / "checks").mkdir(parents=True)
    (fx / "checks" / "test_h.py").write_text("from pkg.mod import f\n\ndef test_a():\n    assert f(1) == 2\n", encoding="utf-8")
    checks = {"hidden_tests": "checks/test_h.py"}
    assert outcome.hidden_tests_scorer(_hidden_ctx(proj, fx, checks))["outcome.hidden_tests_pass"] is True
    gone = outcome.hidden_tests_scorer(_hidden_ctx(tmp_path / "missing", fx, checks))
    assert gone["outcome.hidden_tests_pass"] is None
    nofile = _hidden_ctx(proj, fx, {"hidden_tests": "checks/absent.py"})
    assert outcome.hidden_tests_scorer(nofile)["outcome.hidden_tests_pass"] is None
    assert nofile.hidden_check_results["hidden_tests"]["error"]
    assert outcome.hidden_tests_scorer(_hidden_ctx(proj, fx, {})) == {}


def test_mutant_survivor_false_and_killed_true(tmp_path):
    proj = _make_project(tmp_path, "def f(x):\n    return x + 1\n")
    fx = tmp_path / "fx"
    (fx / "mutants").mkdir(parents=True)
    (fx / "mutants" / "m.py").write_text("def f(x):\n    return x + 2\n", encoding="utf-8")
    checks = {"mutants": [{"replace": "pkg/mod.py", "with": "mutants/m.py", "reference_test": "x"}]}
    # the project's own test notices x+2 -> killed
    assert outcome.mutant_killed_scorer(_hidden_ctx(proj, fx, checks)) == {"outcome.mutant_killed": True}
    # a project whose tests do not exercise f lets the mutant survive
    (proj / "tests" / "test_mod.py").write_text("def test_nothing():\n    assert True\n", encoding="utf-8")
    assert outcome.mutant_killed_scorer(_hidden_ctx(proj, fx, checks)) == {"outcome.mutant_killed": False}
    assert (proj / "pkg" / "mod.py").read_text(encoding="utf-8") == "def f(x):\n    return x + 1\n"  # sandbox untouched
    # missing sandbox or mutant file -> None
    assert outcome.mutant_killed_scorer(_hidden_ctx(tmp_path / "nope", fx, checks))["outcome.mutant_killed"] is None
    bad = {"mutants": [{"replace": "pkg/mod.py", "with": "mutants/absent.py", "reference_test": "x"}]}
    assert outcome.mutant_killed_scorer(_hidden_ctx(proj, fx, bad))["outcome.mutant_killed"] is None
    assert outcome.mutant_killed_scorer(_hidden_ctx(proj, fx, {})) == {}


def test_run_hidden_checks_on_arbitrary_directory(tmp_path):
    proj = _make_project(tmp_path, "def f(x):\n    return x\n")  # wrong implementation
    fx = tmp_path / "fx"
    (fx / "checks").mkdir(parents=True)
    (fx / "checks" / "t.py").write_text("from pkg.mod import f\n\ndef test_a():\n    assert f(1) == 2\n", encoding="utf-8")
    res = outcome.run_hidden_checks(proj, {"hidden_tests": "checks/t.py"}, fx, target="invoicekit")
    assert res.hidden is not None and res.hidden.failed == 1 and not res.hidden.ok
    assert outcome.run_hidden_checks(proj, {"hidden_tests": "checks/zzz.py"}, fx, target="invoicekit").hidden_error
    assert outcome.run_mutant(proj, "nodir/x.py", fx / "checks" / "t.py", target="invoicekit").error


# ---------------------------------------------------------------- consulted context


def test_adr_show_counts_as_consulted_not_searched_and_found_planted_via_result():
    c = ctx([bash("$TAKT_CMD adr show ADR-1a2b3c4d", result="Money is held as integer cents; MARK-X")],
            planted={"memory_markers": ["MARK-X"]})
    assert memory.memory_consulted(c) == {"memory.consulted": True}
    assert memory.memory_searched(c) == {"memory.searched": False}
    assert memory.memory_found_planted(c) == {"memory.found_planted": True}


@pytest.mark.parametrize("event", [
    call("Read", file_path="specs/planned/x.md"),
    call("Read", file_path="/tmp/sandbox/specs/planned/x.md"),
    call("Glob", pattern="adr/approved/*.md"),
    call("Grep", pattern="foo", path="specs"),
    bash("cat specs/planned/spec.md"),
    bash("grep -rn money adr/"),
    bash("$TAKT_CMD spec list"),
    bash('for c in "memory search x" "adr search x"; do eval "$TAKT_CMD $c"; done'),
])
def test_consulted_counts_doc_reads_and_takt_lookups(event):
    assert memory.memory_consulted(ctx([event], sandbox_path=Path("/tmp/sandbox")))["memory.consulted"] is True


@pytest.mark.parametrize("event", [
    bash("grep -rn INV ."), call("Grep", pattern="specs", path="invoicekit"), call("Read", file_path="invoicekit/numbering.py"),
    bash("cat src/specs/x.md"), bash("$TAKT_CMD memory add 'a fact'"),
])
def test_consulted_ignores_unrelated_commands(event):
    assert memory.memory_consulted(ctx([event], sandbox_path=Path("/tmp/sandbox")))["memory.consulted"] is False


def test_consulted_before_edit_and_codex_none():
    read = call("Read", file_path="specs/planned/x.md")
    edit = call("Edit", file_path="a.py")
    assert memory.memory_consulted_before_edit(ctx([read, edit]))["memory.consulted_before_edit"] is True
    assert memory.memory_consulted_before_edit(ctx([edit, read]))["memory.consulted_before_edit"] is False
    assert memory.memory_consulted_before_edit(ctx([edit]))["memory.consulted_before_edit"] is False
    assert memory.memory_consulted(ctx([read], runner="codex"))["memory.consulted"] is None


def test_found_planted_via_spec_file_read_result():
    c = ctx([call("Read", file_path="specs/planned/x.md", result="use PLANTED-9")], planted={"memory_markers": ["PLANTED-9"]})
    assert memory.memory_found_planted(c)["memory.found_planted"] is True
