from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta, timezone

from ...bead_metrics import bead_cost_usd, bead_wall_clock_seconds
from ...config import load_config
from ...console import ConsoleReporter
from ...models import Bead
from ...runner import _models_from_usage, primary_model
from ...storage import RepositoryStorage


def _filter_beads_by_days(beads: list[Bead], days: int) -> list[Bead]:
    """Return beads whose first execution_history entry falls within the last `days` days."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    result = []
    for bead in beads:
        if not bead.execution_history:
            continue
        ts = bead.execution_history[0].timestamp
        try:
            dt = datetime.fromisoformat(ts)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt >= cutoff:
                result.append(bead)
        except ValueError:
            pass
    return result


_bead_wall_clock_seconds = bead_wall_clock_seconds
_bead_cost_usd = bead_cost_usd


def _bead_turns(storage: RepositoryStorage, bead_id: str) -> int | None:
    """Load the total num_turns from all telemetry artifact files for a bead."""
    bead_telemetry_dir = storage.telemetry_dir / bead_id
    if not bead_telemetry_dir.exists():
        return None
    total = 0
    found_any = False
    for artifact_path in sorted(bead_telemetry_dir.glob("*.json")):
        try:
            data = json.loads(artifact_path.read_text(encoding="utf-8"))
            turns = data.get("metrics", {}).get("num_turns")
            if turns is not None:
                total += int(turns)
                found_any = True
        except (json.JSONDecodeError, OSError, ValueError):
            pass
    return total if found_any else None


def _bead_model_and_cost(storage: RepositoryStorage, bead_id: str) -> list[dict]:
    """Return per-artifact ``{model, duration_ms, cost_usd, num_turns}`` records for a bead.

    The primary model comes from ``metrics.model``; legacy artifacts without it
    derive it from ``response_text``'s ``modelUsage`` using the runner's rule,
    falling back to ``unknown``.
    """
    bead_dir = storage.telemetry_dir / bead_id
    if not bead_dir.exists():
        return []
    records: list[dict] = []
    for artifact_path in sorted(bead_dir.glob("*.json")):
        try:
            data = json.loads(artifact_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, ValueError):
            continue
        metrics = data.get("metrics") or {}
        model = metrics.get("model")
        if not model:
            try:
                response = json.loads(data.get("response_text") or "")
                models = _models_from_usage(response.get("modelUsage")) if isinstance(response, dict) else {}
            except (json.JSONDecodeError, TypeError, AttributeError):
                models = {}
            model = primary_model(models) or metrics.get("model_requested")
        records.append({
            "model": model or "unknown",
            "duration_ms": metrics.get("duration_ms"),
            "cost_usd": metrics.get("cost_usd"),
            "num_turns": metrics.get("num_turns"),
        })
    return records


def _median(values: list[float]) -> float | None:
    return _percentile(values, 50)


def _percentile(values: list[float], p: float) -> float | None:
    """Compute the p-th percentile of a sorted list of values (linear interpolation)."""
    if not values:
        return None
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * p / 100.0
    lo = int(k)
    hi = lo + 1
    if hi >= len(sorted_vals):
        return sorted_vals[lo]
    frac = k - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def aggregate_telemetry(
    beads: list[Bead],
    storage: RepositoryStorage,
    transient_patterns: tuple[str, ...] = (),
) -> dict:
    """Compute aggregate telemetry metrics from the given list of beads.

    Returns a structured dict suitable for both table and JSON output modes.
    """
    by_status: Counter[str] = Counter()
    by_agent_type: Counter[str] = Counter()
    wall_clock_values: list[float] = []
    turns_values: list[int] = []
    cost_usd_values: list[float] = []
    retry_count = 0
    corrective_count = 0
    merge_conflict_count = 0
    timeout_block_count = 0
    transient_block_count = 0
    model_records: dict[str, list[dict]] = {}

    for bead in beads:
        # Single cost source: per-artifact records (all attempts). Beads with no
        # artifact cost fall back to their lightweight metadata cost, attributed
        # to the same by_model structure, so total_cost_usd == sum(by_model costs).
        recs = _bead_model_and_cost(storage, bead.bead_id)
        bead_cost: float | None = None
        artifact_costs = [r["cost_usd"] for r in recs if r["cost_usd"] is not None]
        if artifact_costs:
            bead_cost = float(sum(artifact_costs))
        else:
            bead_cost = _bead_cost_usd(bead)
            if bead_cost is not None:
                tel = (bead.metadata or {}).get("telemetry") or {}
                recs = recs + [{
                    "model": tel.get("model") or tel.get("model_requested") or "unknown",
                    "duration_ms": tel.get("duration_ms"),
                    "cost_usd": bead_cost,
                    "num_turns": tel.get("num_turns"),
                }]
        for rec in recs:
            model_records.setdefault(rec["model"], []).append(rec)

        by_status[bead.status] += 1
        by_agent_type[bead.agent_type] += 1

        wc = _bead_wall_clock_seconds(bead)
        if wc is not None:
            wall_clock_values.append(wc)

        turns = _bead_turns(storage, bead.bead_id)
        if turns is not None:
            turns_values.append(turns)

        if bead_cost is not None:
            cost_usd_values.append(bead_cost)

        if bead.retries > 0:
            retry_count += 1

        if bead.bead_id.endswith("-corrective"):
            corrective_count += 1

        if bead.bead_type == "merge-conflict":
            merge_conflict_count += 1

        if bead.status == "blocked":
            reason_lower = (bead.block_reason or "").lower()
            if "timeout" in reason_lower or "timed out" in reason_lower:
                timeout_block_count += 1
            if transient_patterns and any(p in reason_lower for p in transient_patterns):
                transient_block_count += 1

    total = len(beads)
    avg_wc = sum(wall_clock_values) / len(wall_clock_values) if wall_clock_values else None
    p95_wc = _percentile(wall_clock_values, 95)
    avg_turns = sum(turns_values) / len(turns_values) if turns_values else None
    total_cost = sum(cost_usd_values) if cost_usd_values else None
    avg_cost = total_cost / len(cost_usd_values) if cost_usd_values else None

    by_model: dict[str, dict] = {}
    for model, recs in sorted(model_records.items()):
        durs = [r["duration_ms"] for r in recs if r["duration_ms"] is not None]
        costs = [r["cost_usd"] for r in recs if r["cost_usd"] is not None]
        turns_l = [r["num_turns"] for r in recs if r["num_turns"] is not None]
        med_turns = _median(turns_l)
        med_dur = _median(durs)
        by_model[model] = {
            "count": len(recs),
            "total_duration_ms": sum(durs),
            "median_duration_ms": round(med_dur, 1) if med_dur is not None else None,
            "total_cost_usd": round(sum(costs), 4),
            "median_num_turns": round(med_turns, 1) if med_turns is not None else None,
        }

    return {
        "by_model": by_model,
        "total_beads": total,
        "by_status": dict(by_status),
        "by_agent_type": dict(by_agent_type),
        "avg_wall_clock_seconds": round(avg_wc, 1) if avg_wc is not None else None,
        "p95_wall_clock_seconds": round(p95_wc, 1) if p95_wc is not None else None,
        "avg_turns": round(avg_turns, 1) if avg_turns is not None else None,
        "retry_rate": round(retry_count / total, 3) if total > 0 else None,
        "corrective_bead_count": corrective_count,
        "merge_conflict_bead_count": merge_conflict_count,
        "timeout_block_count": timeout_block_count,
        "transient_block_count": transient_block_count,
        "total_cost_usd": round(total_cost, 4) if total_cost is not None else None,
        "avg_cost_usd_per_bead": round(avg_cost, 4) if avg_cost is not None else None,
    }


def _format_telemetry_table(data: dict, console: ConsoleReporter, beads: list | None = None) -> None:
    """Render aggregated telemetry as a human-readable plain-text report."""
    filters = data["filters"]
    agg = data["aggregates"]
    lines: list[str] = []

    header = f"Telemetry report  (last {filters['days']} days)"
    if filters.get("feature_root"):
        header += f"  |  feature_root={filters['feature_root']}"
    if filters.get("agent_type"):
        header += f"  |  agent_type={filters['agent_type']}"
    if filters.get("status"):
        header += f"  |  status={filters['status']}"
    lines.append(header)

    if agg["total_beads"] == 0:
        lines.append("No beads found.")
        console.emit("\n".join(lines))
        return

    lines.append(f"Total beads: {agg['total_beads']}")
    lines.append("")

    if agg["by_status"]:
        lines.append("By status:")
        for status, count in sorted(agg["by_status"].items()):
            lines.append(f"  {status:<20} {count}")
        lines.append("")

    if agg["by_agent_type"]:
        lines.append("By agent type:")
        for agent_type, count in sorted(agg["by_agent_type"].items()):
            lines.append(f"  {agent_type:<20} {count}")
        lines.append("")

    feature_roots = data.get("feature_roots") or []
    if feature_roots and not filters.get("feature_root"):
        lines.append("By feature root:")
        for fr in feature_roots:
            frid = fr["feature_root_id"]
            title = fr.get("title") or ""
            truncated = (title[:37] + "...") if len(title) > 40 else title
            count = fr["bead_count"]
            lines.append(f"  {frid}  {truncated:<40}  {count}")
        lines.append("")

    if agg.get("by_model"):
        lines.append("By model:")
        lines.append(f"  {'model':<32} {'count':>5} {'total_ms':>10} {'median_ms':>10} {'cost_usd':>10} {'med_turns':>9}")
        for model, m in agg["by_model"].items():
            med_ms = m["median_duration_ms"]
            med_t = m["median_num_turns"]
            lines.append(
                f"  {model:<32} {m['count']:>5} {m['total_duration_ms']:>10} "
                f"{(f'{med_ms:.0f}' if med_ms is not None else '-'):>10} "
                f"{m['total_cost_usd']:>10.4f} {(f'{med_t:g}' if med_t is not None else '-'):>9}"
            )
        lines.append("")

    wc_avg = agg["avg_wall_clock_seconds"]
    wc_p95 = agg["p95_wall_clock_seconds"]
    avg_turns = agg["avg_turns"]
    retry_rate = agg["retry_rate"]

    lines.append(f"Avg wall-clock    : {f'{wc_avg}s' if wc_avg is not None else 'N/A'}")
    lines.append(f"P95 wall-clock    : {f'{wc_p95}s' if wc_p95 is not None else 'N/A'}")
    lines.append(f"Avg turns         : {avg_turns if avg_turns is not None else 'N/A'}")
    lines.append(f"Retry rate        : {f'{retry_rate:.1%}' if retry_rate is not None else 'N/A'}")
    lines.append(f"Corrective beads  : {agg['corrective_bead_count']}")
    lines.append(f"Merge-conflict    : {agg['merge_conflict_bead_count']}")
    lines.append(f"Timeout blocks    : {agg['timeout_block_count']}")
    lines.append(f"Transient blocks  : {agg['transient_block_count']}")

    total_cost = agg.get("total_cost_usd")
    avg_cost = agg.get("avg_cost_usd_per_bead")
    lines.append(f"Total cost        : {f'${total_cost:.4f}' if total_cost is not None else 'N/A'}")
    lines.append(f"Avg cost/bead     : {f'${avg_cost:.4f}' if avg_cost is not None else 'N/A'}")

    if beads and filters.get("feature_root"):
        lines.append("")
        lines.append("Per-bead breakdown:")
        col_w = {"bead_id": 20, "agent_type": 14, "status": 12, "duration": 10, "cost_usd": 10}
        header_row = (
            f"  {'bead_id':<{col_w['bead_id']}}"
            f"  {'agent_type':<{col_w['agent_type']}}"
            f"  {'status':<{col_w['status']}}"
            f"  {'duration':>{col_w['duration']}}"
            f"  {'cost_usd':>{col_w['cost_usd']}}"
        )
        sep = "  " + "-" * (sum(col_w.values()) + 2 * (len(col_w) - 1))
        lines.append(header_row)
        lines.append(sep)
        for b in beads:
            wc = _bead_wall_clock_seconds(b)
            cost = _bead_cost_usd(b)
            dur_str = f"{wc:.1f}s" if wc is not None else "-"
            cost_str = f"${cost:.4f}" if cost is not None else "-"
            lines.append(
                f"  {b.bead_id:<{col_w['bead_id']}}"
                f"  {b.agent_type:<{col_w['agent_type']}}"
                f"  {b.status:<{col_w['status']}}"
                f"  {dur_str:>{col_w['duration']}}"
                f"  {cost_str:>{col_w['cost_usd']}}"
            )

    console.emit("\n".join(lines))


def command_telemetry(args: argparse.Namespace, storage: RepositoryStorage, console: ConsoleReporter) -> int:
    beads = storage.list_beads()

    beads = _filter_beads_by_days(beads, args.days)

    if args.feature_root:
        try:
            feature_root_id = storage.resolve_bead_id(args.feature_root)
        except ValueError as exc:
            console.error(str(exc))
            return 1
        beads = [b for b in beads if storage.feature_root_id_for(b) == feature_root_id]

    if args.agent_type:
        beads = [b for b in beads if b.agent_type == args.agent_type]

    if args.status:
        beads = [b for b in beads if b.status == args.status]

    config = load_config(storage.root)
    agg = aggregate_telemetry(beads, storage, config.scheduler.transient_block_patterns)

    feature_root_counts: Counter[str] = Counter()
    feature_root_titles: dict[str, str] = {}
    for b in beads:
        frid = b.feature_root_id or b.bead_id
        feature_root_counts[frid] += 1
        if frid not in feature_root_titles:
            try:
                fr_bead = storage.load_bead(frid)
                feature_root_titles[frid] = fr_bead.title or ""
            except Exception:
                feature_root_titles[frid] = ""

    result = {
        "filters": {
            "days": args.days,
            "feature_root": args.feature_root or None,
            "agent_type": args.agent_type or None,
            "status": args.status or None,
        },
        "bead_count": len(beads),
        "aggregates": agg,
        "feature_roots": [
            {
                "feature_root_id": frid,
                "title": feature_root_titles.get(frid, ""),
                "bead_count": count,
            }
            for frid, count in sorted(feature_root_counts.items())
        ],
        "beads": [
            {
                "bead_id": b.bead_id,
                "title": b.title,
                "agent_type": b.agent_type,
                "status": b.status,
                "feature_root_id": b.feature_root_id,
                "wall_clock_seconds": _bead_wall_clock_seconds(b),
                "cost_usd": _bead_cost_usd(b),
            }
            for b in beads
        ],
    }

    if getattr(args, "output_json", False):
        console.dump_json(result)
    else:
        _format_telemetry_table(result, console, beads=beads if args.feature_root else None)

    return 0
