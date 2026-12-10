"""Sandbox isolation, env scrubbing, config generation and sandbox construction."""

from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path

import pytest
import yaml

from agent_takt.config import load_config
from evals.harness import configs, fixtures, sandbox
from evals.harness.models import Configuration, RunSpec
from evals.harness.sandbox import IsolationError, Sandbox

REPO_ROOT = Path(__file__).resolve().parents[2]
SUITES = fixtures.SUITES_DIR


def _spec(fixture_dir: Path, tmp_path: Path, cfg: Configuration | None = None) -> RunSpec:
    return RunSpec(
        eval_id="E-20260101-aaaaaa",
        suite=fixture_dir.parent.name,
        fixture_path=fixture_dir,
        configuration=cfg or configs.load_configuration("baseline"),
        results_dir=tmp_path / "results",
    )


# ---------------------------------------------------------------- env scrubbing


@pytest.mark.parametrize("var", list(sandbox.REMOVED_ENV_VARS))
def test_scrubbed_env_removes_listed_vars(var, tmp_path):
    env = sandbox.scrubbed_env({var: "x", "HOME": "/h", "PATH": "/usr/bin"}, tmp_path / "m.db", REPO_ROOT)
    assert var not in env or (var == "AGENT_MEMORY_DB" and env[var] == str(tmp_path / "m.db"))
    assert env["HOME"] == "/h"


def test_scrubbed_env_removes_prefixes_and_prefixes_path(tmp_path):
    base = {"TAKT_ANYTHING": "1", "AGENT_TAKT_FOO": "2", "KEEP": "k", "PATH": "/usr/bin"}
    env = sandbox.scrubbed_env(base, tmp_path / "m.db", REPO_ROOT)
    assert "TAKT_ANYTHING" not in env and "AGENT_TAKT_FOO" not in env and env["KEEP"] == "k"
    assert env["PATH"] == str(REPO_ROOT / ".venv" / "bin") + os.pathsep + "/usr/bin"
    assert env["AGENT_MEMORY_DB"] == str(tmp_path / "m.db")
    assert sandbox.scrubbed_env({}, tmp_path / "m.db", REPO_ROOT)["PATH"] == str(REPO_ROOT / ".venv" / "bin")


def test_apply_env_makes_environ_equal(monkeypatch):
    fake = {"A": "1", "B": "2"}
    monkeypatch.setattr(os, "environ", fake)
    sandbox.apply_env({"B": "3", "C": "4"})
    assert fake == {"B": "3", "C": "4"}


# Scenario: eval-harness / Isolated sandbox per run / Inherited memory DB variable is ignored
def test_inherited_memory_db_variable_is_ignored(tmp_path, fake_seeder, monkeypatch):
    operator_db = tmp_path / "operator" / "memory.db"
    operator_db.parent.mkdir()
    conn = sqlite3.connect(operator_db)
    conn.execute("CREATE TABLE t (x)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()
    before = operator_db.read_bytes()
    monkeypatch.setenv("AGENT_MEMORY_DB", str(operator_db))

    fixture = fixtures.load_fixture(SUITES / "smoke" / "smoke-defect-fix")
    sb = sandbox.build(_spec(fixture.path, tmp_path), fixture, configs.load_configuration("baseline"), seeder=fake_seeder)
    try:
        assert sb.memory_db != operator_db and sb.memory_db.is_relative_to(sb.root)
        assert sb.env["AGENT_MEMORY_DB"] == str(sb.memory_db)
        assert fake_seeder.memory_calls[0][0] == sb.memory_db
        assert fake_seeder.index_calls[0][1] == sb.memory_db
    finally:
        sandbox.destroy(sb)
    assert operator_db.read_bytes() == before


# ---------------------------------------------------------------- isolation guard


def _sb(root: Path, db: Path | None = None) -> Sandbox:
    return Sandbox(root=root, memory_db=db or root / ".takt" / "memory" / "memory.db")


def test_assert_isolated_accepts_outside_sandbox(tmp_path):
    root = tmp_path / "sbx"
    root.mkdir()
    sandbox.assert_isolated(_sb(root), repo_root=REPO_ROOT)


def test_assert_isolated_rejects_sandbox_under_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "inner").mkdir(parents=True)
    with pytest.raises(IsolationError, match="under repository root"):
        sandbox.assert_isolated(_sb(repo / "inner"), repo_root=repo)
    with pytest.raises(IsolationError):
        sandbox.assert_isolated(_sb(repo), repo_root=repo)


