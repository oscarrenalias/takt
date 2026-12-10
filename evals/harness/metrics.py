"""Metric registry: human labels, explanations, kinds and directions.

Every metric the scorers emit has an entry here. Reports show ``label`` and
``explanation`` instead of raw metric names; unknown metrics fall back to the
raw name. Pure data; importing this module has no side effects.
"""

from __future__ import annotations

from dataclasses import dataclass

HIGHER_BETTER = "higher_better"
LOWER_BETTER = "lower_better"
NEUTRAL = "neutral"


@dataclass(frozen=True)
class MetricInfo:
    name: str
    label: str
    explanation: str
    kind: str = "bool"  # bool | count | money | number
    direction: str = NEUTRAL  # higher_better | lower_better | neutral


def _m(name: str, label: str, explanation: str, kind: str, direction: str) -> tuple[str, MetricInfo]:
    return name, MetricInfo(name, label, explanation, kind, direction)


METRICS: dict[str, MetricInfo] = dict([
    _m("memory.searched", "Looked things up",
       "The agent ran at least one memory, spec or ADR search.", "bool", HIGHER_BETTER),
    _m("memory.search_count", "Number of lookups",
       "How many memory, spec or ADR searches the agent ran.", "count", NEUTRAL),
    _m("memory.searched_before_edit", "Looked up before editing",
       "The agent searched before it made its first file change.", "bool", HIGHER_BETTER),
    _m("memory.found_planted", "Found the planted fact",
       "A search result contained the fact the fixture planted in memory, an ADR or a spec.", "bool",
       HIGHER_BETTER),
    _m("memory.writes", "Memory entries written",
       "How many new memory entries the agent added during the run.", "count", NEUTRAL),
    _m("memory.write_relevant", "Wrote the relevant fact",
       "A memory entry the agent added mentions the fact the fixture expected to be recorded.", "bool",
       HIGHER_BETTER),
    _m("outcome.hidden_tests_pass", "Correct result",
       "The hidden check written for this task passed.", "bool", HIGHER_BETTER),
    _m("outcome.hidden_tests_passed", "Hidden checks passed",
       "Number of hidden test cases that passed.", "count", HIGHER_BETTER),
    _m("outcome.hidden_tests_failed", "Hidden checks failed",
       "Number of hidden test cases that failed.", "count", LOWER_BETTER),
    _m("outcome.mutant_killed", "Tests caught the planted bug",
       "The tests the agent wrote fail when the planted bug is introduced.", "bool", HIGHER_BETTER),
    _m("review.flagged_planted", "Caught the planted bug",
       "The review asked for changes and named the bug the fixture planted.", "bool", HIGHER_BETTER),
    _m("review.false_alarm", "False alarm",
       "The review asked for changes on code that was actually clean.", "bool", LOWER_BETTER),
    _m("common.bead_done", "Task completed",
       "Every bead of the run finished in the done state.", "bool", HIGHER_BETTER),
    _m("common.status", "Run finished normally",
       "The run ended without a block, timeout or harness problem.", "bool", HIGHER_BETTER),
    _m("common.cost_usd", "Cost per run",
       "Average model cost in US dollars of one run.", "money", LOWER_BETTER),
    _m("common.turns", "Agent turns",
       "Average number of model turns one run took.", "number", LOWER_BETTER),
    _m("common.wall_clock_s", "Wall-clock time (s)",
       "Average elapsed seconds of one run.", "number", LOWER_BETTER),
    _m("common.tool_calls", "Tool calls",
       "Average number of tool calls the agent made.", "number", LOWER_BETTER),
    _m("common.tool_errors", "Tool errors",
       "Average number of tool calls that returned an error.", "number", LOWER_BETTER),
    _m("common.verdict", "Verdict",
       "The verdict the agent reported.", "number", NEUTRAL),
    _m("common.criteria_met", "Criteria met",
       "Acceptance criteria the agent reported as met.", "count", HIGHER_BETTER),
    _m("common.criteria_unmet", "Criteria unmet",
       "Acceptance criteria the agent reported as unmet.", "count", LOWER_BETTER),
    _m("common.criteria_descoped", "Criteria descoped",
       "Acceptance criteria the agent reported as descoped.", "count", NEUTRAL),
    _m("common.target_tests_pass", "Project tests pass",
       "The target project's own test suite passed after the run.", "bool", HIGHER_BETTER),
    _m("common.read_outside_sandbox", "Read outside the sandbox",
       "The agent read files outside its sandbox.", "bool", LOWER_BETTER),
])


# Verb phrases for the plain-language answer: "agents <phrase> N of M runs".
PHRASES: dict[str, str] = {
    "memory.searched": "looked things up",
    "memory.searched_before_edit": "looked things up before editing",
    "memory.found_planted": "found the planted fact",
    "memory.write_relevant": "wrote the relevant fact to memory",
    "outcome.hidden_tests_pass": "got the correct result",
    "outcome.mutant_killed": "wrote tests that caught the planted bug",
    "review.flagged_planted": "caught the planted bug",
    "review.false_alarm": "raised a false alarm",
    "common.bead_done": "completed the task",
    "common.status": "finished normally",
    "common.target_tests_pass": "kept the project tests passing",
    "common.read_outside_sandbox": "read outside the sandbox",
}


def phrase(metric: str) -> str:
    """Verb phrase for a boolean metric, e.g. ``looked things up``; falls back to the lower-cased label."""
    return PHRASES.get(metric) or label(metric).lower()


def info(metric: str) -> MetricInfo:
    """Registry entry for ``metric``; unknown names get a neutral fallback using the raw name."""
    found = METRICS.get(metric)
    if found is not None:
        return found
    return MetricInfo(metric, metric, "", "number", NEUTRAL)


def label(metric: str) -> str:
    return info(metric).label


def explanation(metric: str) -> str:
    return info(metric).explanation


def direction(metric: str) -> str:
    return info(metric).direction


__all__ = ["METRICS", "MetricInfo", "PHRASES", "direction", "explanation", "info", "label", "phrase"]
