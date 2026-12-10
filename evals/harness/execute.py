"""Run one RunSpec end to end (normally in its own subprocess) and collect artifacts.

``python -m evals.harness.execute <run-spec.json>`` applies the scrubbed
environment, builds the sandbox, runs the fixture's beads, collects artifacts
under ``<results>/runs/<suite>/<fixture>/<config>/<rep>/``, scores the run and
writes ``run.json``.

This module imports only the pure data models at import time; everything that
touches ``agent_takt`` (sandbox, adapter, scorers) is imported lazily inside
functions so the environment can be scrubbed before any takt import.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Mapping

from . import targets
from .models import RunResult, RunSpec

_SANDBOXES: dict[int, Any] = {}  # id(RunResult) -> live Sandbox awaiting cleanup
LOGGER_NAME = "evals.harness.execute"
HARNESS_LOG = "harness.log"
MEMORY_SEED_SOURCE = "eval-seed"


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "-", str(value)) or "x"


def run_dir_for(run_spec: RunSpec) -> Path:
    """``<results>/runs/<suite>/<fixture>/<config>/<rep>/`` for a run."""
    fixture_name = Path(run_spec.fixture_path).name
    if fixture_name == "fixture.yaml":
        fixture_name = Path(run_spec.fixture_path).parent.name
    return (
        Path(run_spec.results_dir)
        / "runs"
        / _slug(run_spec.suite)
        / _slug(fixture_name)
        / _slug(run_spec.configuration.name)
        / str(run_spec.rep)
    )


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True, default=str), encoding="utf-8")


def _setup_logger(run_dir: Path) -> tuple[logging.Logger, logging.Handler]:
    logger = logging.getLogger(f"{LOGGER_NAME}.{id(run_dir)}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = logging.FileHandler(run_dir / HARNESS_LOG, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger, handler


# ---------------------------------------------------------------------------
# Artifact collection
# ---------------------------------------------------------------------------


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def collect_traces(sandbox_root: Path, bead_ids: list[str], run_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Copy ``.takt/traces/<bead_id>/`` per bead; return parsed events per bead."""
    events: dict[str, list[dict[str, Any]]] = {}
    for bead_id in bead_ids:
        src = Path(sandbox_root) / ".takt" / "traces" / bead_id
        events[bead_id] = []
        if not src.is_dir():
            continue
        shutil.copytree(src, run_dir / "traces" / bead_id, dirs_exist_ok=True)
        for path in sorted(src.glob("*.events.jsonl")):
            events[bead_id].extend(_read_jsonl(path))
    return events


