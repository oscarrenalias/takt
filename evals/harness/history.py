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

SUMMARY_VERSION = 2  # 2: control exclusions applied; adds description, guardrail_diff, suite title/question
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


def _config_details(info: dict[str, Any], config_name: str) -> dict[str, Any]:
    """The ``eval.json`` entry describing one configuration (``{}`` when not recorded)."""
    raw = info.get("configurations")
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and item.get("name") == config_name:
            return item
    return {}


def _suite_descriptor(suite: str, suites_dir: Path | None) -> Any:
    from evals.harness.fixtures import load_suite_descriptor

    try:
        return load_suite_descriptor(suite, suites_dir)
    except Exception:  # noqa: BLE001 - summaries must be writable without suite sources
        return None


def _control_fixtures(suite: str, suites_dir: Path | None) -> set[str]:
    from evals.harness import fixtures as fx_mod

    try:
        return {f.name for f in fx_mod.load_suite(suite, suites_dir) if fx_mod.is_control(f)}
    except Exception:  # noqa: BLE001 - no fixture sources: nothing is a control
        return set()


def aggregate_with_controls(scored: list[RunResult], suite: str, config_name: str, desc: Any,
                            suites_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Aggregate one configuration's runs, like the run report: metrics the suite's ``control`` block
    excludes are aggregated over non-control fixtures only (all other metrics cover every run)."""
    agg = aggregate_runs(scored).get((suite, config_name), {})
    control = getattr(desc, "control", None)
    if control is None or not control.excluded_metrics:
        return agg
    control_fx = _control_fixtures(suite, suites_dir)
    main = [r for r in scored if r.fixture not in control_fx] or scored
    main_agg = aggregate_runs(main).get((suite, config_name), {})
    excluded = set(control.excluded_metrics)
    return {m: (main_agg.get(m, a) if m in excluded else a) for m, a in agg.items()}


def _agg_block(agg: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {name: _jsonable(a) for name, a in sorted(agg.items())}


def write_summaries(results_dir: Path | str, history_dir: Path | str,
                    suites_dir: Path | str | None = None) -> list[Path]:
    """Write one summary JSON per (suite, configuration); return the paths.

    ``harness_error`` runs are excluded from all aggregates (their count is
    recorded under ``status_counts``). Metrics a suite's ``control`` block excludes are aggregated
    over non-control fixtures only. Besides aggregates a summary records what was compared
    (configuration description, models, runner, guardrail diff, suite title and question).
    No traces or run diffs are included.
    """
    sdir = Path(suites_dir) if suites_dir is not None else None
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
        desc = _suite_descriptor(suite, sdir)
        metrics = aggregate_with_controls(scored, suite, config_name, desc, sdir)
        details = _config_details(info, config_name)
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
            "suite_title": getattr(desc, "title", "") or suite,
            "suite_question": getattr(desc, "question", "") or "",
            "configuration": {
                "name": config_name,
                "fingerprint": group[0].config_fingerprint,
                # Only recorded when eval.json described the configuration ("" = recorded, no changes).
                **{k: str(details[k] or "") for k in ("description", "guardrail_diff") if k in details},
            },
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
