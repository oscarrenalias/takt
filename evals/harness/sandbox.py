"""Sandbox environment scrubbing, isolation guard and config generation."""

from __future__ import annotations

import copy
import dataclasses
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

import yaml

from agent_takt import memory as takt_memory
from agent_takt.config import default_config, load_config
from agent_takt.documents import index as doc_index
from agent_takt.paths import main_checkout_root

from . import takt_adapter
from .configs import REPO_ROOT, build_effective_templates, load_target_descriptor
from .fixtures import SUITES_DIR, TARGETS_DIR, feature_root_alias
from .models import Configuration, Fixture, RunSpec

REMOVED_ENV_VARS: tuple[str, ...] = (
    "AGENT_MEMORY_DB",
    "AGENT_TAKT_RUNNER",
    "ORCHESTRATOR_RUNNER",
    "TAKT_CMD",
    "VIRTUAL_ENV",
    "UV_PROJECT_ENVIRONMENT",
)
REMOVED_ENV_PREFIXES: tuple[str, ...] = ("TAKT_", "AGENT_TAKT_")
EVAL_TEST_COMMAND = "python -m pytest -q"


class IsolationError(RuntimeError):
    """Raised when a sandbox is not isolated from the repository under test."""


@dataclass
class Sandbox:
    root: Path
    base_sha: str = ""
    memory_db: Path = field(default_factory=Path)
    templates_dir: Path = field(default_factory=Path)
    env: dict[str, str] = field(default_factory=dict)
    root_id: str = ""
    bead_ids: dict[str, str] = field(default_factory=dict)  # fixture alias -> bead id
    services: Any = None  # (storage, scheduler, planner) from takt_adapter.build_services
    memory_cache_dir: Path | None = None


def venv_bin(repo_root: Path) -> Path:
    return Path(repo_root) / ".venv" / "bin"


def scrubbed_env(base_env: Mapping[str, str], sandbox_db: Path, repo_root: Path) -> dict[str, str]:
    """Copy *base_env* without takt/venv variables and pointed at the sandbox DB."""
    env = {
        k: v
        for k, v in base_env.items()
        if k not in REMOVED_ENV_VARS and not k.startswith(REMOVED_ENV_PREFIXES)
    }
    env["AGENT_MEMORY_DB"] = str(sandbox_db)
    bin_dir = str(venv_bin(repo_root))
    existing = env.get("PATH", "")
    env["PATH"] = bin_dir + os.pathsep + existing if existing else bin_dir
    return env


def apply_env(env: Mapping[str, str]) -> None:
    """Make ``os.environ`` equal to *env* (for the executor process)."""
    for key in list(os.environ):
        if key not in env:
            del os.environ[key]
    os.environ.update(env)


