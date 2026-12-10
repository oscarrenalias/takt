"""Tests for evals.harness.models and evals.harness.configs."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from evals.harness import configs
from evals.harness.models import Configuration, Fixture, RunResult, RunSpec

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS_DIR = REPO_ROOT / "evals" / "harness"
AGENT_FILES = {"defect.md", "developer.md", "documentation.md", "review.md", "tester.md"}


# ---------------------------------------------------------------- models


def test_import_has_no_side_effects(tmp_path):
    code = "import sys, evals.harness.models as m; print(sorted(k for k in sys.modules if k.startswith('agent_takt')))"
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_runspec_roundtrips_through_json():
    cfg = Configuration(name="c", templates_overlay="variants/x", model_by_agent={"developer": "m"}, path=Path("/x/c.yaml"))
    spec = RunSpec(eval_id="E-1", suite="s", fixture_path=Path("/f"), configuration=cfg, rep=2, cycle_cap=4)
    back = RunSpec.from_dict(json.loads(json.dumps(spec.to_dict())))
    assert back == spec


def test_runresult_roundtrips_and_rejects_bad_status():
    r = RunResult(eval_id="E", takt_commit="c", config_name="n", config_fingerprint="f", suite="s", fixture="x",
                  metrics={"a.b": True})
    assert RunResult.from_dict(json.loads(json.dumps(r.to_dict()))) == r
    with pytest.raises(ValueError, match="invalid RunResult status"):
        RunResult(eval_id="E", takt_commit="c", config_name="n", config_fingerprint="f", suite="s", fixture="x",
                  status="weird")


def test_pytest_can_import_evals_package():
    import evals  # noqa: F401  (pythonpath = ["."])


@pytest.mark.parametrize("path", [None, Path("/some/dir")])
def test_configuration_and_fixture_from_dict_path(path):
    cfg = Configuration(name="c", path=path)
    assert Configuration.from_dict(cfg.to_dict()).path == path
    fx = Fixture(name="f", path=path)
    assert Fixture.from_dict(fx.to_dict()).path == path


# ---------------------------------------------------------------- configs


def test_load_configuration_by_name_and_path():
    by_name = configs.load_configuration("baseline")
    by_path = configs.load_configuration(configs.CONFIGS_DIR / "baseline.yaml")
    assert by_name.name == by_path.name == "baseline"
    assert by_name.runner == "claude"
    assert by_name.templates_overlay is None
    top = configs.load_configuration("top-placement")
    assert top.templates_overlay == "variants/top-placement"
    assert configs._overlay_dir(top) == configs.EVALS_DIR / "variants" / "top-placement"


def test_list_configurations_has_five():
    assert configs.list_configurations() == [
        "accountability",
        "baseline",
        "minimal",
        "top-minimal",
        "top-placement",
    ]


def test_missing_overlay_dir_raises(tmp_path):
    cfg = Configuration(name="x", templates_overlay="variants/does-not-exist")
    with pytest.raises(FileNotFoundError):
        configs.build_effective_templates(cfg, tmp_path / "out")
    with pytest.raises(FileNotFoundError):
        configs.fingerprint(cfg)


def test_unknown_configuration_raises():
    with pytest.raises(FileNotFoundError):
        configs.load_configuration("nope-not-here")


@pytest.mark.parametrize("name", ["accountability", "minimal", "top-placement"])
def test_overlay_dirs_complete_and_memory_sections(name):
    d = configs.EVALS_DIR / "variants" / name
    assert {p.name for p in d.glob("*.md")} == AGENT_FILES
    for p in d.glob("*.md"):
        text = p.read_text(encoding="utf-8")
        assert text.count("## Memory") == 1, p
    if name == "accountability":
        assert all("Accountability" in (d / f).read_text(encoding="utf-8") for f in AGENT_FILES)
    if name == "minimal":
        for f in AGENT_FILES:
            text = (d / f).read_text(encoding="utf-8")
            after = text.split("## Memory", 1)[1]
            body = after.split("## Assumptions", 1)[0].strip().splitlines()
            assert len([ln for ln in body if ln.strip()]) == 2, f
            assert "## Assumptions" in text
    if name == "top-placement":
        for f in AGENT_FILES:
            lines = (d / f).read_text(encoding="utf-8").splitlines()
            first_heading = [i for i, ln in enumerate(lines) if ln.startswith("## ")][0]
            assert lines[first_heading].strip() == "## Memory"


# Scenario: eval-harness / Configurations with fingerprints / Overlay overrides a single guardrail
def test_overlay_overrides_single_guardrail(tmp_path, monkeypatch):
    overlays = tmp_path / "evals"
    (overlays / "variants" / "only-dev").mkdir(parents=True)
    (overlays / "variants" / "only-dev" / "developer.md").write_text("OVERLAY DEVELOPER\n", encoding="utf-8")
    monkeypatch.setattr(configs, "EVALS_DIR", overlays)
    cfg = Configuration(name="only-dev", templates_overlay="variants/only-dev")
    out = configs.build_effective_templates(cfg, tmp_path / "out", REPO_ROOT)
    assert (out / "developer.md").read_text(encoding="utf-8") == "OVERLAY DEVELOPER\n"
    checked_in = REPO_ROOT / "templates" / "agents"
    others = [p for p in checked_in.glob("*.md") if p.name != "developer.md"]
    assert others
    for p in others:
        assert (out / p.name).read_bytes() == p.read_bytes()


def test_fingerprint_stable_and_sensitive(tmp_path, monkeypatch):
    base = configs.load_configuration("baseline")
    assert configs.fingerprint(base) == configs.fingerprint(base)
    assert len(configs.fingerprint(base)) == 12
    fp = configs.fingerprint(base)
    assert configs.fingerprint(replace(base, runner="codex")) != fp
    assert configs.fingerprint(replace(base, model_default="some-model", model_by_agent={"developer": "x"})) != fp
    assert configs.fingerprint(replace(base, config_overrides={"common": {"x": 1}})) != fp
    # overlay with guardrail content changes the fingerprint; changing the content again changes it again
    evals_dir = tmp_path / "evals"
    ov = evals_dir / "variants" / "v"
    ov.mkdir(parents=True)
    monkeypatch.setattr(configs, "EVALS_DIR", evals_dir)
    cfg = Configuration(name="v", templates_overlay="variants/v")
    (ov / "developer.md").write_text("one", encoding="utf-8")
    f1 = configs.fingerprint(cfg)
    (ov / "developer.md").write_text("two", encoding="utf-8")
    assert configs.fingerprint(cfg) != f1
    assert f1 != fp


# Scenario: eval-harness / Configurations with fingerprints / Model override derives a new configuration
def test_model_override_derives_new_configuration():
    base = configs.load_configuration("baseline")
    derived = configs.apply_model_override(base, "claude-opus-5-5")
    assert derived.name == "baseline@claude-opus-5-5"
    assert derived.derived_from == "baseline"
    assert derived.model_default == "claude-opus-5-5"
    assert set(derived.model_by_agent.values()) == {"claude-opus-5-5"}
    assert configs.fingerprint(derived) != configs.fingerprint(base)
    assert base.name == "baseline" and base.model_default is None  # input untouched


def test_resolve_models_prefers_config_over_repo():
    base = configs.load_configuration("baseline")
    resolved = configs.resolve_models(base)
    assert resolved  # repo/default config supplies models
    derived = configs.apply_model_override(base, "m-x")
    assert set(configs.resolve_models(derived).values()) == {"m-x"}


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@x", "PATH": __import__("os").environ["PATH"], "HOME": str(cwd)})


def test_takt_commit_dirty_only_for_src_and_templates(tmp_path):
    _git(tmp_path, "init", "-q")
    for d in ("src", "templates", "other"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "f.txt").write_text("a", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "x")
    sha = configs.takt_commit(tmp_path)
    assert len(sha) == 40 and not sha.endswith("-dirty")
    (tmp_path / "other" / "f.txt").write_text("changed", encoding="utf-8")
    assert configs.takt_commit(tmp_path) == sha
    (tmp_path / "src" / "f.txt").write_text("changed", encoding="utf-8")
    assert configs.takt_commit(tmp_path) == f"{sha}-dirty"


def test_configs_module_has_no_scheduler_storage_or_git_imports():
    tree = ast.parse((HARNESS_DIR / "configs.py").read_text(encoding="utf-8"))
    banned = ("agent_takt.scheduler", "agent_takt.storage", "agent_takt.gitutils")
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [node.module or ""]
        for m in mods:
            assert not m.startswith(banned), m


# Criterion 18
def test_takt_adapter_is_only_module_importing_internals():
    banned = ("agent_takt.scheduler", "agent_takt.storage", "agent_takt.gitutils")
    banned_names = {"scheduler", "storage", "gitutils"}
    offenders = []
    for path in sorted(HARNESS_DIR.rglob("*.py")):
        if path.name == "takt_adapter.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                hits = [a.name for a in node.names if a.name.startswith(banned)]
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                hits = [mod] if mod.startswith(banned) else []
                if mod == "agent_takt":
                    hits += [a.name for a in node.names if a.name in banned_names]
            else:
                continue
            if hits:
                offenders.append(f"{path.relative_to(REPO_ROOT)}: {hits}")
    assert not offenders, offenders
    adapter = (HARNESS_DIR / "takt_adapter.py").read_text(encoding="utf-8")
    assert "agent_takt.cli.services" in adapter  # the adapter is where wiring lives
