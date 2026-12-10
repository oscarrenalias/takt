"""History summaries for the eval harness: read run results, write/load summaries.

Summaries are small, committed JSON files (one per suite and configuration)
holding aggregates only -- never traces or diffs.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from evals.harness.models import RunResult
from evals.harness.stats import DEFAULT_EXCLUDE_STATUS, aggregate_runs

SUMMARY_VERSION = 1
_EVAL_ID_RE = re.compile(r"^E-(\d{8})-([0-9a-fA-F]+)$")


def read_runs(results_dir: Path | str) -> tuple[list[RunResult], dict[str, Any]]:
    """Load ``runs.jsonl`` and ``eval.json`` from a results directory.

    Returns ``(runs, eval_info)``. A missing ``eval.json`` yields ``{}``;
    a missing ``runs.jsonl`` raises ``FileNotFoundError``.
    """
    results_dir = Path(results_dir)
    runs_path = results_dir / "runs.jsonl"
    if not runs_path.is_file():
        raise FileNotFoundError(f"runs.jsonl not found in {results_dir}")
    runs: list[RunResult] = []
    for line in runs_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            runs.append(RunResult.from_dict(json.loads(line)))
    eval_path = results_dir / "eval.json"
    info: dict[str, Any] = {}
    if eval_path.is_file():
        info = json.loads(eval_path.read_text(encoding="utf-8"))
    return runs, info


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "unknown"


def _model_slug(models: dict[str, str]) -> str:
    unique = sorted({m for m in models.values() if m})
    if not unique:
        return "default"
    if len(unique) == 1:
        return _slug(unique[0])
    return "mixed"


def _eval_date_and_suffix(eval_id: str, info: dict[str, Any]) -> tuple[str, str]:
    m = _EVAL_ID_RE.match(eval_id)
    if m:
        return m.group(1), m.group(2)
    started = str(info.get("started_at") or info.get("start_time") or "")
    digits = re.sub(r"\D", "", started)[:8]
    return (digits or "00000000"), _slug(eval_id)[-6:]


def _jsonable(agg: dict[str, Any]) -> dict[str, Any]:
    out = dict(agg)
    if "interval" in out and out["interval"] is not None:
        out["interval"] = [float(x) for x in out["interval"]]
    return out


def _agg_block(agg: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {name: _jsonable(a) for name, a in sorted(agg.items())}


def write_summaries(results_dir: Path | str, history_dir: Path | str) -> list[Path]:
    """Write one summary JSON per (suite, configuration); return the paths.

    ``harness_error`` runs are excluded from all aggregates (their count is
    recorded under ``status_counts``). No traces or diffs are included.
    """
    runs, info = read_runs(results_dir)
    history_dir = Path(history_dir)
    history_dir.mkdir(parents=True, exist_ok=True)

    groups: dict[tuple[str, str], list[RunResult]] = {}
    for r in runs:
        groups.setdefault((r.suite, r.config_name), []).append(r)

    paths: list[Path] = []
    for (suite, config_name), group in sorted(groups.items()):
        eval_id = group[0].eval_id
        date, suffix = _eval_date_and_suffix(eval_id, info)
        scored = [r for r in group if r.status not in DEFAULT_EXCLUDE_STATUS]
        models: dict[str, str] = {}
        for r in group:
            models.update(r.models)
        reps_per_fixture = Counter(r.fixture for r in scored)
        metrics = aggregate_runs(group).get((suite, config_name), {})
        per_fixture = {
            key[2]: _agg_block(agg)
            for key, agg in aggregate_runs(group, by_fixture=True).items()
            if key[:2] == (suite, config_name)
        }
        summary = {
            "version": SUMMARY_VERSION,
            "eval_id": eval_id,
            "date": f"{date[:4]}-{date[4:6]}-{date[6:8]}" if len(date) == 8 else date,
            "suite": suite,
            "takt_commit": group[0].takt_commit,
            "configuration": {"name": config_name, "fingerprint": group[0].config_fingerprint},
            "models": models,
            "runner": group[0].runner,
            "reps": max(reps_per_fixture.values(), default=0),
            "fixtures": sorted({r.fixture for r in group}),
            "status_counts": dict(sorted(Counter(r.status for r in group).items())),
            "metrics": _agg_block(metrics),
            "per_fixture": dict(sorted(per_fixture.items())),
        }
        name = f"{date}-{_slug(suite)}-{_slug(config_name)}-{_model_slug(models)}-{suffix}.json"
        path = history_dir / name
        path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        paths.append(path)
    return paths


def load_summary(path: Path | str) -> dict[str, Any]:
    """Load a summary written by :func:`write_summaries`."""
    return json.loads(Path(path).read_text(encoding="utf-8"))