def _is_under(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def assert_isolated(sandbox: Sandbox, repo_root: Path | None = None) -> None:
    """Raise IsolationError unless the sandbox is separate from the repository."""
    if repo_root is None:
        repo_root = Path(__file__).resolve().parents[2]
    repo = Path(repo_root).resolve()
    root = Path(sandbox.root).resolve()
    if _is_under(root, repo):
        raise IsolationError(f"sandbox root {root} is under repository root {repo}")
    anchored = main_checkout_root(root).resolve()
    if anchored != root:
        raise IsolationError(f"main_checkout_root({root}) resolves to {anchored}, expected {root}")
    db = Path(sandbox.memory_db).resolve()
    if not _is_under(db, root):
        raise IsolationError(f"memory DB {db} is outside sandbox {root}")


def _deep_merge(base: dict[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    for key, value in overrides.items():
        if isinstance(value, Mapping) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)
    return base


def generate_config(
    configuration: Configuration,
    templates_dir: Path,
    memory_cache_dir: Path | str | None = None,
    repo_root: Path | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    """Build the sandbox ``.takt/config.yaml`` content as a dict.

    Models a configuration does not set fall back to the repo's resolved
    ``model_default`` / ``model_by_agent`` (spec change 2), so the agents run on
    the same models the fingerprint and ``RunResult.models`` report.
    """
    runner = configuration.runner
    defaults = default_config()
    backend = dataclasses.asdict(defaults.backend(runner))
    root = repo_root or REPO_ROOT
    try:
        repo_backend = load_config(root).backend(runner)
    except Exception:
        repo_backend = defaults.backend(runner)
    backend["model_default"] = configuration.model_default or repo_backend.model_default
    by_agent = dict(repo_backend.model_by_agent or {})
    by_agent.update(configuration.model_by_agent)
    backend["model_by_agent"] = by_agent

    if memory_cache_dir is None:
        memory_cache_dir = Path.home() / ".cache" / "agent-takt" / "models"

    config: dict[str, Any] = {
        "common": {
            "default_runner": runner,
            "templates_dir": str(Path(templates_dir).resolve()),
            "commit_bead_state": False,
            "capture_traces": True,
            "test_command": EVAL_TEST_COMMAND,
            "memory_cache_dir": str(memory_cache_dir),
            "scheduler": {
                "max_corrective_attempts": 0,
                "max_transient_retries": 0,
            },
        },
        runner: backend,
    }
    descriptor = load_target_descriptor(target)
    common = config["common"]
    if descriptor.get("test_command"):
        common["test_command"] = descriptor["test_command"]
    for key in ("language", "build_check_command"):
        if descriptor.get(key):
            common[key] = descriptor[key]
    _deep_merge(config, configuration.config_overrides or {})
    return config


def write_config(
    sandbox_root: Path,
    configuration: Configuration,
    templates_dir: Path,
    memory_cache_dir: Path | str | None = None,
    repo_root: Path | None = None,
    target: str | None = None,
) -> Path:
    """Write ``<sandbox_root>/.takt/config.yaml`` and return its path."""
    path = Path(sandbox_root) / ".takt" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = generate_config(configuration, templates_dir, memory_cache_dir, repo_root, target)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Sandbox construction
# ---------------------------------------------------------------------------

SANDBOX_PREFIX = "takt-eval-"
MEMORY_SOURCE = "eval-seed"
_COPY_IGNORE = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", ".git", ".venv")


class MemorySeeder(Protocol):
    """Hook for everything that needs the embedding model.

    Tests inject a fake so no model is downloaded.
    """

    def seed_memory(
        self, db_path: Path, entries: list[dict[str, str]], model_cache_dir: Path | None
    ) -> None: ...

    def rebuild_index(self, root: Path, db_path: Path) -> None: ...


class DefaultSeeder:
    """Seeds through ``agent_takt.memory`` / ``agent_takt.documents`` public functions."""

    def seed_memory(
        self, db_path: Path, entries: list[dict[str, str]], model_cache_dir: Path | None
    ) -> None:
        takt_memory.init_db(db_path, model_cache_dir=model_cache_dir)
        for entry in entries:
            takt_memory.add_entry(db_path, entry["text"], namespace=entry["namespace"], source=MEMORY_SOURCE)

    def rebuild_index(self, root: Path, db_path: Path) -> None:
        doc_index.configure_embedding_cache(root)
        doc_index.ensure_index_schema(db_path)
        doc_index.sync_index(root, db_path)


def operator_memory_cache_dir(repo_root: Path | None = None) -> Path | None:
    """The operator's configured embedding cache dir, or None for takt's default."""
    try:
        value = load_config(repo_root or REPO_ROOT).common.memory_cache_dir
    except Exception:
        return None
    return Path(value).expanduser() if value else None


def _substitute_root(text: str, root_id: str) -> str:
    return text.replace("{root}", root_id)


def _load_distractors(fixture: Fixture) -> list[dict[str, str]]:
    rel = (fixture.seed or {}).get("memory_distractors")
    if not rel:
        return []
    data = yaml.safe_load((SUITES_DIR / rel).read_text(encoding="utf-8")) or []
    if isinstance(data, Mapping):
        data = data.get("entries") or data.get("distractors") or []
    out: list[dict[str, str]] = []
    for item in data:
        if isinstance(item, str):
            out.append({"namespace": "global", "text": item})
        elif isinstance(item, Mapping) and item.get("text"):
            out.append({"namespace": str(item.get("namespace") or "global"), "text": str(item["text"])})
    return out


def memory_entries(fixture: Fixture, root_id: str) -> list[dict[str, str]]:
    """Fixture memory entries then distractors, with ``{root}`` substituted in namespaces."""
    entries = [
        {"namespace": _substitute_root(str(e["namespace"]), root_id), "text": str(e["text"])}
        for e in (fixture.seed or {}).get("memory") or []
    ]
    for d in _load_distractors(fixture):
        entries.append({"namespace": _substitute_root(d["namespace"], root_id), "text": d["text"]})
    return entries


def _write_seed_documents(root: Path, fixture: Fixture) -> None:
    assert fixture.path is not None
    seed = fixture.seed or {}
    for entry in seed.get("specs") or []:
        src = fixture.path / entry["path"]
        folder = entry.get("folder") or "planned"
        dest = root / "specs" / folder / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    for entry in seed.get("adrs") or []:
        rel = entry.get("path") if isinstance(entry, Mapping) else entry
        src = fixture.path / rel
        dest = root / "adr" / "approved" / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)


def assert_no_hidden_checks(root: Path, fixture: Fixture) -> None:
    """Raise IsolationError if any file from the fixture's ``checks/`` is in the sandbox."""
    if fixture.path is None:
        return
    checks_dir = fixture.path / "checks"
    if not checks_dir.is_dir():
        return
    hidden = {p.relative_to(checks_dir).as_posix(): p.read_bytes() for p in checks_dir.rglob("*") if p.is_file()}
    if not hidden:
        return
    by_name: dict[str, list[bytes]] = {}
    for rel, data in hidden.items():
        by_name.setdefault(Path(rel).name, []).append(data)
    for p in Path(root).rglob("*"):
        if p.is_file() and ".git" not in p.relative_to(root).parts and p.name in by_name:
            if p.read_bytes() in by_name[p.name]:
                raise IsolationError(f"hidden check file present in sandbox: {p}")


def build(
    run_spec: RunSpec,
    fixture: Fixture,
    configuration: Configuration,
    *,
    runner: Any = None,
    seeder: MemorySeeder | None = None,
    repo_root: Path | None = None,
) -> Sandbox:
    """Create the fresh sandbox project for one run (spec change 4, steps 1-6).

    ``runner`` replaces the backend runner (tests); ``seeder`` replaces the
    embedding-dependent memory seeding and index rebuild (tests).
    """
    repo = Path(repo_root) if repo_root is not None else REPO_ROOT
    seeder = seeder or DefaultSeeder()
    if fixture.path is None:
        raise ValueError(f"fixture {fixture.name!r} has no path")
    seed = fixture.seed or {}
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "-", str(run_spec.eval_id))[:40]
    root = Path(tempfile.mkdtemp(prefix=f"{SANDBOX_PREFIX}{safe_id}-")).resolve()
    sandbox = Sandbox(root=root)
    try:
        # 1-2. copy target, apply seed patch, write seeded documents, git init + commit.
        shutil.copytree(TARGETS_DIR / fixture.target, root, ignore=_COPY_IGNORE, dirs_exist_ok=True)
        if seed.get("patch"):
            takt_adapter.apply_seed_patch(root, fixture.path / seed["patch"])
        _write_seed_documents(root, fixture)
        sandbox.base_sha = takt_adapter.init_sandbox_repo(root)

        # 3. effective guardrails + config.
        sandbox.templates_dir = build_effective_templates(
            configuration, root / ".takt" / "eval-templates", repo
        )
        sandbox.memory_cache_dir = operator_memory_cache_dir(repo)
        write_config(root, configuration, sandbox.templates_dir, sandbox.memory_cache_dir, repo, fixture.target)
        sandbox.memory_db = root / ".takt" / "memory" / "memory.db"
        sandbox.env = scrubbed_env(os.environ, sandbox.memory_db, repo)

        # 4. beads (and branch patch) through the adapter.
        sandbox.services = takt_adapter.build_services(root, configuration.runner, runner)
        sandbox.bead_ids = takt_adapter.create_fixture_beads(sandbox.services, fixture)
        sandbox.root_id = sandbox.bead_ids[feature_root_alias(fixture)]
        if seed.get("branch_patch"):
            takt_adapter.apply_branch_patch(
                sandbox.services, sandbox.root_id, fixture.path / seed["branch_patch"]
            )

        # 5-6. memory.db and document index (sandbox DB only).
        sandbox.memory_db.parent.mkdir(parents=True, exist_ok=True)
        seeder.seed_memory(
            sandbox.memory_db, memory_entries(fixture, sandbox.root_id), sandbox.memory_cache_dir
        )
        seeder.rebuild_index(root, sandbox.memory_db)

        assert_no_hidden_checks(root, fixture)
        assert_isolated(sandbox, repo)
    except BaseException:
        destroy(sandbox)
        raise
    return sandbox


def destroy(sandbox: Sandbox) -> None:
    """Delete the sandbox directory (only directories created by ``build``)."""
    root = Path(sandbox.root)
    if not root.name.startswith(SANDBOX_PREFIX):
        raise IsolationError(f"refusing to delete {root}: not a harness sandbox")
    shutil.rmtree(root, ignore_errors=True)
