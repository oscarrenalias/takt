"""Sandbox environment scrubbing, isolation guard and config generation."""

from __future__ import annotations

import copy
import dataclasses
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import yaml

from agent_takt.config import default_config
from agent_takt.paths import main_checkout_root

from .models import Configuration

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
) -> dict[str, Any]:
    """Build the sandbox ``.takt/config.yaml`` content as a dict."""
    runner = configuration.runner
    defaults = default_config()
    backend = dataclasses.asdict(defaults.backend(runner))
    backend["model_default"] = configuration.model_default
    backend["model_by_agent"] = dict(configuration.model_by_agent)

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
    _deep_merge(config, configuration.config_overrides or {})
    return config


def write_config(
    sandbox_root: Path,
    configuration: Configuration,
    templates_dir: Path,
    memory_cache_dir: Path | str | None = None,
) -> Path:
    """Write ``<sandbox_root>/.takt/config.yaml`` and return its path."""
    path = Path(sandbox_root) / ".takt" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = generate_config(configuration, templates_dir, memory_cache_dir)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path
