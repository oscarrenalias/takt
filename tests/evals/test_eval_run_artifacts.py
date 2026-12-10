"""Eval run artifacts: clean diffs, prompt from telemetry, wall clock, target descriptor."""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import yaml

from agent_takt.config import load_config
from agent_takt.models import Bead
from agent_takt.prompts import build_worker_prompt
from evals.harness import configs, fixtures, sandbox
from evals.harness.execute import capture_prompts, clean_diff
from evals.harness.models import Configuration, Fixture, RunContext, RunSpec
from evals.harness.scorers import common

TARGET = fixtures.TARGETS_DIR / "invoicekit"
LOG = logging.getLogger("test")


def test_invoicekit_gitignore_present(tmp_path):
    # Seed/branch patch application is covered by test_eval_fixtures.test_patches_apply_cleanly.
    assert {"__pycache__/", "*.pyc", ".pytest_cache/"} <= set((TARGET / ".gitignore").read_text().split())


def test_clean_diff_drops_pyc_and_summarises_binaries():
    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"
        "diff --git a/pkg/__pycache__/m.cpython-312.pyc b/pkg/__pycache__/m.cpython-312.pyc\n"
        "new file mode 100644\nBinary files /dev/null and b/pkg/__pycache__/m.cpython-312.pyc differ\n"
        "diff --git a/x.pyc b/x.pyc\nnew file mode 100644\nGIT binary patch\nliteral 3\n\n"
        "diff --git a/img.png b/img.png\nnew file mode 100644\nBinary files /dev/null and b/img.png differ\n"
        "diff --git a/b.png b/b.png\nnew file mode 100644\nBinary files /dev/null and b/b.png differ\n"
    )
    out = clean_diff(diff, ["__pycache__", "*.pyc"])
    assert "pyc" not in out and "__pycache__" not in out
    assert "diff --git a/a.py" in out
    assert "diff --git a/img.png" not in out
    assert out.endswith("Binary files changed: img.png, b.png\n")
    assert clean_diff("") == ""


def test_prompt_capture_prefers_telemetry_with_transcript_fallback(tmp_path):
    sb = tmp_path / "sb"
    run_dir = tmp_path / "run"
    tel = sb / ".takt" / "telemetry" / "B-1"
    tel.mkdir(parents=True)
    (tel / "1.json").write_text(json.dumps({"prompt_text": "FROM TELEMETRY"}))
    for bead in ("B-1", "B-2"):
        tr = sb / ".takt" / "traces" / bead
        tr.mkdir(parents=True)
        (tr / "1.raw.jsonl").write_text(
            json.dumps({"type": "user", "message": {"role": "user", "content": "FROM TRANSCRIPT"}}) + "\n"
        )
    agent_dir = sb / ".takt" / "agent-runs" / "B-1"
    agent_dir.mkdir(parents=True)
    (agent_dir / "CLAUDE.md").write_text("steer")
    written = capture_prompts(sb, ["B-1", "B-2"], run_dir, LOG)
    assert (run_dir / "prompts" / "B-1.prompt.txt").read_text() == "FROM TELEMETRY"
    assert (run_dir / "prompts" / "B-2.prompt.txt").read_text() == "FROM TRANSCRIPT"
    assert "B-1.CLAUDE.md" in written


def _ctx(**kw) -> RunContext:
    return RunContext(
        fixture=Fixture(name="f"), configuration=Configuration(name="c"), trace_events={}, runner="claude", **kw
    )


def test_wall_clock_from_telemetry_duration_then_bead_metrics():
    arts = {"B-1": [{"metrics": {"duration_seconds": 10.0}}, {"duration_ms": 2500}], "B-2": [{"metrics": {"duration_ms": 500}}]}
    m = common.score_common(_ctx(telemetry={"status": "ok", "artifacts": arts}))
    assert m["common.wall_clock_s"] == 13.0

    bead = Bead(bead_id="B-1", title="t", agent_type="developer", description="d").to_dict()
    bead["execution_history"] = [
        {"timestamp": "2026-01-01T00:00:00+00:00", "event": "started", "agent_type": "developer", "summary": "", "details": {}},
        {"timestamp": "2026-01-01T00:01:30+00:00", "event": "completed", "agent_type": "developer", "summary": "", "details": {}},
    ]
    m = common.score_common(_ctx(beads={"B-1": bead}, telemetry={"status": "ok", "artifacts": {}}))
    assert m["common.wall_clock_s"] == 90.0
    assert common.score_common(_ctx())["common.wall_clock_s"] is None


def test_target_descriptor_drives_config_and_fingerprint(tmp_path):
    desc = configs.load_target_descriptor("invoicekit")
    assert desc == {
        "language": "Python",
        "test_command": "python -m pytest -q",
        "build_check_command": "python -m py_compile <changed files>",
    }
    cfg = sandbox.generate_config(Configuration(name="x"), tmp_path, target="invoicekit")["common"]
    assert (cfg["language"], cfg["test_command"], cfg["build_check_command"]) == (
        "Python", "python -m pytest -q", "python -m py_compile <changed files>",
    )
    plain = sandbox.generate_config(Configuration(name="x"), tmp_path)["common"]
    assert "language" not in plain
    c = Configuration(name="x")
    assert configs.fingerprint(c, target="invoicekit") != configs.fingerprint(c)


def test_sandbox_developer_prompt_has_no_unsubstituted_placeholders(tmp_path, fake_seeder):
    fixture = fixtures.load_fixture(fixtures.SUITES_DIR / "smoke" / "smoke-defect-fix")
    cfg = configs.load_configuration("baseline")
    spec = RunSpec(eval_id="E-20260101-bbbbbb", suite="smoke", fixture_path=fixture.path,
                   configuration=cfg, results_dir=tmp_path / "results")
    sb = sandbox.build(spec, fixture, cfg, seeder=fake_seeder)
    try:
        written = yaml.safe_load((sb.root / ".takt" / "config.yaml").read_text())["common"]
        assert written["language"] == "Python"
        common_cfg = load_config(sb.root).common
        bead = Bead(bead_id="B-x", title="t", agent_type="developer", description="d")
        prompt = build_worker_prompt(bead, [], sb.root, common_config=common_cfg,
                                     templates_dir=str(sb.templates_dir))
        assert "{{" not in prompt
    finally:
        sandbox.destroy(sb)
