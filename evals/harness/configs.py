"""Eval configuration loading, overlays, model overrides and fingerprints.

Deliberately limited to ``agent_takt.config`` and ``agent_takt._assets``; it
must not import scheduler, storage or git internals.
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from agent_takt._assets import packaged_agents_skills_dir, packaged_skill_templates_dir
from agent_takt.config import default_config, load_config

from evals.harness.models import Configuration

EVALS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = EVALS_DIR.parent
CONFIGS_DIR = EVALS_DIR / "configs"
DEFAULT_RUNNER = "claude"


def _agent_types(repo_root: Path) -> list[str]:
    try:
        return list(load_config(repo_root).agent_types)
    except Exception:
        return list(default_config().agent_types)


def load_configuration(name_or_path: str | Path) -> Configuration:
    """Load ``evals/configs/<name>.yaml`` or an explicit YAML path."""
    candidate = Path(name_or_path)
    if candidate.suffix in (".yaml", ".yml") or candidate.is_file():
        path = candidate
    else:
        path = CONFIGS_DIR / f"{name_or_path}.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"configuration not found: {name_or_path} ({path})")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"configuration {path} must be a YAML mapping")
    models = data.get("models") or {}
    return Configuration(
        name=str(data.get("name") or path.stem),
        description=str(data.get("description") or ""),
        templates_overlay=data.get("templates_overlay") or None,
        runner=str(data.get("runner") or DEFAULT_RUNNER),
        model_default=models.get("default"),
        model_by_agent=dict(models.get("by_agent") or {}),
        config_overrides=dict(data.get("config_overrides") or {}),
        path=path,
    )


def list_configurations() -> list[str]:
    if not CONFIGS_DIR.is_dir():
        return []
    return sorted(p.stem for p in CONFIGS_DIR.glob("*.yaml"))


def apply_model_override(
    config: Configuration, model: str, repo_root: Path | None = None
) -> Configuration:
    """Derive ``<config>@<model>`` with every agent type's model set to MODEL."""
    types = _agent_types(repo_root or REPO_ROOT)
    return replace(
        config,
        name=f"{config.name}@{model}",
        model_default=model,
        model_by_agent={t: model for t in types},
        config_overrides=copy.deepcopy(config.config_overrides),
        derived_from=config.derived_from or config.name,
        model_override=model,
    )


def resolve_models(config: Configuration, repo_root: Path | None = None) -> dict[str, str]:
    """Resolved model per agent type: config value, else the repo's takt config."""
    root = repo_root or REPO_ROOT
    repo_cfg = None
    try:
        repo_cfg = load_config(root)
    except Exception:
        repo_cfg = default_config()
    resolved: dict[str, str] = {}
    for agent in _agent_types(root):
        model = config.model_by_agent.get(agent) or config.model_default
        if not model:
            try:
                model = repo_cfg.model_for(config.runner, agent)
            except KeyError:
                model = None
        if model:
            resolved[agent] = model
    return resolved


def _checked_in_templates_dir(repo_root: Path) -> Path:
    return repo_root / "templates" / "agents"


def _overlay_dir(config: Configuration) -> Path | None:
    if not config.templates_overlay:
        return None
    overlay = EVALS_DIR / config.templates_overlay
    if not overlay.is_dir():
        raise FileNotFoundError(f"templates_overlay not found: {overlay}")
    return overlay


