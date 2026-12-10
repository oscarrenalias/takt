"""takt_adapter (suppression, seeding, run loop) and execute.run_one end to end with a FakeRunner."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_takt.models import AgentRunResult
from agent_takt.runner import NO_STRUCTURED_OUTPUT_SENTINEL
from evals.harness import configs, execute, fixtures, sandbox, takt_adapter
from evals.harness.models import RunSpec
from evals.harness.takt_adapter import AdapterError, SuppressionAttributeError

REPO_ROOT = Path(__file__).resolve().parents[2]
SUITES = fixtures.SUITES_DIR
BASELINE = configs.load_configuration("baseline")


def _spec(fixture_name: str, tmp_path: Path, suite: str = "smoke", **kw) -> RunSpec:
    return RunSpec(
        eval_id="E-20260101-aaaaaa",
        suite=suite,
        fixture_path=SUITES / suite / fixture_name,
        configuration=BASELINE,
        results_dir=tmp_path / "results",
        **kw,
    )


def _build(fixture_name, tmp_path, runner, seeder, suite="smoke"):
    fixture = fixtures.load_fixture(SUITES / suite / fixture_name)
    sb = sandbox.build(_spec(fixture_name, tmp_path, suite), fixture, BASELINE, runner=runner, seeder=seeder)
    return fixture, sb


def _all_ids(sb):
    return {b.bead_id for b in sb.services[0].list_beads()}


# ---------------------------------------------------------------- suppression attributes


def test_check_suppression_attributes_accepts_real_scheduler(tmp_path, fake_seeder, scripted_runner_cls):
    _, sb = _build("smoke-defect-fix", tmp_path, scripted_runner_cls(), fake_seeder)
    try:
        takt_adapter.check_suppression_attributes(sb.services[1])
    finally:
        sandbox.destroy(sb)


def _stand_in():
    """A scheduler stand-in carrying every attribute the adapter wraps."""
    def noop(*a, **k):
        return None

    return SimpleNamespace(
        _executor=SimpleNamespace(
            _followups=SimpleNamespace(_create_followups=noop, _can_plan_corrective=lambda *a, **k: True),
            _finalizer=SimpleNamespace(_create_recovery_bead=noop),
            reevaluate_corrective_state=noop,
        )
    )


def test_suppress_followups_wraps_stand_in():
    sched = _stand_in()
    takt_adapter.suppress_followups(sched)
    assert sched._executor._followups._create_followups() == []
    assert sched._executor._finalizer._create_recovery_bead(object()) is None
    assert sched._executor._followups._can_plan_corrective(object()) is False


# Criterion 15
@pytest.mark.parametrize("path", takt_adapter.SUPPRESSED_ATTRIBUTES)
def test_missing_wrapped_attribute_error_names_the_path(path):
    sched = _stand_in()
    *parents, leaf = path.split(".")
    owner = sched
    for name in parents:
        owner = getattr(owner, name)
    delattr(owner, leaf)
    with pytest.raises(SuppressionAttributeError) as exc:
        takt_adapter.suppress_followups(sched)
    assert path in str(exc.value)
    with pytest.raises(SuppressionAttributeError, match="_executor"):
        takt_adapter.check_suppression_attributes(SimpleNamespace())


def test_missing_leaf_message_contains_full_path():
    sched = SimpleNamespace(_executor=SimpleNamespace(_followups=SimpleNamespace()))
    with pytest.raises(SuppressionAttributeError, match="_executor._followups._create_followups"):
        takt_adapter.check_suppression_attributes(sched)


def test_injection_reaches_scheduler_executor_and_planner(tmp_path, fake_seeder, scripted_runner_cls):
    runner = scripted_runner_cls()
    _, sb = _build("smoke-defect-fix", tmp_path, runner, fake_seeder)
    try:
        storage, scheduler, planner = sb.services
        assert scheduler.runner is runner
        assert scheduler._executor.runner is runner
        assert planner.runner is runner
    finally:
        sandbox.destroy(sb)


# ---------------------------------------------------------------- run loop + suppression


def _run(fixture, sb, cap=10):
    run_ids = [sb.bead_ids[b["alias"]] for b in fixture.beads]
    return takt_adapter.run_until_terminal(sb.services, run_ids, max_cycles=cap)


def test_unsuppressed_defect_bead_spawns_review_child(tmp_path, fake_seeder, scripted_runner_cls):
    """Control: without suppression the scheduler would create followups."""
    runner = scripted_runner_cls()
    fixture, sb = _build("smoke-defect-fix", tmp_path, runner, fake_seeder)
    try:
        sb.services[1].run_once(max_workers=1)
        assert any(i.endswith("-review") for i in _all_ids(sb))
    finally:
        sandbox.destroy(sb)


# Scenario: eval-harness / Only fixture beads execute / Developer bead completes without children
def test_developer_bead_completes_without_children(tmp_path, fake_seeder, scripted_runner_cls):
    runner = scripted_runner_cls()
    fixture, sb = _build("smoke-feature", tmp_path, runner, fake_seeder)
    try:
        takt_adapter.suppress_followups(sb.services[1])
        status, beads = _run(fixture, sb)
        assert status == "ok"
        ids = _all_ids(sb)
        assert ids == set(sb.bead_ids.values())
        for suffix in ("-test", "-docs", "-review", "-corrective", "-recovery"):
            assert not [i for i in ids if i.endswith(suffix)]
    finally:
        sandbox.destroy(sb)


def _failing(bead):
    return AgentRunResult(outcome="failed", summary="no json", block_reason=f"{NO_STRUCTURED_OUTPUT_SENTINEL}.")


# Scenario: eval-harness / Only fixture beads execute / Failed bead creates no corrective or recovery
def test_failed_bead_creates_no_corrective_or_recovery(tmp_path, fake_seeder, scripted_runner_cls):
    runner = scripted_runner_cls(respond=_failing)
    fixture, sb = _build("smoke-feature", tmp_path, runner, fake_seeder)
    try:
        takt_adapter.suppress_followups(sb.services[1])
        status, beads = _run(fixture, sb)
        assert status == "agent_blocked"
        assert [b.status for b in beads] == ["blocked"]
        ids = _all_ids(sb)
        assert ids == set(sb.bead_ids.values())
        assert not [i for i in ids if i.endswith(("-recovery", "-corrective"))]
        assert len(runner.started) == 1  # not retried either
    finally:
        sandbox.destroy(sb)


def test_unsuppressed_failed_bead_gets_recovery_bead(tmp_path, fake_seeder, scripted_runner_cls):
    """Control for the scenario above."""
    runner = scripted_runner_cls(respond=_failing)
    fixture, sb = _build("smoke-feature", tmp_path, runner, fake_seeder)
    try:
        sb.services[1].run_once(max_workers=1)
        assert any(i.endswith("-recovery") for i in _all_ids(sb))
    finally:
        sandbox.destroy(sb)


def test_run_until_terminal_timeout_when_cycle_cap_hit(tmp_path, fake_seeder, scripted_runner_cls):
    runner = scripted_runner_cls()
    fixture, sb = _build("smoke-feature", tmp_path, runner, fake_seeder)
    try:
        takt_adapter.suppress_followups(sb.services[1])
        status, beads = _run(fixture, sb, cap=0)
        assert status == "timeout"
        assert runner.started == []
        assert beads[0].status != "done"
    finally:
        sandbox.destroy(sb)


# ---------------------------------------------------------------- fixture bead seeding


def test_seed_done_beads_share_one_feature_tree(tmp_path, fake_seeder, scripted_runner_cls):
    fixture, sb = _build("smoke-tester", tmp_path, scripted_runner_cls(), fake_seeder)
    try:
        storage = sb.services[0]
        impl = storage.load_bead(sb.bead_ids["impl"])
        test = storage.load_bead(sb.bead_ids["test"])
        assert impl.status == "done" and test.status == "ready"
        assert impl.handoff_summary.touched_files == ["invoicekit/reminders.py"]
        assert impl.handoff_summary.completed
        assert impl.touched_files == ["invoicekit/reminders.py"]
        root = sb.root_id
        assert impl.bead_id == root
        assert impl.feature_root_id == test.feature_root_id == root
        assert test.parent_id == root and impl.parent_id is None
        assert test.dependencies == [impl.bead_id]  # translated to real IDs
        assert test.agent_type == "tester"
    finally:
        sandbox.destroy(sb)


def test_fixture_without_seed_beads_makes_run_bead_the_root(tmp_path, fake_seeder, scripted_runner_cls):
    fixture, sb = _build("smoke-defect-fix", tmp_path, scripted_runner_cls(), fake_seeder)
    try:
        bead = sb.services[0].load_bead(sb.bead_ids["fix"])
        assert bead.bead_id == bead.feature_root_id == sb.root_id
        assert bead.parent_id is None
        assert bead.bead_type == "defect" and bead.agent_type == "defect"
        assert bead.status == "ready"
    finally:
        sandbox.destroy(sb)


def test_unknown_dependency_alias_raises_adapter_error(tmp_path, fake_seeder, scripted_runner_cls):
    from evals.harness.models import Fixture

    fx = Fixture(name="f", beads=[{"alias": "a", "agent": "developer", "title": "T", "dependencies": ["ghost"]}])
    _, sb = _build("smoke-defect-fix", tmp_path, scripted_runner_cls(), fake_seeder)
    try:
        with pytest.raises(AdapterError, match="unknown dependency alias 'ghost'"):
            takt_adapter.create_fixture_beads(sb.services, fx)
    finally:
        sandbox.destroy(sb)


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


# Scenario: eval-harness / Only fixture beads execute / Seed and run beads share one feature tree
def test_seed_and_run_beads_share_tree_and_review_sees_branch_patch(tmp_path, fake_seeder, scripted_runner_cls):
    seen: dict[str, str] = {}

    def on_run(bead, workdir):
        seen["workdir"] = str(workdir)
        seen["invoices"] = (Path(workdir) / "invoicekit" / "invoices.py").read_text(encoding="utf-8")
        seen["branch"] = _git(workdir, "rev-parse", "--abbrev-ref", "HEAD").strip()
        seen["log"] = _git(workdir, "log", "--format=%s", "-3")

    runner = scripted_runner_cls(on_run=on_run)
    fixture, sb = _build("smoke-review-planted-bug", tmp_path, runner, fake_seeder)
    try:
        storage = sb.services[0]
        impl = storage.load_bead(sb.bead_ids["impl"])
        review = storage.load_bead(sb.bead_ids["review"])
        assert impl.feature_root_id == review.feature_root_id == sb.root_id
        takt_adapter.suppress_followups(sb.services[1])
        status, _ = _run(fixture, sb)
        assert status == "ok"
        assert seen["branch"] == f"feature/{sb.root_id.lower()}"
        assert "[eval] branch_patch" in seen["log"]
        original = (fixtures.TARGETS_DIR / "invoicekit" / "invoicekit" / "invoices.py").read_text(encoding="utf-8")
        assert seen["invoices"] != original  # the patch is present in the branch the review ran on
        assert Path(seen["workdir"]).parts[-2:] == ("worktrees", sb.root_id) or sb.root_id in seen["workdir"]
    finally:
        sandbox.destroy(sb)


def test_branch_patch_commit_and_final_diff(tmp_path, fake_seeder, scripted_runner_cls):
    fixture, sb = _build("smoke-review-planted-bug", tmp_path, scripted_runner_cls(), fake_seeder)
    try:
        wt = sb.root / ".takt" / "worktrees" / sb.root_id
        assert wt.is_dir()
        patch = (fixture.path / fixture.seed["branch_patch"]).read_text(encoding="utf-8")
        diff = takt_adapter.final_diff(sb.root, sb.base_sha, sb.root_id)
        assert "invoicekit/invoices.py" in diff
        added = {ln[1:] for ln in patch.splitlines() if ln.startswith("+") and not ln.startswith("+++")}
        diff_added = {ln[1:] for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")}
        assert added == diff_added
        assert _git(sb.root, "log", f"feature/{sb.root_id.lower()}", "--format=%s", "-1").startswith("[eval] branch_patch")
    finally:
        sandbox.destroy(sb)


def test_bad_branch_patch_raises_adapter_error(tmp_path, fake_seeder, scripted_runner_cls):
    fixture, sb = _build("smoke-review-planted-bug", tmp_path, scripted_runner_cls(), fake_seeder)
    try:
        bad = tmp_path / "bad.patch"
        bad.write_text("--- a/nothing.txt\n+++ b/nothing.txt\n@@ -1 +1 @@\n-x\n+y\n", encoding="utf-8")
        with pytest.raises(AdapterError, match="branch_patch failed to apply"):
            takt_adapter.apply_branch_patch(sb.services, sb.root_id, bad)
        with pytest.raises(AdapterError, match="seed.patch failed to apply"):
            takt_adapter.apply_seed_patch(sb.root, bad)
    finally:
        sandbox.destroy(sb)


# ---------------------------------------------------------------- run_one


def _capture_sandbox_paths(monkeypatch) -> list[Path]:
    paths: list[Path] = []
    real = sandbox.tempfile.mkdtemp

    def tracking(*a, **k):
        p = real(*a, **k)
        paths.append(Path(p))
        return p

    monkeypatch.setattr(sandbox.tempfile, "mkdtemp", tracking)
    return paths


def test_run_one_ok_writes_run_json_and_artifacts(tmp_path, fake_seeder, scripted_runner_cls, monkeypatch):
    paths = _capture_sandbox_paths(monkeypatch)
    result = execute.run_one(_spec("smoke-review-clean", tmp_path), runner=scripted_runner_cls(), seeder=fake_seeder)
    assert result.status == "ok", result.error
    run_dir = Path(result.artifact_path)
    assert json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["status"] == "ok"
    for name in ("final.diff", "memory-after.json", "hidden-checks.json", "harness.log"):
        assert (run_dir / name).is_file(), name
    assert list((run_dir / "beads").glob("*.json"))
    assert result.metrics["common.bead_done"] is True
    assert result.metrics["common.criteria_met"] >= 1
    assert result.metrics["review.false_alarm"] is False  # clean fixture approved
    assert result.config_fingerprint and result.takt_commit != "unknown" and result.models["developer"]
    assert not paths[0].exists()  # sandbox deleted by default


def test_run_one_keep_sandbox_keeps_it(tmp_path, fake_seeder, scripted_runner_cls, monkeypatch):
    paths = _capture_sandbox_paths(monkeypatch)
    result = execute.run_one(
        _spec("smoke-review-clean", tmp_path, keep_sandbox=True), runner=scripted_runner_cls(), seeder=fake_seeder
    )
    try:
        assert result.status == "ok"
        assert paths[0].is_dir()
    finally:
        shutil.rmtree(paths[0], ignore_errors=True)


def test_run_one_blocked_run_bead_is_agent_blocked(tmp_path, fake_seeder, scripted_runner_cls):
    def respond(bead):
        return AgentRunResult(outcome="blocked", summary="no", verdict="needs_changes",
                              block_reason="off-by-one in pagination", findings_count=1, requires_followup=True)

    result = execute.run_one(
        _spec("smoke-review-planted-bug", tmp_path),
        runner=scripted_runner_cls(respond=lambda b: respond(b) if b.agent_type == "review" else ok_result_for(b)),
        seeder=fake_seeder,
    )
    assert result.status == "agent_blocked"
    assert "off-by-one" in result.error
    assert result.metrics["review.flagged_planted"] is True


def ok_result_for(bead):
    sys.path.insert(0, str(REPO_ROOT / "tests" / "evals"))
    from conftest import ok_result  # noqa: PLC0415

    return ok_result(bead)


def _review_needs_changes(bead):
    if bead.agent_type != "review":
        return ok_result_for(bead)
    return AgentRunResult(outcome="blocked", summary="no", verdict="needs_changes",
                          block_reason="off-by-one in pagination", findings_count=1, requires_followup=True)


def test_review_needs_changes_creates_no_corrective(tmp_path, fake_seeder, scripted_runner_cls):
    runner = scripted_runner_cls(respond=_review_needs_changes)
    fixture, sb = _build("smoke-review-planted-bug", tmp_path, runner, fake_seeder)
    try:
        takt_adapter.suppress_followups(sb.services[1])
        status, beads = _run(fixture, sb)
        assert status == "agent_blocked"
        assert _all_ids(sb) == set(sb.bead_ids.values())
        assert takt_adapter.unexpected_bead_ids(sb.services, sb.bead_ids.values()) == []
        review = sb.services[0].load_bead(sb.bead_ids["review"])
        assert review.handoff_summary.verdict == "needs_changes"
    finally:
        sandbox.destroy(sb)


def test_run_one_review_needs_changes_is_not_harness_error(tmp_path, fake_seeder, scripted_runner_cls):
    result = execute.run_one(
        _spec("smoke-review-planted-bug", tmp_path),
        runner=scripted_runner_cls(respond=_review_needs_changes), seeder=fake_seeder,
    )
    assert result.status == "agent_blocked", result.error
    assert result.metrics["common.unexpected_beads"] == 0
    assert result.metrics["review.flagged_planted"] is True


def test_unexpected_bead_makes_run_harness_error(tmp_path, fake_seeder, scripted_runner_cls):
    from evals.harness.models import RunSpec as _RS  # noqa: F401

    created: list[str] = []

    def on_run(bead, workdir):
        if not created:
            root = Path(workdir).parents[2]
            from agent_takt.storage import RepositoryStorage

            extra = RepositoryStorage(root).create_bead(
                title="leak", agent_type="developer", description="x", parent_id=bead.feature_root_id)
            created.append(extra.bead_id)

    result = execute.run_one(
        _spec("smoke-review-clean", tmp_path), runner=scripted_runner_cls(on_run=on_run), seeder=fake_seeder
    )
    assert created
    assert result.status == "harness_error"
    assert result.error == f"unexpected beads created: {created[0]}"
    assert result.metrics["common.unexpected_beads"] == 1
    assert list((Path(result.artifact_path) / "beads").glob("*.json"))  # artifacts still collected


def test_discovered_issue_bead_is_not_a_harness_error(tmp_path, fake_seeder, scripted_runner_cls):
    from agent_takt.models import AgentRunResult

    def respond(bead):
        r = ok_result_for(bead)
        if bead.agent_type == "review":
            r.discovered_issues = [{"title": "Flaky helper", "description": "seen", "agent_type": "developer",
                                    "expected_files": []}]
        return r

    result = execute.run_one(
        _spec("smoke-review-clean", tmp_path), runner=scripted_runner_cls(respond=respond), seeder=fake_seeder
    )
    assert result.status == "ok", result.error
    assert result.metrics["common.discovered_issues"] == 1
    assert result.metrics["common.unexpected_beads"] == 0
    files = list((Path(result.artifact_path) / "beads" / "discovered").glob("*.json"))
    assert len(files) == 1
    assert json.loads(files[0].read_text())["title"] == "Flaky helper"


def test_run_one_low_cycle_cap_times_out(tmp_path, fake_seeder, scripted_runner_cls):
    runner = scripted_runner_cls()
    result = execute.run_one(_spec("smoke-review-planted-bug", tmp_path, cycle_cap=0), runner=runner, seeder=fake_seeder)
    assert result.status == "timeout", result.error
    assert "cycle cap" in result.error
    assert runner.started == []


def test_run_one_timeout_before_any_bead_started_without_seed_branch(tmp_path, fake_seeder, scripted_runner_cls):
    result = execute.run_one(_spec("smoke-defect-fix", tmp_path, cycle_cap=0), runner=scripted_runner_cls(), seeder=fake_seeder)
    assert result.status == "timeout", result.error


# Scenario: eval-harness / Isolated sandbox per run / Sandbox inside the repository is rejected
def test_sandbox_inside_repository_ends_in_harness_error_and_no_agent_starts(
    tmp_path, fake_seeder, scripted_runner_cls, monkeypatch
):
    repo = tmp_path / "fakerepo"
    (repo / "templates").mkdir(parents=True)
    shutil.copytree(REPO_ROOT / "templates" / "agents", repo / "templates" / "agents")
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@x", "PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    for args in (["init", "-q"], ["add", "-A"], ["-c", "commit.gpgsign=false", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=env)
    inside = repo / "tmp"
    inside.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(inside))
    runner = scripted_runner_cls()
    result = execute.run_one(_spec("smoke-defect-fix", tmp_path), runner=runner, seeder=fake_seeder, repo_root=repo)
    assert result.status == "harness_error"
    assert "IsolationError" in result.error and "under repository root" in result.error
    assert runner.started == []
    assert not list(inside.iterdir())  # the rejected sandbox was cleaned up


def test_setup_exception_is_harness_error_with_message(tmp_path, fake_seeder, scripted_runner_cls):
    class Boom(type(fake_seeder)):
        def rebuild_index(self, *a, **k):
            raise RuntimeError("index exploded")

    runner = scripted_runner_cls()
    result = execute.run_one(_spec("smoke-defect-fix", tmp_path), runner=runner, seeder=Boom())
    assert result.status == "harness_error"
    assert "index exploded" in result.error
    assert runner.started == []
    assert (Path(result.artifact_path) / "run.json").is_file()


def test_followups_false_suppresses_followup_beads_in_run(tmp_path, fake_seeder, scripted_runner_cls):
    seen: set[str] = set()

    def on_run(bead, workdir):
        seen.add(bead.bead_id)

    runner = scripted_runner_cls(on_run=on_run)
    result = execute.run_one(_spec("smoke-feature", tmp_path), runner=runner, seeder=fake_seeder)
    assert result.status == "ok", result.error
    assert len(runner.started) == 1  # no -test/-docs/-review bead was ever run
    assert len(list((Path(result.artifact_path) / "beads").glob("*.json"))) == 1


def test_memory_after_excludes_seeded_entries(tmp_path, fake_seeder, scripted_runner_cls):
    def on_run(bead, workdir):
        db = Path(workdir).parents[2] / ".takt" / "memory" / "memory.db"
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO entries VALUES ('a1','agent wrote this','global','agent','now')")
        conn.commit()
        conn.close()

    result = execute.run_one(
        _spec("mem-write-gotcha", tmp_path, suite="memory-usage"),
        runner=scripted_runner_cls(on_run=on_run), seeder=fake_seeder,
    )
    assert result.status == "ok", result.error
    after = json.loads((Path(result.artifact_path) / "memory-after.json").read_text(encoding="utf-8"))
    assert [e["text"] for e in after] == ["agent wrote this"]
    assert result.metrics["memory.writes"] == 1
    assert result.metrics["memory.write_relevant"] is False


# Scenario: eval-harness / Hidden checks / Hidden test is invisible to the agent
def test_hidden_test_is_absent_from_sandbox_while_beads_run(tmp_path, fake_seeder, scripted_runner_cls):
    leaks: list[str] = []

    def on_run(bead, workdir):
        sandbox_root = Path(workdir).parents[2]
        for base in (Path(workdir), sandbox_root):
            for p in base.rglob("test_hidden*.py"):
                leaks.append(str(p))
            for p in base.rglob("checks"):
                if ".git" not in p.parts:
                    leaks.append(str(p))

    result = execute.run_one(_spec("smoke-defect-fix", tmp_path), runner=scripted_runner_cls(on_run=on_run), seeder=fake_seeder)
    assert result.status == "ok", result.error
    assert leaks == []
    # the final-state hidden test ran and failed because the (fake) agent changed nothing
    assert result.metrics["outcome.hidden_tests_pass"] is False
    assert result.metrics["outcome.hidden_tests_failed"] > 0
    out = json.loads((Path(result.artifact_path) / "hidden-checks.json").read_text(encoding="utf-8"))
    assert out["hidden_tests"]["pass"] is False


FIXED_TAX = (fixtures.TARGETS_DIR / "invoicekit" / "invoicekit" / "tax.py").read_text(encoding="utf-8")


def test_hidden_scorer_reflects_final_worktree_state(tmp_path, fake_seeder, scripted_runner_cls):
    """The scorer evaluates whatever tree RunContext.sandbox_path points at."""
    from evals.harness.models import RunContext
    from evals.harness.scorers.outcome import hidden_tests_scorer

    fixture, sb = _build("smoke-defect-fix", tmp_path, scripted_runner_cls(), fake_seeder)
    try:
        wt = sb.root / ".takt" / "worktrees" / sb.root_id
        ctx = RunContext(fixture=fixture, configuration=BASELINE, sandbox_path=wt if wt.is_dir() else sb.root)
        seed_state = hidden_tests_scorer(ctx)
        assert seed_state["outcome.hidden_tests_pass"] is False
        assert seed_state["outcome.hidden_tests_failed"] == 4
        (sb.root / "invoicekit" / "tax.py").write_text(FIXED_TAX, encoding="utf-8")
        ctx = RunContext(fixture=fixture, configuration=BASELINE, sandbox_path=sb.root)
        fixed = hidden_tests_scorer(ctx)
        assert fixed["outcome.hidden_tests_pass"] is True
    finally:
        sandbox.destroy(sb)


def test_run_one_hidden_tests_pass_reflects_agent_fix(tmp_path, fake_seeder, scripted_runner_cls):
    runner = scripted_runner_cls(file_writes={"invoicekit/tax.py": FIXED_TAX})
    result = execute.run_one(_spec("smoke-defect-fix", tmp_path), runner=runner, seeder=fake_seeder)
    assert result.status == "ok", result.error
    assert result.metrics["outcome.hidden_tests_pass"] is True


# ---------------------------------------------------------------- entry points


def test_main_returns_2_on_bad_spec_path(tmp_path, capsys):
    assert execute.main([str(tmp_path / "missing.json")]) == 2
    assert "invalid run spec" in capsys.readouterr().err
    assert execute.main([]) == 2


def test_main_subprocess_bad_spec_exit_code(tmp_path):
    proc = subprocess.run([sys.executable, "-m", "evals.harness.execute", str(tmp_path / "nope.json")],
                          cwd=REPO_ROOT, capture_output=True, text=True)
    assert proc.returncode == 2


def test_spawn_uses_repo_root_as_cwd(tmp_path, monkeypatch):
    captured = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"], captured["kwargs"] = cmd, kwargs
        return object()

    monkeypatch.setattr(execute.subprocess, "Popen", fake_popen)
    execute.spawn(tmp_path / "spec.json", REPO_ROOT, {"A": "1"})
    assert captured["kwargs"]["cwd"] == str(REPO_ROOT)
    assert captured["kwargs"]["env"] == {"A": "1"}
    assert captured["cmd"][:3] == [sys.executable, "-m", "evals.harness.execute"]


def test_run_dir_layout(tmp_path):
    spec = _spec("smoke-defect-fix", tmp_path, rep=2)
    assert execute.run_dir_for(spec) == tmp_path / "results" / "runs" / "smoke" / "smoke-defect-fix" / "baseline" / "2"


def _tree_snapshot(root: Path) -> dict[str, tuple[int, int]]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def test_run_leaves_repo_takt_state_and_source_untouched(tmp_path, fake_seeder, scripted_runner_cls):
    def porcelain() -> str:
        return subprocess.run(["git", "status", "--porcelain", "--", "src", "templates"], cwd=REPO_ROOT,
                              capture_output=True, text=True, check=True).stdout

    watched = [REPO_ROOT / ".takt" / "memory", REPO_ROOT / ".takt" / "logs"]
    before = [_tree_snapshot(p) for p in watched]
    src_before = porcelain()
    result = execute.run_one(_spec("smoke-review-clean", tmp_path), runner=scripted_runner_cls(), seeder=fake_seeder)
    assert result.status == "ok", result.error
    assert [_tree_snapshot(p) for p in watched] == before
    assert porcelain() == src_before
