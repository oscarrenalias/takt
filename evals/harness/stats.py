"""Statistics helpers for the eval harness: Wilson intervals and run aggregation.

Pure functions; importing this module has no side effects.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

DEFAULT_EXCLUDE_STATUS: frozenset[str] = frozenset({"harness_error"})


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (default 95%).

    Returns ``(0.0, 1.0)`` when ``n == 0`` (no information).
    """
    if n <= 0:
        return (0.0, 1.0)
    successes = max(0, min(successes, n))
    p = successes / n
    z2 = z * z
    denom = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def aggregate_metric(values: Iterable[Any]) -> dict[str, Any]:
    """Aggregate one metric's values across runs; ``None`` values are ignored.

    Booleans -> ``{"kind": "bool", "rate", "interval", "n", "successes"}``.
    Numerics -> ``{"kind": "numeric", "mean", "n"}``. With no usable values
    ``n`` is 0 and rate/mean are ``None``.
    """
    vals = [v for v in values if v is not None]
    n = len(vals)
    if n == 0:
        return {"kind": "numeric", "mean": None, "n": 0}
    if all(isinstance(v, bool) for v in vals):
        successes = sum(1 for v in vals if v)
        low, high = wilson_interval(successes, n)
        return {
            "kind": "bool",
            "rate": successes / n,
            "interval": (low, high),
            "n": n,
            "successes": successes,
        }
    nums = [float(v) for v in vals if isinstance(v, (int, float))]
    if not nums:
        return {"kind": "numeric", "mean": None, "n": 0}
    return {"kind": "numeric", "mean": sum(nums) / len(nums), "n": len(nums)}


def _get(result: Any, name: str, default: Any = None) -> Any:
    if isinstance(result, Mapping):
        return result.get(name, default)
    return getattr(result, name, default)


def aggregate_runs(
    results: Iterable[Any],
    exclude_status: Iterable[str] = DEFAULT_EXCLUDE_STATUS,
    by_fixture: bool = False,
) -> dict[tuple[str, ...], dict[str, dict[str, Any]]]:
    """Group run results and aggregate every metric per group.

    Results may be ``RunResult`` objects or their dict form. Runs whose
    status is in ``exclude_status`` (default: ``harness_error``) are dropped.
    Keys are ``(suite, configuration)`` or, with ``by_fixture``,
    ``(suite, configuration, fixture)``; values map metric name to the
    output of :func:`aggregate_metric`.
    """
    excluded = set(exclude_status)
    grouped: dict[tuple[str, ...], dict[str, list[Any]]] = {}
    for r in results:
        if _get(r, "status", "ok") in excluded:
            continue
        key: tuple[str, ...] = (_get(r, "suite"), _get(r, "config_name", _get(r, "configuration")))
        if by_fixture:
            key += (_get(r, "fixture"),)
        metrics = _get(r, "metrics", None) or {}
        bucket = grouped.setdefault(key, {})
        for name, value in metrics.items():
            bucket.setdefault(name, []).append(value)
    return {
        key: {name: aggregate_metric(vals) for name, vals in bucket.items()}
        for key, bucket in grouped.items()
    }


def intervals_overlap(a: tuple[float, float], b: tuple[float, float]) -> bool:
    """True when the closed intervals ``a`` and ``b`` share any point."""
    return a[0] <= b[1] and b[0] <= a[1]
