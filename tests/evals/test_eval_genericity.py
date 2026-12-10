"""Genericity guard: the eval harness core and report know no suite and no language.

(a) a static scan of the core modules for suite-specific identifiers and wording;
(b) a throwaway suite (own suite.yaml, fixtures, toy scorer module, badge and custom section)
    that renders with no core change, plus suite.yaml validation;
(c) a smoke-only report with no memory wording;
(d) a throwaway non-Python target driving the target-tests and hidden-check scorers;
(e) multi-suite rendering.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from evals.harness import extensions, fixtures, html_report, metrics, reporting, targets
from evals.harness import scorers as scorer_registry
from evals.harness.models import Configuration, Fixture, RunContext, RunResult
from evals.harness.sample_results import write_sample_results
from evals.harness.scorers import common, outcome

HARNESS = Path(fixtures.EVALS_DIR) / "harness"

# Modules that must stay suite-agnostic.
CORE_MODULES = [
    "html_report", "reporting", "fixtures", "metrics", "models", "configs", "sandbox", "execute", "cli",
    "stats", "history",
]
# Generic modules that are not core but must not name suites either.
SUPPORT_MODULES = ["extensions", "targets", "sample_results"]

SUITE_WORDS = [
    r"\bmemory\.[a-z_]", r"\breview\.[a-z_]", r"\boutcome\.[a-z_]", r"planted", r"looked", r"lookup",
    r"searched", r"mutant", r"control task",
]
# Language/toolchain assumptions that must not appear in the core or in the target-driven scorers.
LANGUAGE_WORDS = ["pytest", "py_compile", "__pycache__", "sys.executable -m"]

# Documented allow-list: generic words that legitimately remain, stripped before scanning.
#  - ``planted`` in models.py / fixtures.py is the fixture.yaml key name, an opaque mapping those
#    modules pass through to the scorers that own it; they never read its contents.
#  - ``memory.db`` in sandbox.py / cli.py is the file name of takt's own database, which sandbox
#    seeding (a generic takt capability) creates and points the isolated environment at.
ALLOWED = {
    "models": [r"\bplanted\b"],
    "fixtures": [r"\bplanted\b"],
    "sandbox": [r"\bmemory\.db\b"],
    "cli": [r"\bmemory\.db\b"],
}


def _source(name: str, rel: str = "") -> str:
    path = HARNESS / rel / f"{name}.py"
    text = path.read_text(encoding="utf-8")
    for pattern in ALLOWED.get(name, []) if not rel else []:
        text = re.sub(pattern, "", text)
    return text


def _hits(text: str, patterns: list[str]) -> list[str]:
    return [p for p in patterns if re.search(p, text, re.IGNORECASE)]


# ---------------------------------------------------------------- (a) static guard


@pytest.mark.parametrize("module", CORE_MODULES + SUPPORT_MODULES)
def test_core_modules_name_no_suite(module):
    assert _hits(_source(module), SUITE_WORDS) == [], f"{module}.py contains suite-specific wording"


@pytest.mark.parametrize("module", CORE_MODULES)
def test_core_modules_assume_no_language(module):
    assert _hits(_source(module), [re.escape(w) for w in LANGUAGE_WORDS]) == []


@pytest.mark.parametrize("module", ["common", "outcome"])
def test_target_driven_scorers_assume_no_language(module):
    assert _hits(_source(module, "scorers"), [re.escape(w) for w in LANGUAGE_WORDS]) == []


def test_scorer_modules_own_their_metric_metadata():
    for name in ("memory.searched", "memory.found_planted", "outcome.hidden_tests_pass", "review.flagged_planted",
                 "review.false_alarm", "common.cost_usd"):
        info = metrics.get(name)
        assert info is not None and info.label != name, name
    assert metrics.phrase("memory.searched") == "looked things up"
    assert metrics.is_inverted("review.false_alarm") and metrics.outcome_label("review.false_alarm") == "No false alarm"
    assert {"lookups", "verdict_findings", "hidden_checks"} <= set(extensions.known_sections())
    assert scorer_registry.declared_metrics("outcome.hidden_tests") == (
        "outcome.hidden_tests_pass", "outcome.hidden_tests_passed", "outcome.hidden_tests_failed")
    assert metrics.label("not.registered") == "not.registered" and metrics.phrase("not.registered") == "not.registered"


# ---------------------------------------------------------------- (b) throwaway suite

TOY_SCORER = '''
from evals.harness.extensions import esc, register_section
from evals.harness.metrics import HIGHER_BETTER, metric
from evals.harness.scorers import scorer


@scorer("toy.check", metrics=[metric("toy.passed", "Toy passed", "The toy check passed.", "bool", HIGHER_BETTER,
                                     phrase="passed the toy check")])
def toy_check(ctx):
    return {"toy.passed": True}


register_section("toy_section", "Toy section",
                 lambda detail: "<p>toy detail for run " + esc(detail["rep"]) + "</p>")
'''

TOY_SUITE = {
    "title": "Toy suite",
    "question": "Does the toy thing work?",
    "headline_metrics": ["toy.passed", "common.cost_usd"],
    "primary_outcome": ["toy.passed"],
    "badges": ["toy.passed"],
    "panel_sections": ["result_line", "toy_section", "checks"],
    "explainer": "The toy explainer paragraph.",
    "scorer_modules": ["toy_scorer.py"],
    "control": {"label": "holdout", "description": "toy holdout", "excluded_metrics": ["toy.passed"]},
}


def _toy_fixture(root: Path, name: str, **extra) -> None:
    d = root / name
    d.mkdir(parents=True)
    data = {
        "name": name, "target": "invoicekit", "scorers": ["toy.check"],
        "beads": [{"alias": "a", "agent": "developer", "title": f"Toy task {name}"}],
        "shows": {"text": f"toy quote {name}", "source": "toy source"},
        **extra,
    }
    (d / "fixture.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.fixture(scope="module")
def toy_suites(tmp_path_factory):
    root = tmp_path_factory.mktemp("toy-suites")
    suite = root / "toy"
    suite.mkdir()
    (suite / "toy_scorer.py").write_text(TOY_SCORER, encoding="utf-8")
    (suite / "suite.yaml").write_text(yaml.safe_dump(TOY_SUITE), encoding="utf-8")
    _toy_fixture(suite, "toy-one")
    _toy_fixture(suite, "toy-two", kind="control")
    yield root
    # the toy scorer registered itself globally: take it out again
    scorer_registry._REGISTRY.pop("toy.check", None)
    scorer_registry._DECLARED.pop("toy.check", None)
    metrics.METRICS.pop("toy.passed", None)
    extensions._SECTIONS.pop("toy_section", None)
    for key in [k for k in sys.modules if k.startswith("evals_suite_toy_")]:
        sys.modules.pop(key, None)
    fixtures._MODULES.clear()


def _toy_results(tmp_path: Path) -> Path:
    d = tmp_path / "E-20260102-abc123"
    d.mkdir(parents=True)
    runs = []
    for fx in ("toy-one", "toy-two"):
        for cfg in ("baseline", "variant"):
            for rep in (1, 2):
                runs.append(RunResult(
                    eval_id="E-20260102-abc123", takt_commit="c", config_name=cfg, config_fingerprint="f",
                    suite="toy", fixture=fx, rep=rep, models={"developer": "model-dev", "review": "model-rev"},
                    metrics={"toy.passed": rep == 1, "common.bead_done": True, "common.cost_usd": 0.1,
                             "common.turns": 5}))
    (d / "runs.jsonl").write_text("".join(json.dumps(r.to_dict()) + "\n" for r in runs), encoding="utf-8")
    return d


def test_throwaway_suite_renders_with_no_core_changes(toy_suites, tmp_path):
    page = html_report.render_report_html(_toy_results(tmp_path), toy_suites)
    assert "Toy suite" in page and "Does the toy thing work?" in page
    assert "Toy passed" in page  # registry label of the toy metric, scoreboard and answer
    assert "agents passed the toy check" in page  # verb phrase from the scorer's declaration
    assert re.search(r'<span class="badge">Toy passed \d/\d</span>', page)  # the declared badge
    assert "<h4>Toy section</h4>" in page and "toy detail for run 1" in page  # the custom section
    assert "toy quote toy-one" in page and "<small>toy source</small>" in page  # shows:
    assert "The toy explainer paragraph." in page
    assert "A task tagged holdout (toy holdout)" in page and '<span class="tag">holdout</span>' in page
    assert "model-dev" in page and "model-rev" not in page  # only models of the run beads' agent types
    lowered = page.lower()
    for word in ("memory", "looked", "lookup", "planted fact", "smoke"):
        assert word not in lowered, word


def test_toy_control_metrics_show_as_grey_not_applicable(toy_suites, tmp_path):
    results = _toy_results(tmp_path)
    data = reporting.build_report_data(results, toy_suites)
    view = data["views"][0]
    two = next(r for r in view["matrix"] if r["name"] == "toy-two")
    assert two["control"] and two["control_label"] == "holdout" and two["square_meaning"].endswith("(holdout)")
    toy_fx = view["fixtures"]["toy-two"]
    run = next(r for r in view["runs"] if r.fixture == "toy-two")
    detail = reporting.build_run_detail(results, run, toy_fx, view["desc"])
    (check,) = [c for c in detail["checks"] if c["metric"] == "toy.passed"]
    assert check["ok"] is None and check["na"] == "n/a (holdout)"
    assert "Toy passed: n/a (holdout)" in detail["summary_line"]
    page = html_report.render_report_html(results, toy_suites)
    assert "n/a (holdout)" in page
    # the control fixture is left out of the rate: 2 baseline runs of toy-one only
    cell = view["scoreboard"][0]["cells"]["toy.passed"]["agg"]
    assert cell["n"] == 2


def test_suite_yaml_is_validated_at_load_time(tmp_path):
    def load(data):
        suite = tmp_path / "bad"
        suite.mkdir(exist_ok=True)
        (suite / "suite.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        return fixtures.load_suite_descriptor("bad", tmp_path)

    with pytest.raises(fixtures.SuiteError, match="unknown metric 'nope.metric'"):
        load({"headline_metrics": ["nope.metric"]})
    with pytest.raises(fixtures.SuiteError, match="unknown metric"):
        load({"badges": ["nope.metric"]})
    with pytest.raises(fixtures.SuiteError, match="unknown metric"):
        load({"primary_outcome": ["nope.metric"]})
    with pytest.raises(fixtures.SuiteError, match="unknown section 'nope_section'"):
        load({"panel_sections": ["checks", "nope_section"]})
    with pytest.raises(fixtures.SuiteError, match="unknown metric"):
        load({"control": {"excluded_metrics": ["nope.metric"]}})
    with pytest.raises(fixtures.SuiteError, match="unknown keys bogus"):
        load({"bogus": 1})
    with pytest.raises(fixtures.SuiteError, match="not a boolean metric"):
        load({"badges": ["common.cost_usd"]})
    ok = load({"title": "T", "panel_sections": ["checks", "lookups"], "control": {"label": "ctl"}})
    assert ok.panel_sections == ("checks", "lookups") and ok.control.label == "ctl" and ok.badges == ()
    default = fixtures.load_suite_descriptor("nope", tmp_path)
    assert default.panel_sections == ("agent_report", "result_line", "actions", "checks", "changes", "prompt",
                                      "artifacts")
    assert default.control is None and default.explainer == () and default.primary_outcome == ()


def test_fixture_shows_key_is_validated(tmp_path):
    suite = tmp_path / "s"
    _toy_fixture(suite, "ok-one", scorers=[])
    assert fixtures.load_fixture(suite / "ok-one").shows == {"text": "toy quote ok-one", "source": "toy source"}
    _toy_fixture(suite, "bad-one", scorers=[], shows={"source": "x"})
    with pytest.raises(fixtures.FixtureError, match=r"shows\.text"):
        fixtures.load_fixture(suite / "bad-one")


# ---------------------------------------------------------------- (c) smoke-only report


def test_smoke_only_report_has_no_memory_wording(tmp_path):
    results = write_sample_results(tmp_path / "E-smoke", suites=("smoke",))
    page = html_report.render_report_html(results)
    md = reporting.render_report(results)
    for text in (page, md):
        lowered = text.lower()
        for word in ("memory", "looked", "lookup", "searched", "planted fact", "control"):
            if word == "control" and text is page:
                continue  # a CSS class name, not wording
            assert word not in lowered, word
    assert "<h4>Lookups</h4>" not in page and "<h4>Verdict and findings</h4>" in page
    assert "<h4>Hidden checks</h4>" in page
    assert page.count('class="badge">Looked') == 0


# ---------------------------------------------------------------- (e) several suites in one report


def test_multi_suite_report_has_summary_and_one_section_per_suite(sample_multi):
    page = html_report.render_report_html(sample_multi)
    assert "<h1>Eval report - 2026-01-15</h1>" in page and "<title>Eval report - 2026-01-15</title>" in page
    overview = page[page.index('<section class="overview">'):page.index("</section>")]
    for title, question in (("Smoke", "Do agents still complete ordinary tasks correctly"),
                            ("Memory usage", "Do agents look things up in memory")):
        assert title in overview and question in overview
    assert 'href="#s0"' in overview and 'href="#s1"' in overview and "agents got the correct result" in overview
    sections = re.findall(r'<section class="suite" id="(s\d)">', page)
    assert sections == ["s0", "s1"]
    assert page.count('class="matrix"') == 2 and page.count('class="score"') == 2
    assert len(set(re.findall(r'id="f-differ[^"]*"', page))) == 2  # unique filter ids per suite
    md = reporting.render_report(sample_multi)
    assert md.startswith("# Eval report - 2026-01-15") and "## Memory usage" in md and "## Smoke" in md
    # each suite uses its own declarations: lookups only in the suite that declares them
    smoke = page[page.index('id="s1"'):page.index('id="technical-details"')]  # suites sort by name: memory-usage, smoke
    assert "<h4>Lookups</h4>" not in smoke and "<h4>Verdict and findings</h4>" in smoke


def test_report_main_sample_renders_both_suites(tmp_path, capsys):
    from evals.harness import cli

    assert cli.report_main(["--sample", str(tmp_path / "s")]) == 0
    page = (tmp_path / "s" / "report.html").read_text(encoding="utf-8")
    assert "Smoke" in page and "Memory usage" in page and page.count('<section class="suite"') == 2


# ---------------------------------------------------------------- (d) language-agnostic targets

SH_TARGET = {
    "language": "shell",
    "test_command": "sh run_tests.sh",
    "build_check_command": "sh -n run_tests.sh",
    "hidden_check_command": "sh {file}",
    "hidden_check_dest": "checks/",
    "ignore": ["*.tmp"],
}


@pytest.fixture
def sh_target(tmp_path, monkeypatch):
    root = tmp_path / "targets"
    proj = root / "shproj"
    proj.mkdir(parents=True)
    (proj / "target.yaml").write_text(yaml.safe_dump(SH_TARGET), encoding="utf-8")
    (proj / "run_tests.sh").write_text('test "$(cat value.txt)" = ok\n', encoding="utf-8")
    (proj / "value.txt").write_text("ok\n", encoding="utf-8")
    monkeypatch.setattr(targets, "TARGETS_DIR", root)
    return proj


def _ctx(sandbox: Path, fixture_dir: Path | None = None, checks: dict | None = None) -> RunContext:
    return RunContext(
        fixture=Fixture(name="f", target="shproj", checks=checks or {}, path=fixture_dir),
        configuration=Configuration(name="baseline"), sandbox_path=sandbox)


def test_target_descriptor_fields(sh_target):
    spec = targets.load_target("shproj")
    assert spec.language == "shell" and spec.test_command == "sh run_tests.sh"
    assert spec.hidden_check_command == "sh {file}" and spec.hidden_check_dest == "checks/"
    assert targets.is_ignored("a/b/x.tmp", spec) and not targets.is_ignored("a/b/x.sh", spec)
    assert targets.parse_counts(spec, "3 passed") == (None, None)  # no result_counts declared
    py = targets.load_target("invoicekit", Path(fixtures.TARGETS_DIR))
    assert py.hidden_check_command.endswith("{file}") and py.result_counts and "__pycache__" in py.ignore
    assert targets.parse_counts(py, "1 failed, 4 passed in 0.1s") == (4, 1)
    assert targets.load_target("missing-target").declared is False


def test_non_python_target_drives_target_tests_and_hidden_checks(sh_target, tmp_path):
    sandbox = tmp_path / "sandbox"
    shutil.copytree(sh_target, sandbox)
    assert common._target_tests_pass(_ctx(sandbox)) is True
    (sandbox / "value.txt").write_text("broken\n", encoding="utf-8")
    assert common._target_tests_pass(_ctx(sandbox)) is False
    assert common._target_tests_pass(_ctx(tmp_path / "nowhere")) is None

    fx = tmp_path / "fx"
    (fx / "checks").mkdir(parents=True)
    (fx / "checks" / "check.sh").write_text('test "$(cat value.txt)" = ok\n', encoding="utf-8")
    ctx = _ctx(sandbox, fx, {"hidden_tests": "checks/check.sh"})
    res = outcome.hidden_tests_scorer(ctx)
    assert res["outcome.hidden_tests_pass"] is False
    assert res["outcome.hidden_tests_passed"] is None and res["outcome.hidden_tests_failed"] is None  # counts absent
    (sandbox / "value.txt").write_text("ok\n", encoding="utf-8")
    assert outcome.hidden_tests_scorer(ctx)["outcome.hidden_tests_pass"] is True
    assert not list(sandbox.rglob("hidden_check.sh"))  # checks run in a scratch copy only

    (fx / "mutants").mkdir()
    (fx / "mutants" / "value.txt").write_text("mutated\n", encoding="utf-8")
    mutants = {"mutants": [{"replace": "value.txt", "with": "mutants/value.txt", "reference_test": "x"}]}
    assert outcome.mutant_killed_scorer(_ctx(sandbox, fx, mutants)) == {"outcome.mutant_killed": True}
    (sandbox / "run_tests.sh").write_text("true\n", encoding="utf-8")  # tests that notice nothing
    assert outcome.mutant_killed_scorer(_ctx(sandbox, fx, mutants)) == {"outcome.mutant_killed": False}


def test_sandbox_config_and_diff_use_the_target_descriptor(sh_target, tmp_path, monkeypatch):
    from evals.harness import configs, execute, sandbox

    monkeypatch.setattr(configs, "REPO_ROOT", sh_target.parents[1] / "repo")  # descriptor lives under <repo>/evals
    desc_dir = sh_target.parents[1] / "repo" / "evals" / "targets"
    shutil.copytree(sh_target.parent, desc_dir)
    cfg = sandbox.generate_config(Configuration(name="x"), tmp_path, target="shproj")["common"]
    assert (cfg["language"], cfg["test_command"], cfg["build_check_command"]) == ("shell", "sh run_tests.sh",
                                                                                 "sh -n run_tests.sh")
    diff = ("diff --git a/a.sh b/a.sh\n+x\ndiff --git a/out.tmp b/out.tmp\nnew file mode 100644\n+y\n")
    assert "out.tmp" not in execute.clean_diff(diff, targets.load_target("shproj").ignore)
    assert "out.tmp" in execute.clean_diff(diff)  # nothing is dropped unless the target says so
