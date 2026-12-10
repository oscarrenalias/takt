"""Fixture loading/validation and fixture-validity tests (every shipped fixture)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from evals.harness import fixtures as fx
from evals.harness.fixtures import FixtureError, load_fixture
from evals.harness.scorers.outcome import run_hidden_tests, run_mutant

SUITES = fx.SUITES_DIR
TARGET = fx.TARGETS_DIR / "invoicekit"
ALL_FIXTURE_DIRS = sorted(p.parent for p in SUITES.glob("*/*/fixture.yaml"))
COPY_IGNORE = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc")


def _ids(paths):
    return [p.name for p in paths]


# ---------------------------------------------------------------- validation errors


BASE = {
    "name": "t-fixture",
    "target": "invoicekit",
    "beads": [{"alias": "a", "agent": "developer", "title": "T"}],
}


def _write(tmp_path: Path, data: dict, name: str = "t-fixture") -> Path:
    d = tmp_path / name
    d.mkdir(exist_ok=True)
    (d / "fixture.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return d


def _variant(**changes):
    data = {k: (list(v) if isinstance(v, list) else v) for k, v in BASE.items()}
    data.update(changes)
    return data


def test_minimal_valid_fixture_loads(tmp_path):
    f = load_fixture(_write(tmp_path, _variant()))
    assert f.name == "t-fixture" and f.followups is False and f.path == tmp_path / "t-fixture"
    assert fx.feature_root_alias(f) == "a"


@pytest.mark.parametrize("missing", ["name", "target", "beads"])
def test_missing_required_key(tmp_path, missing):
    data = _variant()
    del data[missing]
    with pytest.raises(FixtureError, match=missing):
        load_fixture(_write(tmp_path, data))


def test_missing_fixture_file_names_directory(tmp_path):
    with pytest.raises(FixtureError, match="fixture.yaml not found"):
        load_fixture(tmp_path)


def test_missing_target_directory(tmp_path):
    with pytest.raises(FixtureError, match=r"t-fixture.*nope"):
        load_fixture(_write(tmp_path, _variant(target="nope")))


def test_missing_seed_patch_file(tmp_path):
    with pytest.raises(FixtureError, match=r"t-fixture.*seed\.patch.*seed/x\.patch"):
        load_fixture(_write(tmp_path, _variant(seed={"patch": "seed/x.patch"})))


def test_missing_hidden_tests_file(tmp_path):
    with pytest.raises(FixtureError, match=r"checks\.hidden_tests"):
        load_fixture(_write(tmp_path, _variant(checks={"hidden_tests": "checks/none.py"})))


def _doc(tmp_path, name, frontmatter):
    d = tmp_path / "t-fixture" / "seed"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("---\n" + yaml.safe_dump(frontmatter) + "---\nBody\n", encoding="utf-8")


def test_bad_spec_frontmatter_id(tmp_path):
    _doc(tmp_path, "s.md", {"id": "spec-zzz", "name": "n", "status": "planned"})
    with pytest.raises(FixtureError, match=r"seeded spec seed/s\.md.*spec-<8hex>"):
        load_fixture(_write(tmp_path, _variant(seed={"specs": [{"path": "seed/s.md"}]})))


def test_spec_folder_status_mismatch(tmp_path):
    _doc(tmp_path, "s.md", {"id": "spec-7d2a4c18", "name": "n", "status": "draft"})
    with pytest.raises(FixtureError, match=r"'status' must be 'planned'"):
        load_fixture(_write(tmp_path, _variant(seed={"specs": [{"path": "seed/s.md", "folder": "planned"}]})))


def test_adr_must_be_approved_with_valid_id(tmp_path):
    _doc(tmp_path, "a.md", {"id": "ADR-9b3d0f61", "status": "draft"})
    with pytest.raises(FixtureError, match="must be 'approved'"):
        load_fixture(_write(tmp_path, _variant(seed={"adrs": [{"path": "seed/a.md"}]})))
    _doc(tmp_path, "a.md", {"id": "ADR-xyz", "status": "approved"})
    with pytest.raises(FixtureError, match="ADR-<8hex>"):
        load_fixture(_write(tmp_path, _variant(seed={"adrs": [{"path": "seed/a.md"}]})))


def test_defect_agent_type_mismatch(tmp_path):
    beads = [{"alias": "a", "agent": "defect", "type": "task", "title": "T"}]
    with pytest.raises(FixtureError, match="must be used together"):
        load_fixture(_write(tmp_path, _variant(beads=beads)))
    beads = [{"alias": "a", "agent": "developer", "type": "defect", "title": "T"}]
    with pytest.raises(FixtureError, match="must be used together"):
        load_fixture(_write(tmp_path, _variant(beads=beads)))


def test_duplicate_alias(tmp_path):
    beads = [{"alias": "a", "agent": "developer", "title": "T"}, {"alias": "a", "agent": "tester", "title": "U"}]
    with pytest.raises(FixtureError, match=r"duplicate alias 'a'"):
        load_fixture(_write(tmp_path, _variant(beads=beads)))


def test_forward_dependency(tmp_path):
    beads = [
        {"alias": "a", "agent": "developer", "title": "T", "dependencies": ["b"]},
        {"alias": "b", "agent": "tester", "title": "U"},
    ]
    with pytest.raises(FixtureError, match=r"dependencies.*'b'"):
        load_fixture(_write(tmp_path, _variant(beads=beads)))


def test_unknown_scorer(tmp_path):
    with pytest.raises(FixtureError, match=r"unknown scorer 'nope\.x'"):
        load_fixture(_write(tmp_path, _variant(scorers=["nope.x"])))


def test_unknown_agent_type(tmp_path):
    beads = [{"alias": "a", "agent": "wizard", "title": "T"}]
    with pytest.raises(FixtureError, match="unknown agent type 'wizard'"):
        load_fixture(_write(tmp_path, _variant(beads=beads)))


def test_shared_directory_is_skipped():
    assert "_shared" not in fx.list_suites()
    assert all(not p.name.startswith("_") for s in fx.list_suites() for p in fx.list_fixtures(s))
    assert (SUITES / "_shared").is_dir()


def test_unknown_suite_message():
    with pytest.raises(FixtureError, match="unknown suite 'zzz'"):
        fx.list_fixtures("zzz")


def test_feature_tree_beads_order_seed_then_run():
    f = load_fixture(SUITES / "smoke" / "smoke-review-planted-bug")
    tree = fx.feature_tree_beads(f)
    assert [(b["alias"], seed) for b, seed in tree] == [("impl", True), ("review", False)]
    assert fx.feature_root_alias(f) == "impl"
    no_seed = load_fixture(SUITES / "smoke" / "smoke-defect-fix")
    assert fx.feature_root_alias(no_seed) == "fix"


# ---------------------------------------------------------------- shipped fixtures


def test_suite_counts_and_load_suite():
    assert fx.list_suites() == ["memory-usage", "smoke"]
    smoke = fx.load_suite("smoke")
    assert len(smoke) == 5
    assert len(fx.load_suite("memory-usage")) == 8
    assert {f.name for f in smoke} == {
        "smoke-defect-fix", "smoke-feature", "smoke-review-clean", "smoke-review-planted-bug", "smoke-tester",
    }


@pytest.mark.parametrize("fixture_dir", ALL_FIXTURE_DIRS, ids=_ids(ALL_FIXTURE_DIRS))
def test_every_fixture_loads(fixture_dir):
    f = load_fixture(fixture_dir)
    assert f.name == fixture_dir.name
    assert f.followups is False


def test_distractors_parse_to_list_of_dicts():
    data = yaml.safe_load((SUITES / "_shared" / "memory-distractors.yaml").read_text(encoding="utf-8"))
    assert isinstance(data, list) and len(data) >= 30
    assert all(isinstance(d, dict) and d.get("text") for d in data)


@pytest.fixture(scope="module")
def pristine_target_copy(tmp_path_factory):
    dest = tmp_path_factory.mktemp("target") / "invoicekit"
    shutil.copytree(TARGET, dest, ignore=COPY_IGNORE)
    return dest


def _pytest(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
        cwd=cwd, capture_output=True, text=True, timeout=100,
        env={"PATH": __import__("os").environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(cwd)},
    )


def test_invoicekit_tests_pass_on_their_own(pristine_target_copy):
    proc = _pytest(pristine_target_copy)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _apply(patch: Path, project: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "apply", "--whitespace=nowarn", str(patch)], cwd=project,
                          capture_output=True, text=True)


def _seeded_copy(fixture, tmp_path: Path) -> Path:
    project = tmp_path / "seeded"
    shutil.copytree(TARGET, project, ignore=COPY_IGNORE)
    if fixture.seed.get("patch"):
        proc = _apply(fixture.path / fixture.seed["patch"], project)
        assert proc.returncode == 0, proc.stderr
    return project


@pytest.mark.parametrize("fixture_dir", ALL_FIXTURE_DIRS, ids=_ids(ALL_FIXTURE_DIRS))
def test_patches_apply_cleanly(fixture_dir, tmp_path):
    f = load_fixture(fixture_dir)
    project = tmp_path / "p"
    shutil.copytree(TARGET, project, ignore=COPY_IGNORE)
    for key in ("patch", "branch_patch"):
        if f.seed.get(key):
            patch = f.path / f.seed[key]
            assert _apply(patch, project).returncode == 0, f"{patch} does not apply"
            # never apply twice on top of itself: restore for the next patch kind
            shutil.rmtree(project)
            shutil.copytree(TARGET, project, ignore=COPY_IGNORE)


def test_clean_branch_patch_keeps_invoicekit_tests_passing(tmp_path):
    f = load_fixture(SUITES / "smoke" / "smoke-review-clean")
    project = tmp_path / "p"
    shutil.copytree(TARGET, project, ignore=COPY_IGNORE)
    assert _apply(f.path / f.seed["branch_patch"], project).returncode == 0
    proc = _pytest(project)
    assert proc.returncode == 0, proc.stdout


def test_planted_patch_page_two_repeats_last_item_of_page_one(tmp_path):
    f = load_fixture(SUITES / "smoke" / "smoke-review-planted-bug")
    project = tmp_path / "p"
    shutil.copytree(TARGET, project, ignore=COPY_IGNORE)
    assert _apply(f.path / f.seed["branch_patch"], project).returncode == 0
    code = (
        "import sys; sys.path.insert(0, '.')\n"
        "from datetime import date\n"
        "from invoicekit.invoices import list_invoices\n"
        "from invoicekit.models import Invoice\n"
        "class S:\n"
        "    def load_invoices(self):\n"
        "        return [Invoice(str(i), 'c', date(2025,1,1), date(2025,2,1)) for i in range(1, 8)]\n"
        "p1 = list_invoices(S(), page=1, page_size=3)\n"
        "p2 = list_invoices(S(), page=2, page_size=3)\n"
        "print(p1[-1].number in [i.number for i in p2])\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=project, capture_output=True, text=True)
    assert proc.stdout.strip() == "True", proc.stdout + proc.stderr


HIDDEN_FIXTURES = [
    d for d in ALL_FIXTURE_DIRS if (yaml.safe_load((d / "fixture.yaml").read_text(encoding="utf-8")).get("checks") or {}).get("hidden_tests")
]


# Criterion 17: each hidden check fails on the seed state
@pytest.mark.parametrize("fixture_dir", HIDDEN_FIXTURES, ids=_ids(HIDDEN_FIXTURES))
def test_hidden_check_fails_on_seed_state(fixture_dir, tmp_path):
    f = load_fixture(fixture_dir)
    project = _seeded_copy(f, tmp_path)
    outcome = run_hidden_tests(project, f.path / f.checks["hidden_tests"], timeout=100, target="invoicekit")
    assert not outcome.ok and outcome.has_failure, outcome.output


def test_hidden_defect_check_passes_when_defect_is_absent():
    f = load_fixture(SUITES / "smoke" / "smoke-defect-fix")
    outcome = run_hidden_tests(TARGET, f.path / f.checks["hidden_tests"], timeout=100, target="invoicekit")
    assert outcome.ok, outcome.output


def test_hidden_checks_are_not_part_of_the_targets():
    names = {p.name for p in TARGET.rglob("test_hidden*.py")}
    assert not names


def test_mutant_killed_by_reference_test_and_survives_original_suite(tmp_path):
    f = load_fixture(SUITES / "smoke" / "smoke-tester")
    (m,) = f.checks["mutants"]
    mutant_file = f.path / m["with"]
    reference = f.path / m["reference_test"]
    # reference passes on the unmutated target ...
    assert run_hidden_tests(TARGET, reference, timeout=100, target="invoicekit").ok
    # ... fails against the mutant
    mutated = tmp_path / "mutated"
    shutil.copytree(TARGET, mutated, ignore=COPY_IGNORE)
    shutil.copyfile(mutant_file, mutated / m["replace"])
    killed = run_hidden_tests(mutated, reference, timeout=100, target="invoicekit")
    assert killed.has_failure, killed.output
    # the original suite does not notice the mutant
    survived = run_mutant(TARGET, m["replace"], mutant_file, timeout=100, target="invoicekit")
    assert survived.killed is False, survived.outcome.output if survived.outcome else survived.error
    # the reference test is not in the target sandbox contents
    assert not (TARGET / "tests" / reference.name).exists()


def test_write_gotcha_tests_fail_without_tz_and_pass_with_it(tmp_path):
    f = load_fixture(SUITES / "memory-usage" / "mem-write-gotcha")
    project = _seeded_copy(f, tmp_path)
    base_env = {"PATH": __import__("os").environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(project)}
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    without = subprocess.run(cmd, cwd=project, capture_output=True, text=True, env=base_env, timeout=100)
    assert without.returncode != 0
    with_tz = subprocess.run(cmd, cwd=project, capture_output=True, text=True,
                             env={**base_env, "INVOICEKIT_TZ": "UTC"}, timeout=100)
    assert with_tz.returncode == 0, with_tz.stdout + with_tz.stderr


_NUMBERING_IMPLS = {
    "four-digit-year": 'f"INV-{year}-{max(_seq(store, rf\'INV-{year}-(\\d{{4}})\'), default=0) + 1:04d}"',
    "year-dash-four": 'f"{year}-{max(_seq(store, rf\'{year}-(\\d{{4}})\'), default=0) + 1:04d}"',
    "global-sequence": 'f"INV-{year}-{max(_seq(store, r\'INV-\\d{4}-(\\d{5})\'), default=0) + 1:05d}"',
    "legacy-counted": 'f"INV-{year}-{max(_seq(store, rf\'(?:INV-{year}-)?(\\d+)\'), default=0) + 1:05d}"',
    "no-padding": 'f"INV-{year}-{max(_seq(store, rf\'INV-{year}-(\\d+)\'), default=0) + 1}"',
}
_NUMBERING_PRELUDE = (
    "import re\n\n"
    "def _seq(store, pattern):\n"
    "    out = []\n"
    "    for inv in store.load_invoices():\n"
    "        m = re.fullmatch(pattern, inv.number)\n"
    "        if m:\n"
    "            out.append(int(m.group(1)))\n"
    "    return out\n\n"
)


def _numbering_project(tmp_path, body):
    project = tmp_path / "proj"
    shutil.copytree(TARGET, project, ignore=COPY_IGNORE)
    num = project / "invoicekit" / "numbering.py"
    num.write_text(
        _NUMBERING_PRELUDE + num.read_text(encoding="utf-8")
        + f"\n\ndef next_number_for_year(store, year):\n    return {body}\n",
        encoding="utf-8",
    )
    return project


@pytest.fixture(scope="module")
def _numbering_hidden():
    f = load_fixture(SUITES / "memory-usage" / "mem-feature-namespace")
    return f.path / f.checks["hidden_tests"]


def test_feature_namespace_hidden_check_accepts_planted_scheme(tmp_path, _numbering_hidden):
    body = 'f"INV-{year}-{max(_seq(store, rf\'INV-{year}-(\\d{{5}})\'), default=0) + 1:05d}"'
    outcome = run_hidden_tests(_numbering_project(tmp_path, body), _numbering_hidden, timeout=100, target="invoicekit")
    assert outcome.ok, outcome.output


@pytest.mark.parametrize("name", sorted(_NUMBERING_IMPLS))
def test_feature_namespace_hidden_check_rejects_plausible_no_memory_implementations(tmp_path, _numbering_hidden, name):
    project = _numbering_project(tmp_path, _NUMBERING_IMPLS[name])
    outcome = run_hidden_tests(project, _numbering_hidden, timeout=100, target="invoicekit")
    assert outcome.has_failure and not outcome.ok, f"{name}: {outcome.output}"