def _effective_template_files(config: Configuration, repo_root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    base = _checked_in_templates_dir(repo_root)
    if not base.is_dir():
        raise FileNotFoundError(f"guardrail templates directory missing: {base}")
    for p in sorted(base.glob("*.md")):
        files[p.name] = p
    overlay = _overlay_dir(config)
    if overlay is not None:
        for p in sorted(overlay.glob("*.md")):
            files[p.name] = p
    return files


def build_effective_templates(
    config: Configuration, dest_dir: Path, repo_root: Path | None = None
) -> Path:
    """Copy checked-in templates/agents/ to dest_dir, then overlay files on top."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    for name, src in _effective_template_files(config, repo_root or REPO_ROOT).items():
        shutil.copyfile(src, dest / name)
    return dest


def guardrail_diff(config: Configuration, repo_root: Path | None = None) -> str:
    """Unified diff of every overlay file versus the checked-in templates/agents file it replaces.

    Empty for configurations without an overlay (the baseline).
    """
    import difflib

    overlay = _overlay_dir(config)
    if overlay is None:
        return ""
    base = _checked_in_templates_dir(repo_root or REPO_ROOT)
    chunks: list[str] = []
    for p in sorted(overlay.glob("*.md")):
        new = p.read_text(encoding="utf-8").splitlines(keepends=True)
        orig_path = base / p.name
        old = orig_path.read_text(encoding="utf-8").splitlines(keepends=True) if orig_path.is_file() else []
        chunks += difflib.unified_diff(old, new, fromfile=f"templates/agents/{p.name}",
                                       tofile=f"{config.name}/{p.name}")
        if chunks and not chunks[-1].endswith("\n"):
            chunks[-1] += "\n"
    return "".join(chunks)


def describe(config: Configuration, repo_root: Path | None = None) -> dict[str, Any]:
    """What a report needs to know about a configuration: description, models, guardrail diff."""
    root = repo_root or REPO_ROOT
    try:
        models = resolve_models(config, root)
    except Exception:  # noqa: BLE001 - descriptive only
        models = {}
    try:
        diff = guardrail_diff(config, root)
    except OSError:
        diff = ""
    return {"name": config.name, "description": config.description, "models": models, "guardrail_diff": diff}


def _hash_tree(h: Any, label: str, root: Path) -> None:
    h.update(f"[{label}]".encode())
    if not root.is_dir():
        return
    for p in sorted(root.rglob("*")):
        if p.is_file() and not any(part.startswith("__") and part.endswith("__") for part in p.parts):
            h.update(p.relative_to(root).as_posix().encode() + b"\0")
            h.update(p.read_bytes() + b"\0")


TARGET_DESCRIPTOR_KEYS: tuple[str, ...] = ("language", "test_command", "build_check_command")


def load_target_descriptor(target: str | None) -> dict[str, str]:
    """Optional ``evals/targets/<target>/target.yaml`` as ``{language, test_command, build_check_command}``.

    Missing file, unreadable YAML or non-string values yield no entry for the key.
    """
    if not target:
        return {}
    path = REPO_ROOT / "evals" / "targets" / target / "target.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: str(data[k]) for k in TARGET_DESCRIPTOR_KEYS if isinstance(data.get(k), str) and data[k].strip()}


def fingerprint(config: Configuration, repo_root: Path | None = None, target: str | None = None) -> str:
    """First 12 hex chars of SHA-256 over the resolved configuration (and target descriptor)."""
    root = repo_root or REPO_ROOT
    h = hashlib.sha256()
    h.update(b"[guardrails]")
    for name, src in _effective_template_files(config, root).items():
        h.update(name.encode() + b"\0" + src.read_bytes() + b"\0")
    _hash_tree(h, "skills", packaged_skill_templates_dir())
    _hash_tree(h, "agents_skills", packaged_agents_skills_dir())
    payload = {
        "runner": config.runner,
        "models": resolve_models(config, root),
        "config_overrides": config.config_overrides,
    }
    descriptor = load_target_descriptor(target)
    if descriptor:
        payload["target"] = descriptor
    h.update(json.dumps(payload, sort_keys=True, default=str).encode())
    return h.hexdigest()[:12]


def _git(repo_root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo_root, check=True, capture_output=True, text=True
    ).stdout


def takt_commit(repo_root: Path | None = None) -> str:
    """``git rev-parse HEAD``, suffixed ``-dirty`` if src/ or templates/ have changes."""
    root = repo_root or REPO_ROOT
    sha = _git(root, "rev-parse", "HEAD").strip()
    dirty = _git(root, "status", "--porcelain", "--", "src", "templates").strip()
    return f"{sha}-dirty" if dirty else sha
