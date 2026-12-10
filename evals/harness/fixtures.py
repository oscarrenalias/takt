"""Fixture and suite loading with validation for the eval harness.

``load_fixture`` parses a ``fixture.yaml`` and validates it eagerly, raising
``FixtureError`` with a message that names the fixture and the offending key or
file. Directories starting with ``_`` (e.g. ``_shared``) are never suites or
fixtures.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from agent_takt.documents.adr_type import ADR_ID_RE
from agent_takt.documents.frontmatter import FrontmatterError, read_frontmatter_file
from agent_takt.documents.spec_type import SPEC_ID_RE
from agent_takt.models import AGENT_TYPES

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

    seed = data.get("seed") or {}
    checks = data.get("checks") or {}
    planted = data.get("planted") or {}
    for key, val in (("seed", seed), ("checks", checks), ("planted", planted)):
        if not isinstance(val, dict):
            raise fail(f"key '{key}' must be a mapping")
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
            raise fail(f"key '{key}': file not found: {rel} (looked in {base})")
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

    # checks
    if checks.get("hidden_tests"):
        need_file(fixture_dir, checks["hidden_tests"], "checks.hidden_tests")
    mutants = checks.get("mutants") or []
    if not isinstance(mutants, list):
        raise fail("key 'checks.mutants' must be a list")
    for i, m in enumerate(mutants):
        key = f"checks.mutants[{i}]"
        if not isinstance(m, dict):
            raise fail(f"key '{key}' must be a mapping")
        for sub in ("replace", "with", "reference_test"):
            if not m.get(sub):
                raise fail(f"key '{key}.{sub}' is required")
        need_file(TARGETS_DIR / target, m["replace"], f"{key}.replace")
        need_file(fixture_dir, m["with"], f"{key}.with")
        need_file(fixture_dir, m["reference_test"], f"{key}.reference_test")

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
# Suite descriptor, primary outcome and planted-fact helpers (used by reports)
# ---------------------------------------------------------------------------

SUITE_FILE = "suite.yaml"
DEFAULT_HEADLINE_METRICS: tuple[str, ...] = (
    "outcome.hidden_tests_pass", "common.bead_done", "common.cost_usd", "common.turns",
)


@dataclass(frozen=True)
class SuiteDescriptor:
    """Plain-language description of a suite: title, question and headline metrics."""

    name: str
    title: str
    question: str
    headline_metrics: tuple[str, ...]


def default_suite_descriptor(name: str) -> SuiteDescriptor:
    return SuiteDescriptor(
        name=name,
        title=name,
        question=f"How do the configurations compare on the {name} suite?",
        headline_metrics=DEFAULT_HEADLINE_METRICS,
    )


def load_suite_descriptor(name: str, suites_dir: Path | None = None) -> SuiteDescriptor:
    """Load ``<suites>/<name>/suite.yaml``; a missing or invalid file yields defaults."""
    default = default_suite_descriptor(name)
    root = Path(suites_dir) if suites_dir is not None else SUITES_DIR
    path = root / name / SUITE_FILE
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return default
    if not isinstance(data, dict):
        return default
    raw = data.get("headline_metrics")
    metrics = tuple(str(m) for m in raw if isinstance(m, str)) if isinstance(raw, list) else ()
    return SuiteDescriptor(
        name=name,
        title=str(data.get("title") or default.title),
        question=str(data.get("question") or default.question),
        headline_metrics=metrics or default.headline_metrics,
    )


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def primary_metric(observed: Any, primary: str | None = None) -> str:
    """Name of the boolean metric that defines a run's primary outcome.

    ``primary`` (from fixture.yaml) wins when observed as a boolean. Otherwise
    the default rule applies: hidden tests pass, else mutant killed, else
    review flagged the planted bug, else no review false alarm (clean
    fixtures), else the bead finished. ``observed`` is a metrics mapping or a
    set of metric names; for a mapping only non-null booleans count.
    """
    if isinstance(observed, dict):
        usable = {k for k, v in observed.items() if _is_bool(v)}
    else:
        usable = set(observed or ())
    if primary and primary in usable:
        return primary
    for m in ("outcome.hidden_tests_pass", "outcome.mutant_killed", "review.flagged_planted",
              "review.false_alarm", "common.bead_done"):
        if m in usable:
            return m
    return "common.bead_done"


def primary_outcome(metrics: dict[str, Any], primary: str | None = None) -> bool | None:
    """True/False for the run's primary outcome, or None when it was not measured.

    ``review.false_alarm`` is inverted: no false alarm is a pass.
    """
    name = primary_metric(metrics, primary)
    value = metrics.get(name)
    if not _is_bool(value):
        return None
    return (not value) if name == "review.false_alarm" else value


def planted_fact(fixture: Fixture) -> dict[str, str] | None:
    """``{"text", "source"}`` describing the fixture's planted fact, or None for controls.

    ``source`` is ``memory``, ``ADR`` or ``spec``.
    """
    planted = fixture.planted or {}

    def strs(key: str) -> list[str]:
        v = planted.get(key) or []
        return [str(x) for x in ([v] if isinstance(v, str) else v) if str(x)]

    markers = strs("memory_markers")
    write_markers = strs("write_markers")
    doc_ids = strs("doc_ids")
    if not (markers or write_markers or doc_ids):
        return None
    seed = fixture.seed or {}
    if doc_ids:
        source = "ADR" if doc_ids[0].upper().startswith("ADR-") else "spec"
        folder = fixture.path
        entries = [e.get("path") if isinstance(e, dict) else e
                   for e in (seed.get("adrs") if source == "ADR" else seed.get("specs")) or []]
        for rel in entries:
            try:
                fm, _body = read_frontmatter_file(Path(folder) / str(rel))
            except Exception:  # noqa: BLE001 - descriptive text only
                continue
            name = (fm or {}).get("name") or (fm or {}).get("title")
            if name:
                return {"text": str(name), "source": source}
        return {"text": ", ".join(markers) or ", ".join(doc_ids), "source": source}
    if markers:
        needles = [m.lower() for m in markers]
        for entry in seed.get("memory") or []:
            text = str(entry.get("text") or "") if isinstance(entry, dict) else ""
            if any(n in text.lower() for n in needles):
                return {"text": " ".join(text.split()), "source": "memory"}
        return {"text": ", ".join(markers), "source": "memory"}
    return {"text": f"Record a note about {', '.join(write_markers)}", "source": "memory"}


def fixture_title(fixture: Fixture) -> str:
    """Title of the fixture's first run bead, falling back to the fixture name."""
    for bead in fixture.beads:
        if isinstance(bead, dict) and bead.get("title"):
            return str(bead["title"])
    return fixture.name


def is_control(fixture: Fixture) -> bool:
    """Controls are fixtures marked ``kind: control`` (no planted fact to find)."""
    return fixture.kind == "control"
