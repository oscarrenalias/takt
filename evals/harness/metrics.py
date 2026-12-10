"""Metric registry: human labels, explanations, kinds, directions and verb phrases.

This module is a generic registry API only. Scorer modules declare the metadata
of the metrics they emit (``@scorer("name", metrics=[metric(...)])`` or
``register_metrics([...])``) next to the scorer. Reports show ``label`` and
``explanation`` instead of raw metric names; unknown metrics fall back to the
raw name. Importing this module has no side effects.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

HIGHER_BETTER = "higher_better"
LOWER_BETTER = "lower_better"
NEUTRAL = "neutral"
KINDS = ("bool", "count", "money", "number")
DIRECTIONS = (HIGHER_BETTER, LOWER_BETTER, NEUTRAL)


@dataclass(frozen=True)
class MetricInfo:
    name: str
    label: str
    explanation: str = ""
    kind: str = "bool"  # bool | count | money | number
    direction: str = NEUTRAL  # higher_better | lower_better | neutral
    phrase: str = ""  # verb phrase for the answer: "agents <phrase> in N of M runs"
    inverted: bool = False  # boolean where False is the good outcome
    outcome_label: str = ""  # wording when the metric defines a row's main result (default: label)


def metric(name: str, label: str, explanation: str = "", kind: str = "bool", direction: str = NEUTRAL,
           phrase: str = "", inverted: bool = False, outcome_label: str = "") -> MetricInfo:
    """Build a validated :class:`MetricInfo` (use in scorer-module declarations)."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("metric name must be a non-empty string")
    if kind not in KINDS:
        raise ValueError(f"metric {name!r}: kind must be one of {', '.join(KINDS)}, got {kind!r}")
    if direction not in DIRECTIONS:
        raise ValueError(f"metric {name!r}: direction must be one of {', '.join(DIRECTIONS)}, got {direction!r}")
    return MetricInfo(name, label, explanation, kind, direction, phrase, inverted, outcome_label)


METRICS: dict[str, MetricInfo] = {}


def register_metric(info: MetricInfo) -> MetricInfo:
    """Add (or replace) one metric's metadata."""
    METRICS[info.name] = info
    return info


def register_metrics(infos: Iterable[MetricInfo]) -> None:
    for info in infos:
        register_metric(info)


def _ensure_loaded() -> None:
    """Import the scorer modules so their metric declarations are registered."""
    from evals.harness import scorers

    scorers.load_implementations()


def get(name: str) -> MetricInfo | None:
    _ensure_loaded()
    return METRICS.get(name)


def known() -> list[str]:
    _ensure_loaded()
    return sorted(METRICS)


def info(metric_name: str) -> MetricInfo:
    """Registry entry for ``metric_name``; unknown names get a neutral fallback using the raw name."""
    found = get(metric_name)
    if found is not None:
        return found
    return MetricInfo(metric_name, metric_name, "", "number", NEUTRAL)


def label(metric_name: str) -> str:
    return info(metric_name).label


def explanation(metric_name: str) -> str:
    return info(metric_name).explanation


def kind(metric_name: str) -> str:
    return info(metric_name).kind


def direction(metric_name: str) -> str:
    return info(metric_name).direction


def phrase(metric_name: str) -> str:
    """Verb phrase for a boolean metric; falls back to the lower-cased label."""
    return info(metric_name).phrase or label(metric_name).lower()


def is_inverted(metric_name: str) -> bool:
    return info(metric_name).inverted


def outcome_label(metric_name: str) -> str:
    """Wording for the metric as a row's main result (``✓ = <this>``)."""
    found = info(metric_name)
    return found.outcome_label or found.label


__all__ = [
    "DIRECTIONS", "HIGHER_BETTER", "KINDS", "LOWER_BETTER", "METRICS", "NEUTRAL", "MetricInfo",
    "direction", "explanation", "get", "info", "is_inverted", "kind", "known", "label", "metric",
    "outcome_label", "phrase", "register_metric", "register_metrics",
]
