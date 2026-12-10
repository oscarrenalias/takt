"""Fixture and suite loading with validation for the eval harness.

``load_fixture`` parses a ``fixture.yaml`` and validates it eagerly, raising
``FixtureError`` with a message that names the fixture and the offending key or
file. Directories starting with ``_`` (e.g. ``_shared``) are never suites or
fixtures.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from agent_takt.documents.adr_type import ADR_ID_RE
from agent_takt.documents.frontmatter import FrontmatterError, read_frontmatter_file
from agent_takt.documents.spec_type import SPEC_ID_RE
from agent_takt.models import AGENT_TYPES

from evals.harness import extensions
from evals.harness import metrics as metrics_mod
from evals.harness.models import Fixture
from evals.harness.scorers import known_scorers

EVALS_DIR = Path(__file__).resolve().parent.parent
SUITES_DIR = EVALS_DIR / "suites"
TARGETS_DIR = EVALS_DIR / "targets"
FIXTURE_FILE = "fixture.yaml"

REQUIRED_KEYS: tuple[str, ...] = ("name", "target", "beads")
SPEC_FOLDERS: dict[str, str] = {"draft": "drafts", "planned": "planned", "done": "done"}
DEFAULT_SPEC_FOLDER = "planned"
_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class FixtureError(ValueError):
    """Raised when a fixture or suite is invalid."""


def _skip(name: str) -> bool:
    return name.startswith("_") or name.startswith(".")


def list_suites(suites_dir: Path | None = None) -> list[str]:
    root = Path(suites_dir) if suites_dir is not None else SUITES_DIR
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not _skip(p.name))


def list_fixtures(suite: str, suites_dir: Path | None = None) -> list[Path]:
    """Fixture directories (containing fixture.yaml) of a suite, sorted by name."""
    root = Path(suites_dir) if suites_dir is not None else SUITES_DIR
    suite_dir = root / suite
    if _skip(suite) or not suite_dir.is_dir():
        raise FixtureError(f"unknown suite {suite!r}; known suites: {', '.join(list_suites(root)) or '(none)'}")
    return sorted(
        p for p in suite_dir.iterdir() if p.is_dir() and not _skip(p.name) and (p / FIXTURE_FILE).is_file()
    )


def load_suite(name: str, suites_dir: Path | None = None) -> list[Fixture]:
    return [load_fixture(p) for p in list_fixtures(name, suites_dir)]


def feature_tree_beads(fixture: Fixture) -> list[tuple[dict[str, Any], bool]]:
    """Beads of the fixture's feature tree as ``(bead, is_seed)``.

    Seed beads come first, then run beads, each in file order. The first entry
    is the feature root.
    """
    out: list[tuple[dict[str, Any], bool]] = [(b, True) for b in fixture.seed.get("beads") or []]
    out.extend((b, False) for b in fixture.beads)
    return out


def feature_root_alias(fixture: Fixture) -> str:
    tree = feature_tree_beads(fixture)
    if not tree:
        raise FixtureError(f"fixture {fixture.name!r}: has no beads")
    return str(tree[0][0]["alias"])


def load_fixture(path: str | Path) -> Fixture:
    """Load and validate a fixture directory or its ``fixture.yaml``."""
    p = Path(path)
    fixture_file = p if p.is_file() else p / FIXTURE_FILE
    fixture_dir = fixture_file.parent
    label = fixture_dir.name
    if not fixture_file.is_file():
        raise FixtureError(f"fixture {label!r}: {FIXTURE_FILE} not found at {fixture_file}")
    try:
        data = yaml.safe_load(fixture_file.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise FixtureError(f"fixture {label!r}: invalid YAML in {fixture_file}: {exc}") from exc
    if not isinstance(data, dict):
        raise FixtureError(f"fixture {label!r}: {FIXTURE_FILE} must be a YAML mapping")

    name = data.get("name")
    if isinstance(name, str) and name.strip():
        label = name
    for key in REQUIRED_KEYS:
        if data.get(key) in (None, "", []):
            raise FixtureError(f"fixture {label!r}: missing required key '{key}'")

    def fail(msg: str) -> FixtureError:
        return FixtureError(f"fixture {label!r}: {msg}")

    if not isinstance(name, str):
        raise fail("key 'name' must be a string")
    if not isinstance(data["target"], str):
        raise fail("key 'target' must be a string")
    if not isinstance(data["beads"], list):
        raise fail("key 'beads' must be a list")

    target = data["target"]
    if not (TARGETS_DIR / target).is_dir():
        raise fail(f"key 'target': directory evals/targets/{target} does not exist")

    _load_suite_modules(fixture_dir.parent)
    seed = data.get("seed") or {}
    checks = data.get("checks") or {}
    planted = data.get("planted") or {}
    shows = data.get("shows") or {}
    for key, val in (("seed", seed), ("checks", checks), ("planted", planted), ("shows", shows)):
        if not isinstance(val, dict):
            raise fail(f"key '{key}' must be a mapping")
    if shows:
        if not isinstance(shows.get("text"), str) or not shows["text"].strip():
            raise fail("key 'shows.text' must be a non-empty string")
        if "source" in shows and not isinstance(shows["source"], str):
            raise fail("key 'shows.source' must be a string")
        unknown_shows = sorted(set(shows) - {"text", "source"})
        if unknown_shows:
            raise fail(f"key 'shows': unknown keys {', '.join(unknown_shows)}; allowed: text, source")
    kind = data.get("kind") or ""
    if not isinstance(kind, str):
        raise fail("key 'kind' must be a string")
    primary = data.get("primary")
    if primary is not None and not isinstance(primary, str):
        raise fail("key 'primary' must be a metric name")
    scorers = data.get("scorers") or []
    if not isinstance(scorers, list) or not all(isinstance(s, str) for s in scorers):
        raise fail("key 'scorers' must be a list of scorer names")
    followups = data.get("followups", False)
    if not isinstance(followups, bool):
        raise fail("key 'followups' must be a boolean")

    def need_file(base: Path, rel: Any, key: str) -> Path:
        if not isinstance(rel, str) or not rel:
            raise fail(f"key '{key}' must be a non-empty relative path")
        f = base / rel
        if not f.is_file():
            raise fail(f"key '{key}': file not found: {rel} (expected under {base})")
        return f

    # seed files
    for key in ("patch", "branch_patch"):
        if seed.get(key):
            need_file(fixture_dir, seed[key], f"seed.{key}")
    if seed.get("memory_distractors"):
        need_file(SUITES_DIR, seed["memory_distractors"], "seed.memory_distractors")
    memory = seed.get("memory") or []
    if not isinstance(memory, list):
        raise fail("key 'seed.memory' must be a list")
    for i, entry in enumerate(memory):
        if not isinstance(entry, dict) or not entry.get("namespace") or not entry.get("text"):
            raise fail(f"key 'seed.memory[{i}]' needs 'namespace' and 'text'")

    # seeded documents
    specs = seed.get("specs") or []
    adrs = seed.get("adrs") or []
    if not isinstance(specs, list) or not isinstance(adrs, list):
        raise fail("keys 'seed.specs' and 'seed.adrs' must be lists")
    for i, entry in enumerate(specs):
        key = f"seed.specs[{i}]"
        if not isinstance(entry, dict):
            raise fail(f"key '{key}' must be a mapping with 'path'")
        f = need_file(fixture_dir, entry.get("path"), f"{key}.path")
        folder = entry.get("folder") or DEFAULT_SPEC_FOLDER
        if folder not in SPEC_FOLDERS.values():
            raise fail(f"key '{key}.folder': {folder!r} is not one of {', '.join(SPEC_FOLDERS.values())}")
        fm = _frontmatter(f, label, entry["path"])
        sid = fm.get("id")
        if not isinstance(sid, str) or not SPEC_ID_RE.match(sid):
            raise fail(f"seeded spec {entry['path']}: frontmatter 'id' must match spec-<8hex>, got {sid!r}")
        if not fm.get("name"):
            raise fail(f"seeded spec {entry['path']}: frontmatter is missing 'name'")
        expected = {v: k for k, v in SPEC_FOLDERS.items()}[folder]
        if fm.get("status") != expected:
            raise fail(
                f"seeded spec {entry['path']}: frontmatter 'status' must be {expected!r} "
                f"for folder {folder!r}, got {fm.get('status')!r}"
            )
    for i, entry in enumerate(adrs):
        key = f"seed.adrs[{i}]"
        rel = entry.get("path") if isinstance(entry, dict) else entry
        f = need_file(fixture_dir, rel, f"{key}.path" if isinstance(entry, dict) else key)
        fm = _frontmatter(f, label, str(rel))
        aid = fm.get("id")
        if not isinstance(aid, str) or not ADR_ID_RE.match(aid):
            raise fail(f"seeded ADR {rel}: frontmatter 'id' must match ADR-<8hex>, got {aid!r}")
        if fm.get("status") != "approved":
            raise fail(f"seeded ADR {rel}: frontmatter 'status' must be 'approved', got {fm.get('status')!r}")

    # beads
    seed_beads = seed.get("beads") or []
    if not isinstance(seed_beads, list):
        raise fail("key 'seed.beads' must be a list")
    seen: set[str] = set()
    for group, beads in (("seed.beads", seed_beads), ("beads", data["beads"])):
        for i, bead in enumerate(beads):
            key = f"{group}[{i}]"
            if not isinstance(bead, dict):
                raise fail(f"key '{key}' must be a mapping")
            alias = bead.get("alias")
            if not isinstance(alias, str) or not _ALIAS_RE.match(alias):
                raise fail(f"key '{key}.alias' is missing or invalid: {alias!r}")
            if alias in seen:
                raise fail(f"key '{key}.alias': duplicate alias {alias!r}")
            agent = bead.get("agent")
            if not agent or not bead.get("title"):
                raise fail(f"key '{key}' (alias {alias!r}) needs 'agent' and 'title'")
            if agent not in AGENT_TYPES:
                raise fail(f"key '{key}.agent': unknown agent type {agent!r}")
            btype = bead.get("type") or "task"
            if (agent == "defect") != (btype == "defect"):
                raise fail(
                    f"key '{key}' (alias {alias!r}): agent 'defect' and type 'defect' must be used together "
                    f"(agent={agent!r}, type={btype!r})"
                )
            deps = bead.get("dependencies") or []
            if not isinstance(deps, list):
                raise fail(f"key '{key}.dependencies' must be a list of aliases")
            for dep in deps:
                if dep not in seen:
                    raise fail(
                        f"key '{key}.dependencies': {dep!r} is not a seed bead or an earlier bead alias"
                    )
            seen.add(alias)

    # keys owned by scorer modules (e.g. ``checks``) are validated by their validators
    for validate in extensions.fixture_validators():
        validate(data, fixture_dir, TARGETS_DIR / target, fail)

    # scorers
    known = set(known_scorers())
    for s in scorers:
        if s not in known:
            raise fail(f"key 'scorers': unknown scorer {s!r}; known scorers: {', '.join(sorted(known))}")

    return Fixture(
        name=name,
        description=str(data.get("description") or ""),
        target=target,
        seed=dict(seed),
        beads=list(data["beads"]),
        followups=followups,
        checks=dict(checks),
        planted=dict(planted),
        scorers=list(scorers),
        path=fixture_dir,
        kind=kind,
        primary=primary,
        shows={"text": str(shows["text"]).strip(), "source": str(shows.get("source") or "").strip()} if shows else {},
    )


def _frontmatter(f: Path, label: str, rel: str) -> dict[str, Any]:
    try:
        fm, _ = read_frontmatter_file(f)
    except FrontmatterError as exc:
        raise FixtureError(f"fixture {label!r}: seeded document {rel}: invalid frontmatter: {exc}") from exc
    if not fm:
        raise FixtureError(f"fixture {label!r}: seeded document {rel}: no frontmatter found")
    return fm


# ---------------------------------------------------------------------------
# Suite descriptor: suite.yaml (presentation declared by the suite)
# ---------------------------------------------------------------------------

SUITE_FILE = "suite.yaml"
DEFAULT_HEADLINE_METRICS: tuple[str, ...] = ("common.bead_done", "common.cost_usd", "common.turns")
FALLBACK_OUTCOME = "common.bead_done"
# Run-detail sections the report core renders itself; scorer modules add more.
CORE_SECTIONS: tuple[str, ...] = (
    "agent_report", "result_line", "actions", "checks", "changes", "prompt", "artifacts",
)
DEFAULT_PANEL_SECTIONS: tuple[str, ...] = CORE_SECTIONS
SUITE_KEYS: tuple[str, ...] = (
    "title", "question", "headline_metrics", "primary_outcome", "badges", "panel_sections", "explainer",
    "control", "scorer_modules",
)
CONTROL_KEYS: tuple[str, ...] = ("label", "excluded_metrics", "description")
CONTROL_KIND = "control"


class SuiteError(FixtureError):
    """Raised when a suite.yaml declares something invalid (unknown metric or section, wrong type)."""


@dataclass(frozen=True)
class ControlSpec:
    """Suite-declared control behaviour: which fixtures, which metrics, and the wording."""

    label: str = "control"
    excluded_metrics: tuple[str, ...] = ()
    description: str = ""


@dataclass(frozen=True)
class SuiteDescriptor:
    """Everything a suite declares about its presentation (see evals/README.md, ``suite.yaml``)."""

    name: str
    title: str
    question: str
    headline_metrics: tuple[str, ...]
    primary_outcome: tuple[str, ...] = ()
    badges: tuple[str, ...] = ()
    panel_sections: tuple[str, ...] = DEFAULT_PANEL_SECTIONS
    explainer: tuple[str, ...] = ()
    control: ControlSpec | None = None
    scorer_modules: tuple[str, ...] = ()


def default_suite_descriptor(name: str) -> SuiteDescriptor:
    return SuiteDescriptor(
        name=name,
        title=name,
        question=f"How do the configurations compare on the {name} suite?",
        headline_metrics=DEFAULT_HEADLINE_METRICS,
    )


_MODULES: dict[Path, Any] = {}


def _import_scorer_module(entry: str, base: Path) -> None:
    """Import a suite's scorer module: a ``.py`` path relative to the suite directory, or a dotted name."""
    if entry.endswith(".py"):
        path = (base / entry).resolve()
        if path in _MODULES:
            return
        if not path.is_file():
            raise SuiteError(f"suite {base.name!r}: scorer module not found: {entry}")
        name = f"evals_suite_{re.sub(r'[^A-Za-z0-9_]', '_', base.name)}_{path.stem}"
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise SuiteError(f"suite {base.name!r}: cannot import scorer module {entry}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        _MODULES[path] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            _MODULES.pop(path, None)
            raise
        return
    importlib.import_module(entry)


def _suite_yaml(suite_dir: Path) -> Any:
    try:
        return yaml.safe_load((suite_dir / SUITE_FILE).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None


def _load_suite_modules(suite_dir: Path) -> None:
    """Import the scorer modules a suite's suite.yaml lists (so its metrics, sections and scorers exist)."""
    data = _suite_yaml(suite_dir)
    raw = data.get("scorer_modules") if isinstance(data, dict) else None
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, str) and entry.strip():
            _import_scorer_module(entry.strip(), suite_dir)


def _str_tuple(data: dict[str, Any], key: str, fail: Any) -> tuple[str, ...]:
    raw = data.get(key)
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
        raise fail(f"key '{key}' must be a list of non-empty strings")
    return tuple(x.strip() for x in raw)


def _known_metrics(names: tuple[str, ...], key: str, fail: Any, bool_only: bool = False) -> tuple[str, ...]:
    known = set(metrics_mod.known())
    for n in names:
        if n not in known:
            raise fail(f"key '{key}': unknown metric {n!r}; known metrics: {', '.join(sorted(known))}")
        if bool_only and metrics_mod.kind(n) != "bool":
            raise fail(f"key '{key}': metric {n!r} is not a boolean metric")
    return names


def parse_suite_descriptor(name: str, data: dict[str, Any], suite_dir: Path | None = None) -> SuiteDescriptor:
    """Validate a parsed suite.yaml mapping into a descriptor; invalid declarations raise ``SuiteError``."""
    default = default_suite_descriptor(name)

    def fail(msg: str) -> SuiteError:
        return SuiteError(f"suite {name!r}: {msg}")

    unknown = sorted(set(data) - set(SUITE_KEYS))
    if unknown:
        raise fail(f"unknown keys {', '.join(unknown)}; allowed keys: {', '.join(SUITE_KEYS)}")
    modules = _str_tuple(data, "scorer_modules", fail)
    if suite_dir is not None:
        for entry in modules:
            _import_scorer_module(entry, suite_dir)
    for key in ("title", "question"):
        if data.get(key) is not None and not isinstance(data[key], str):
            raise fail(f"key '{key}' must be a string")
    headline = _known_metrics(_str_tuple(data, "headline_metrics", fail), "headline_metrics", fail)
    outcome = _known_metrics(_str_tuple(data, "primary_outcome", fail), "primary_outcome", fail, bool_only=True)
    badges = _known_metrics(_str_tuple(data, "badges", fail), "badges", fail, bool_only=True)
    sections = _str_tuple(data, "panel_sections", fail) or DEFAULT_PANEL_SECTIONS
    valid_sections = set(CORE_SECTIONS) | set(extensions.known_sections())
    for sec in sections:
        if sec not in valid_sections:
            raise fail(f"key 'panel_sections': unknown section {sec!r}; known sections: "
                       f"{', '.join(sorted(valid_sections))}")
    raw_explainer = data.get("explainer")
    if raw_explainer is None:
        explainer: tuple[str, ...] = ()
    elif isinstance(raw_explainer, str):
        explainer = tuple(p.strip() for p in re.split(r"\n\s*\n", raw_explainer) if p.strip())
    elif isinstance(raw_explainer, list) and all(isinstance(x, str) for x in raw_explainer):
        explainer = tuple(x.strip() for x in raw_explainer if x.strip())
    else:
        raise fail("key 'explainer' must be a string or a list of strings")
    control = None
    raw_control = data.get("control")
    if raw_control is not None:
        if not isinstance(raw_control, dict):
            raise fail("key 'control' must be a mapping")
        bad = sorted(set(raw_control) - set(CONTROL_KEYS))
        if bad:
            raise fail(f"key 'control': unknown keys {', '.join(bad)}; allowed: {', '.join(CONTROL_KEYS)}")
        for k in ("label", "description"):
            if raw_control.get(k) is not None and not isinstance(raw_control[k], str):
                raise fail(f"key 'control.{k}' must be a string")
        excluded = _known_metrics(_str_tuple(raw_control, "excluded_metrics", fail), "control.excluded_metrics", fail)
        control = ControlSpec(label=str(raw_control.get("label") or CONTROL_KIND).strip(), excluded_metrics=excluded,
                              description=str(raw_control.get("description") or "").strip())
    return SuiteDescriptor(
        name=name,
        title=str(data.get("title") or default.title),
        question=str(data.get("question") or default.question),
        headline_metrics=headline or default.headline_metrics,
        primary_outcome=outcome,
        badges=badges,
        panel_sections=tuple(sections),
        explainer=explainer,
        control=control,
        scorer_modules=modules,
    )


def load_suite_descriptor(name: str, suites_dir: Path | None = None) -> SuiteDescriptor:
    """Load and validate ``<suites>/<name>/suite.yaml``.

    A missing file, unreadable YAML or a non-mapping yields defaults. A mapping
    that declares an unknown key, metric or section raises ``SuiteError``.
    """
    root = Path(suites_dir) if suites_dir is not None else SUITES_DIR
    suite_dir = root / name
    data = _suite_yaml(suite_dir)
    if not isinstance(data, dict):
        return default_suite_descriptor(name)
    return parse_suite_descriptor(name, data, suite_dir)


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def primary_metric(observed: Any, primary: str | None = None, order: tuple[str, ...] | list[str] = ()) -> str:
    """Name of the boolean metric that defines a run's primary outcome.

    ``primary`` (from fixture.yaml) wins when observed as a boolean. Otherwise
    the first metric of ``order`` (the suite's ``primary_outcome`` list) that
    was observed, else ``common.bead_done``. ``observed`` is a metrics mapping
    or a set of metric names; for a mapping only non-null booleans count.
    """
    if isinstance(observed, dict):
        usable = {k for k, v in observed.items() if _is_bool(v)}
    else:
        usable = set(observed or ())
    if primary and primary in usable:
        return primary
    for m in order or ():
        if m in usable:
            return m
    return FALLBACK_OUTCOME


def primary_outcome(metrics: dict[str, Any], primary: str | None = None,
                    order: tuple[str, ...] | list[str] = ()) -> bool | None:
    """True/False for the run's primary outcome, or None when it was not measured.

    Metrics declared ``inverted`` in the registry (False is the good outcome) are flipped.
    """
    name = primary_metric(metrics, primary, order)
    value = metrics.get(name)
    if not _is_bool(value):
        return None
    return (not value) if metrics_mod.is_inverted(name) else value


def fixture_shows(fixture: Fixture) -> dict[str, str] | None:
    """``{"text", "source"}`` from the fixture's ``shows:`` key, or None when it declares none."""
    shows = fixture.shows or {}
    if not shows.get("text"):
        return None
    return {"text": str(shows["text"]), "source": str(shows.get("source") or "")}


def fixture_title(fixture: Fixture) -> str:
    """Title of the fixture's first run bead, falling back to the fixture name."""
    for bead in fixture.beads:
        if isinstance(bead, dict) and bead.get("title"):
            return str(bead["title"])
    return fixture.name


def is_control(fixture: Fixture) -> bool:
    """Fixtures marked ``kind: control`` (a suite's ``control`` block says what that means)."""
    return fixture.kind == CONTROL_KIND
