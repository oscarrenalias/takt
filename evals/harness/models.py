"""Shared data model for the agent eval harness.

Pure dataclasses; importing this module has no side effects.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

RUN_STATUSES: tuple[str, ...] = ("ok", "agent_blocked", "harness_error", "timeout")
DEFAULT_CYCLE_CAP = 10


@dataclass
class Configuration:
    """A named eval configuration (evals/configs/<name>.yaml)."""

    name: str
    description: str = ""
    templates_overlay: str | None = None  # relative to evals/
    runner: str = "claude"
    model_default: str | None = None
    model_by_agent: dict[str, str] = field(default_factory=dict)
    config_overrides: dict[str, Any] = field(default_factory=dict)
    derived_from: str | None = None  # base configuration name when created via a model override
    model_override: str | None = None  # model given on the command line, if any
    path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["path"] = str(self.path) if self.path is not None else None
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Configuration":
        kwargs = {f.name: data[f.name] for f in fields(cls) if f.name in data}
        if kwargs.get("path") is not None:
            kwargs["path"] = Path(kwargs["path"])
        return cls(**kwargs)


@dataclass
class Fixture:
    """A parsed fixture.yaml."""

    name: str
    description: str = ""
    target: str = ""
    # seed: patch, branch_patch, memory, memory_distractors, specs, adrs, beads
    seed: dict[str, Any] = field(default_factory=dict)
    beads: list[dict[str, Any]] = field(default_factory=list)
    followups: bool = False
    checks: dict[str, Any] = field(default_factory=dict)  # keys owned by the scorer modules
    # opaque mapping passed through to the scorers (its keys are scorer-owned)
    planted: dict[str, Any] = field(default_factory=dict)
    scorers: list[str] = field(default_factory=list)
    path: Path | None = None  # fixture directory
    kind: str = ""  # "control" marks fixtures a suite's control block treats separately
    primary: str | None = None  # boolean metric that defines the fixture's primary outcome
    shows: dict[str, str] = field(default_factory=dict)  # what the task tests: {text, source}

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["path"] = str(self.path) if self.path is not None else None
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Fixture":
        kwargs = {f.name: data[f.name] for f in fields(cls) if f.name in data}
        if kwargs.get("path") is not None:
            kwargs["path"] = Path(kwargs["path"])
        return cls(**kwargs)


@dataclass
class RunSpec:
    """Everything needed to execute one run in a subprocess."""

    eval_id: str
    suite: str
    fixture_path: Path
    configuration: Configuration
    rep: int = 1
    results_dir: Path = Path("evals/results")
    keep_sandbox: bool = False
    cycle_cap: int = DEFAULT_CYCLE_CAP

    def to_dict(self) -> dict[str, Any]:
        return {
            "eval_id": self.eval_id,
            "suite": self.suite,
            "fixture_path": str(self.fixture_path),
            "configuration": self.configuration.to_dict(),
            "rep": self.rep,
            "results_dir": str(self.results_dir),
            "keep_sandbox": self.keep_sandbox,
            "cycle_cap": self.cycle_cap,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunSpec":
        return cls(
            eval_id=data["eval_id"],
            suite=data["suite"],
            fixture_path=Path(data["fixture_path"]),
            configuration=Configuration.from_dict(data["configuration"]),
            rep=int(data.get("rep", 1)),
            results_dir=Path(data.get("results_dir", "evals/results")),
            keep_sandbox=bool(data.get("keep_sandbox", False)),
            cycle_cap=int(data.get("cycle_cap", DEFAULT_CYCLE_CAP)),
        )


@dataclass
class RunResult:
    """Outcome of one run; serialised as run.json."""

    eval_id: str
    takt_commit: str
    config_name: str
    config_fingerprint: str
    suite: str
    fixture: str
    status: str = "ok"
    models: dict[str, str] = field(default_factory=dict)
    runner: str = "claude"
    rep: int = 1
    metrics: dict[str, Any] = field(default_factory=dict)
    artifact_path: str | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        if self.status not in RUN_STATUSES:
            raise ValueError(
                f"invalid RunResult status {self.status!r}; expected one of {', '.join(RUN_STATUSES)}"
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunResult":
        kwargs = {f.name: data[f.name] for f in fields(cls) if f.name in data}
        return cls(**kwargs)


@dataclass
class RunContext:
    """Inputs handed to scorers after a run."""

    fixture: Fixture
    configuration: Configuration
    trace_events: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # per bead id
    beads: dict[str, dict[str, Any]] = field(default_factory=dict)  # bead JSON by id
    handoffs: dict[str, dict[str, Any]] = field(default_factory=dict)  # handoff_summary by bead id
    telemetry: dict[str, Any] = field(default_factory=dict)
    final_diff_path: Path | None = None
    sandbox_path: Path | None = None  # only while the sandbox still exists
    hidden_check_results: dict[str, Any] = field(default_factory=dict)
    memory_after: list[dict[str, Any]] = field(default_factory=list)  # entries added during the run
    runner: str = "claude"
    run_dir: Path | None = None


@dataclass
class ScoreResult:
    """Metrics returned by one scorer (namespaced names, e.g. ``common.cost_usd``)."""

    scorer: str
    metrics: dict[str, bool | int | float | None] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"scorer": self.scorer, "metrics": dict(self.metrics)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScoreResult":
        return cls(scorer=data["scorer"], metrics=dict(data.get("metrics", {})))