def collect_telemetry(sandbox_root: Path, bead_ids: list[str], run_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Copy ``.takt/telemetry/<bead_id>/`` per bead; return parsed artifacts per bead."""
    out: dict[str, list[dict[str, Any]]] = {}
    for bead_id in bead_ids:
        src = Path(sandbox_root) / ".takt" / "telemetry" / bead_id
        if not src.is_dir():
            continue
        shutil.copytree(src, run_dir / "telemetry" / bead_id, dirs_exist_ok=True)
        items: list[dict[str, Any]] = []
        for path in sorted(src.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                items.append(data)
        out[bead_id] = items
    return out


def _message_text(content: Any) -> str:
    """Text of a transcript message ``content`` (string or list of blocks); tool results are ignored."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
        return "\n".join(p for p in parts if p)
    return ""


def first_user_message(raw_jsonl: Path) -> str | None:
    """Text of the first user message in a raw Claude transcript, or None."""
    try:
        lines = Path(raw_jsonl).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else rec
        if (rec.get("type") or msg.get("role")) != "user" and msg.get("role") != "user":
            continue
        text = _message_text(msg.get("content"))
        if text.strip():
            return text
    return None


def clean_diff(diff: str, ignore: tuple[str, ...] | list[str] = ()) -> str:
    """Drop stanzas for paths matching the target's ``ignore`` patterns; summarise binary stanzas on one line."""
    spec = targets.TargetSpec(name="", ignore=tuple(ignore))
    stanzas = re.split(r"(?m)^(?=diff --git )", diff)
    kept: list[str] = []
    binaries: list[str] = []
    for stanza in stanzas:
        if not stanza.startswith("diff --git "):
            kept.append(stanza)  # preamble, normally empty
            continue
        header = stanza.splitlines()[0]
        m = re.match(r"diff --git a/(.*) b/(.*)$", header)
        path = m.group(2) if m else ""
        if path and targets.is_ignored(path, spec):
            continue
        if re.search(r"(?m)^(Binary files .* differ|GIT binary patch)$", stanza):
            binaries.append(path)
            continue
        kept.append(stanza)
    out = "".join(kept)
    if binaries:
        if out and not out.endswith("\n"):
            out += "\n"
        out += f"Binary files changed: {', '.join(binaries)}\n"
    return out


def telemetry_prompt(sandbox_root: Path, bead_id: str) -> str | None:
    """The worker prompt (``prompt_text``) from the bead's telemetry artifacts, if any."""
    tel_dir = Path(sandbox_root) / ".takt" / "telemetry" / bead_id
    for path in sorted(tel_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        text = data.get("prompt_text") if isinstance(data, dict) else None
        if isinstance(text, str) and text.strip():
            return text
    return None


def capture_prompts(sandbox_root: Path, bead_ids: list[str], run_dir: Path, logger: logging.Logger) -> list[str]:
    """Save each run bead's prompt and CLAUDE.md under ``<run_dir>/prompts/``.

    ``<bead_id>.prompt.txt`` is the telemetry ``prompt_text`` when present,
    else the first user message of the bead's raw transcript; ``<bead_id>.CLAUDE.md`` is a copy of the sandbox's
    ``.takt/agent-runs/<bead_id>/CLAUDE.md``. Missing sources are skipped and
    logged; this never raises. Returns the names of the files written.
    """
    written: list[str] = []
    out_dir = Path(run_dir) / "prompts"
    for bead_id in bead_ids:
        try:
            prompt = telemetry_prompt(sandbox_root, bead_id)
            for raw in () if prompt is not None else sorted((Path(sandbox_root) / ".takt" / "traces" / bead_id).glob("*.raw.jsonl")):
                prompt = first_user_message(raw)
                if prompt is not None:
                    break
            if prompt is None:
                logger.info("prompt capture: no user message found for %s", bead_id)
            else:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"{bead_id}.prompt.txt").write_text(prompt, encoding="utf-8")
                written.append(f"{bead_id}.prompt.txt")
            claude_md = Path(sandbox_root) / ".takt" / "agent-runs" / bead_id / "CLAUDE.md"
            if claude_md.is_file():
                out_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(claude_md, out_dir / f"{bead_id}.CLAUDE.md")
                written.append(f"{bead_id}.CLAUDE.md")
            else:
                logger.info("prompt capture: no CLAUDE.md for %s", bead_id)
        except Exception as exc:  # noqa: BLE001 - capture is best effort
            logger.warning("prompt capture failed for %s: %s", bead_id, exc)
    return written


def read_memory_added(db_path: Path) -> list[dict[str, Any]]:
    """Entries in the sandbox memory DB that were not written by the seeder."""
    db_path = Path(db_path)
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, text, namespace, source, created_at FROM entries"
            " WHERE COALESCE(source, '') != ? ORDER BY rowid",
            (MEMORY_SEED_SOURCE,),
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _result_status_error(status: str, beads: list[Any]) -> str | None:
    if status == "agent_blocked":
        blocked = [f"{b.bead_id}: {b.block_reason or 'blocked'}" for b in beads if b.status != "done"]
        return "; ".join(blocked) or None
    if status == "timeout":
        return "cycle cap reached before all run beads were terminal"
    return None


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def run_one(
    run_spec: RunSpec,
    *,
    runner: Any = None,
    seeder: Any = None,
    repo_root: Path | None = None,
    apply_environment: bool = False,
) -> RunResult:
    """Execute one run and return (and persist) its RunResult.

    ``runner`` and ``seeder`` are injected by in-process tests; real runs use
    the configuration's backend. ``apply_environment`` makes ``os.environ``
    equal to the sandbox's scrubbed environment (the subprocess entry point
    sets it; in-process callers should not).
    """
    run_dir = run_dir_for(run_spec)
    run_dir.mkdir(parents=True, exist_ok=True)
    logger, handler = _setup_logger(run_dir)
    config = run_spec.configuration
    result = RunResult(
        eval_id=run_spec.eval_id,
        takt_commit="unknown",
        config_name=config.name,
        config_fingerprint="",
        suite=run_spec.suite,
        fixture=Path(run_spec.fixture_path).name,
        status="harness_error",
        runner=config.runner,
        rep=run_spec.rep,
        artifact_path=str(run_dir),
    )
    try:
        try:
            _execute(run_spec, result, run_dir, logger, runner, seeder, repo_root, apply_environment)
        except BaseException as exc:  # noqa: BLE001 - every failure becomes a harness_error result
            if isinstance(exc, KeyboardInterrupt):
                raise
            logger.error("harness error: %s\n%s", exc, traceback.format_exc())
            result.status = "harness_error"
            result.error = f"{type(exc).__name__}: {exc}"
    finally:
        _finish(run_spec, result, run_dir, logger)
        handler.flush()
        logger.removeHandler(handler)
        handler.close()
    return result


def _execute(
    run_spec: RunSpec,
    result: RunResult,
    run_dir: Path,
    logger: logging.Logger,
    runner: Any,
    seeder: Any,
    repo_root: Path | None,
    apply_environment: bool,
) -> None:
    from . import configs, sandbox as sandbox_mod, takt_adapter
    from .fixtures import feature_tree_beads, load_fixture
    from .models import RunContext
    from .scorers import run_scorers

    repo = Path(repo_root) if repo_root is not None else configs.REPO_ROOT
    config = run_spec.configuration
    fixture = load_fixture(run_spec.fixture_path)
    result.fixture = fixture.name
    result.takt_commit = configs.takt_commit(repo)
    result.config_fingerprint = configs.fingerprint(config, repo, fixture.target)
    result.models = configs.resolve_models(config, repo)
    logger.info("run start: suite=%s fixture=%s config=%s rep=%s", run_spec.suite, fixture.name, config.name, run_spec.rep)

    sandbox = sandbox_mod.build(run_spec, fixture, config, runner=runner, seeder=seeder, repo_root=repo)
    _SANDBOXES[id(result)] = sandbox  # picked up by _finish for cleanup
    logger.info("sandbox built at %s", sandbox.root)

    # Isolation failure aborts before any agent starts.
    sandbox_mod.assert_isolated(sandbox, repo)
    if apply_environment:
        sandbox_mod.apply_env(sandbox.env)

    services = sandbox.services
    if not fixture.followups:
        takt_adapter.suppress_followups(services[1])

    run_aliases = [str(b["alias"]) for b in fixture.beads]
    run_ids = [sandbox.bead_ids[a] for a in run_aliases]
    tree_ids = [sandbox.bead_ids[str(b["alias"])] for b, _seed in feature_tree_beads(fixture)]

    started = time.monotonic()
    status, beads = takt_adapter.run_until_terminal(services, run_ids, max_cycles=run_spec.cycle_cap)
    wall = time.monotonic() - started
    logger.info("run finished: status=%s wall=%.1fs", status, wall)
    result.status = status
    result.error = _result_status_error(status, beads)
    unexpected: list[str] = []
    discovered: list[str] = []
    if not fixture.followups:
        discovered, unexpected = takt_adapter.split_unexpected_beads(services, sandbox.bead_ids.values())
        if unexpected:
            logger.error("unexpected beads created: %s", ", ".join(unexpected))
            result.status = "harness_error"
            result.error = f"unexpected beads created: {', '.join(unexpected)}"

    # --- artifact collection (failures here are harness errors) ---
    try:
        bead_dicts = {d["bead_id"]: d for d in takt_adapter.export_beads(services, tree_ids + unexpected + discovered)}
        for bead_id in run_ids:
            _write_json(run_dir / "beads" / f"{bead_id}.json", bead_dicts[bead_id])
        for bead_id in discovered:
            _write_json(run_dir / "beads" / "discovered" / f"{bead_id}.json", bead_dicts[bead_id])
        trace_events = collect_traces(sandbox.root, tree_ids, run_dir)
        telemetry_artifacts = collect_telemetry(sandbox.root, tree_ids, run_dir)
        capture_prompts(sandbox.root, run_ids, run_dir, logger)

        diff = clean_diff(
            takt_adapter.final_diff(sandbox.root, sandbox.base_sha, sandbox.root_id),
            targets.load_target(fixture.target).ignore,
        )
        diff_path = run_dir / "final.diff"
        diff_path.write_text(diff, encoding="utf-8")

        memory_after = read_memory_added(sandbox.memory_db)
        _write_json(run_dir / "memory-after.json", memory_after)

        ctx = RunContext(
            fixture=fixture,
            configuration=config,
            trace_events=trace_events,
            beads={k: v for k, v in bead_dicts.items() if k in run_ids or k in tree_ids},
            handoffs={k: (v.get("handoff_summary") or {}) for k, v in bead_dicts.items()},
            telemetry={
                "status": result.status,
                "artifacts": telemetry_artifacts,
                "unexpected_beads": unexpected,
                "discovered_issues": discovered,
            },
            final_diff_path=diff_path,
            sandbox_path=sandbox.root,
            memory_after=memory_after,
            runner=config.runner,
            run_dir=run_dir,
        )
        result.metrics = run_scorers(ctx, fixture.scorers)
        _write_json(run_dir / "hidden-checks.json", ctx.hidden_check_results)
    except Exception as exc:
        logger.error("collection/scoring failed: %s\n%s", exc, traceback.format_exc())
        result.status = "harness_error"
        result.error = f"{type(exc).__name__}: {exc}"


def _finish(run_spec: RunSpec, result: RunResult, run_dir: Path, logger: logging.Logger) -> None:
    """Delete the sandbox (unless kept), then write run.json."""
    sandbox = _SANDBOXES.pop(id(result), None)
    if sandbox is not None:
        if run_spec.keep_sandbox:
            logger.info("keeping sandbox at %s", sandbox.root)
        else:
            try:
                from . import sandbox as sandbox_mod

                sandbox_mod.destroy(sandbox)
                logger.info("sandbox deleted")
            except Exception as exc:  # noqa: BLE001
                logger.error("sandbox cleanup failed: %s", exc)
    try:
        _write_json(run_dir / "run.json", result.to_dict())
    except Exception as exc:  # noqa: BLE001
        logger.error("could not write run.json: %s", exc)
        raise


# ---------------------------------------------------------------------------
# Subprocess entry points
# ---------------------------------------------------------------------------


def spawn(run_spec_path: Path, repo_root: Path, env: Mapping[str, str] | None = None) -> subprocess.Popen:
    """Start ``python -m evals.harness.execute <run-spec.json>`` with cwd=repo root."""
    return subprocess.Popen(
        [sys.executable, "-m", "evals.harness.execute", str(Path(run_spec_path).resolve())],
        cwd=str(repo_root),
        env=dict(env) if env is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _scrub_environment_early() -> None:
    """Drop takt/venv variables from ``os.environ`` before any takt import.

    The sandbox DB path is not known yet; ``sandbox.apply_env`` installs the
    full scrubbed environment (including ``AGENT_MEMORY_DB``) once built.
    """
    removed = (
        "AGENT_MEMORY_DB", "AGENT_TAKT_RUNNER", "ORCHESTRATOR_RUNNER", "TAKT_CMD",
        "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT",
    )
    for key in list(os.environ):
        if key in removed or key.startswith(("TAKT_", "AGENT_TAKT_")):
            del os.environ[key]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: python -m evals.harness.execute <run-spec.json>", file=sys.stderr)
        return 2
    _scrub_environment_early()
    spec_path = Path(args[0])
    try:
        run_spec = RunSpec.from_dict(json.loads(spec_path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError) as exc:
        print(f"invalid run spec {spec_path}: {exc}", file=sys.stderr)
        return 2
    result = run_one(run_spec, apply_environment=True)
    print(json.dumps({"status": result.status, "error": result.error, "artifact_path": result.artifact_path}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