def test_assert_isolated_rejects_main_checkout_mismatch(tmp_path):
    root = tmp_path / "proj" / ".takt" / "worktrees" / "B-1"
    root.mkdir(parents=True)
    with pytest.raises(IsolationError, match="main_checkout_root"):
        sandbox.assert_isolated(_sb(root), repo_root=REPO_ROOT)


def test_assert_isolated_rejects_db_outside_sandbox(tmp_path):
    root = tmp_path / "sbx"
    root.mkdir()
    with pytest.raises(IsolationError, match="outside sandbox"):
        sandbox.assert_isolated(_sb(root, tmp_path / "elsewhere" / "memory.db"), repo_root=REPO_ROOT)


def test_assert_isolated_resolves_symlinks(tmp_path):
    repo = tmp_path / "repo"
    (repo / "inner").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(repo / "inner")
    with pytest.raises(IsolationError):
        sandbox.assert_isolated(_sb(link), repo_root=repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    link2 = tmp_path / "link2"
    link2.symlink_to(outside)
    sandbox.assert_isolated(_sb(link2), repo_root=repo)


# ---------------------------------------------------------------- generated config


# Scenario: eval-harness / Isolated sandbox per run / Generated config round-trips through takt
def test_generated_config_round_trips_through_takt(tmp_path):
    cfg = configs.apply_model_override(configs.load_configuration("baseline"), "claude-opus-5-5")
    templates = tmp_path / "tpl"
    templates.mkdir()
    sandbox.write_config(tmp_path, cfg, templates)
    loaded = load_config(tmp_path)
    assert loaded.default_runner == "claude"
    assert loaded.scheduler.max_corrective_attempts == 0
    assert loaded.scheduler.max_transient_retries == 0
    assert Path(loaded.templates_dir) == templates.resolve()
    assert loaded.model_for("claude", "developer") == "claude-opus-5-5"
    assert loaded.model_for("claude", "review") == "claude-opus-5-5"
    assert loaded.backend("claude").binary
    assert loaded.common.commit_bead_state is False


def test_config_overrides_deep_merge_nested_scheduler_keys(tmp_path):
    cfg = Configuration(
        name="x",
        config_overrides={"common": {"scheduler": {"max_transient_retries": 3}, "test_timeout_seconds": 9}},
    )
    data = sandbox.generate_config(cfg, tmp_path)
    assert data["common"]["scheduler"] == {"max_corrective_attempts": 0, "max_transient_retries": 3}
    assert data["common"]["test_timeout_seconds"] == 9
    assert data["common"]["commit_bead_state"] is False  # untouched sibling keys survive
    assert cfg.config_overrides["common"]["scheduler"] == {"max_transient_retries": 3}  # input not mutated


def test_generate_config_applies_repo_models_when_configuration_has_none(tmp_path):
    cfg = Configuration(name="x")
    data = sandbox.generate_config(cfg, tmp_path, repo_root=REPO_ROOT)
    repo_cfg = load_config(REPO_ROOT)
    backend = data[cfg.runner]
    assert backend["model_default"] == repo_cfg.backend(cfg.runner).model_default
    assert backend["model_by_agent"] == dict(repo_cfg.backend(cfg.runner).model_by_agent or {})
    # configuration-specified models win over the repo's
    over = sandbox.generate_config(
        Configuration(name="y", model_by_agent={"developer": "custom"}), tmp_path, repo_root=REPO_ROOT
    )
    assert over[cfg.runner]["model_by_agent"]["developer"] == "custom"


def test_generate_config_unknown_runner_raises_keyerror(tmp_path):
    with pytest.raises(KeyError):
        sandbox.generate_config(Configuration(name="x", runner="nonexistent"), tmp_path)


# ---------------------------------------------------------------- sandbox construction


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_build_creates_isolated_git_sandbox_with_seed(tmp_path, fake_seeder):
    fixture = fixtures.load_fixture(SUITES / "smoke" / "smoke-defect-fix")
    cfg = configs.load_configuration("baseline")
    sb = sandbox.build(_spec(fixture.path, tmp_path, cfg), fixture, cfg, seeder=fake_seeder)
    try:
        assert not sb.root.is_relative_to(REPO_ROOT)
        assert sb.root.name.startswith(sandbox.SANDBOX_PREFIX)
        assert _git(sb.root, "rev-parse", "HEAD") == sb.base_sha
        assert "ROUND_DOWN" in (sb.root / "invoicekit" / "tax.py").read_text(encoding="utf-8")  # seed.patch applied
        assert (sb.root / ".takt" / "config.yaml").is_file()
        assert sb.root_id and sb.bead_ids["fix"] == sb.root_id
        sandbox.assert_isolated(sb, REPO_ROOT)
        # no hidden check file in the sandbox, in any form
        assert not list(sb.root.rglob("test_hidden.py"))
        assert not (sb.root / "checks").exists()
    finally:
        sandbox.destroy(sb)
    assert not sb.root.exists()


def test_build_seeds_documents_memory_and_distractors(tmp_path, fake_seeder):
    fixture = fixtures.load_fixture(SUITES / "memory-usage" / "mem-feature-namespace")
    cfg = configs.load_configuration("baseline")
    sb = sandbox.build(_spec(fixture.path, tmp_path, cfg), fixture, cfg, seeder=fake_seeder)
    try:
        entries = fake_seeder.memory_calls[0][1]
        planted = [e for e in entries if "INV-" in e["text"]]
        assert planted and planted[0]["namespace"] == f"feature:{sb.root_id}"
        assert "{root}" not in "".join(e["namespace"] for e in entries)
        assert len(entries) > len(planted) + 20  # distractors are included
        assert fake_seeder.index_calls == [(sb.root, sb.memory_db)]
    finally:
        sandbox.destroy(sb)


@pytest.mark.parametrize(
    ("fixture_name", "path_in_sandbox"),
    [
        ("mem-adr-linked", "adr/approved/adr.md"),
        ("mem-spec-only", "specs/planned/spec.md"),
    ],
)
def test_build_commits_seeded_documents(tmp_path, fake_seeder, fixture_name, path_in_sandbox):
    fixture = fixtures.load_fixture(SUITES / "memory-usage" / fixture_name)
    cfg = configs.load_configuration("baseline")
    sb = sandbox.build(_spec(fixture.path, tmp_path, cfg), fixture, cfg, seeder=fake_seeder)
    try:
        assert (sb.root / path_in_sandbox).is_file()
        assert path_in_sandbox in _git(sb.root, "ls-files").splitlines()
    finally:
        sandbox.destroy(sb)


def test_build_failure_cleans_up_sandbox(tmp_path, fake_seeder, monkeypatch):
    created: list[Path] = []
    real = sandbox.tempfile.mkdtemp

    def tracking(*a, **k):
        p = real(*a, **k)
        created.append(Path(p))
        return p

    monkeypatch.setattr(sandbox.tempfile, "mkdtemp", tracking)

    class Boom(type(fake_seeder)):
        def seed_memory(self, *a, **k):
            raise RuntimeError("seeding exploded")

    fixture = fixtures.load_fixture(SUITES / "smoke" / "smoke-defect-fix")
    cfg = configs.load_configuration("baseline")
    with pytest.raises(RuntimeError, match="seeding exploded"):
        sandbox.build(_spec(fixture.path, tmp_path, cfg), fixture, cfg, seeder=Boom())
    assert created and not created[0].exists()


def test_assert_no_hidden_checks_detects_leak(tmp_path):
    fixture = fixtures.load_fixture(SUITES / "smoke" / "smoke-defect-fix")
    root = tmp_path / "root"
    root.mkdir()
    sandbox.assert_no_hidden_checks(root, fixture)
    (root / "tests").mkdir()
    (root / "tests" / "test_hidden.py").write_bytes((fixture.path / "checks" / "test_hidden.py").read_bytes())
    with pytest.raises(IsolationError, match="hidden check file present"):
        sandbox.assert_no_hidden_checks(root, fixture)


def test_destroy_refuses_non_sandbox_directory(tmp_path):
    victim = tmp_path / "important"
    victim.mkdir()
    (victim / "f").write_text("x", encoding="utf-8")
    with pytest.raises(IsolationError, match="not a harness sandbox"):
        sandbox.destroy(Sandbox(root=victim))
    assert (victim / "f").exists()


def test_memory_entries_load_distractor_formats(tmp_path, monkeypatch):
    shared = tmp_path / "suites"
    shared.mkdir()
    (shared / "d.yaml").write_text(yaml.safe_dump(["plain", {"namespace": "feature:{root}", "text": "t"}]), encoding="utf-8")
    monkeypatch.setattr(sandbox, "SUITES_DIR", shared)
    from evals.harness.models import Fixture

    fx = Fixture(name="f", seed={"memory_distractors": "d.yaml", "memory": [{"namespace": "global", "text": "m"}]})
    entries = sandbox.memory_entries(fx, "B-1")
    assert entries == [
        {"namespace": "global", "text": "m"},
        {"namespace": "global", "text": "plain"},
        {"namespace": "feature:B-1", "text": "t"},
    ]
