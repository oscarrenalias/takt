"""Shared fixtures for the eval harness tests (no real agents, no embedding model)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = REPO_ROOT / "tests"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))


class FakeSeeder:
    """MemorySeeder stand-in: records calls, never loads the embedding model."""

    def __init__(self) -> None:
        self.memory_calls: list[tuple[Path, list[dict[str, str]]]] = []
        self.index_calls: list[tuple[Path, Path]] = []

    def seed_memory(self, db_path, entries, model_cache_dir) -> None:
        self.memory_calls.append((Path(db_path), list(entries)))
        import sqlite3

        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS entries (id TEXT, text TEXT, namespace TEXT, source TEXT, created_at TEXT)"
        )
        for i, e in enumerate(entries):
            conn.execute(
                "INSERT INTO entries VALUES (?,?,?,?,?)",
                (f"seed-{i}", e["text"], e["namespace"], "eval-seed", "now"),
            )
        conn.commit()
        conn.close()

    def rebuild_index(self, root, db_path) -> None:
        self.index_calls.append((Path(root), Path(db_path)))


@pytest.fixture
def fake_seeder() -> FakeSeeder:
    return FakeSeeder()


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


def met_criteria(bead) -> list[dict]:
    return [
        {"index": i, "criterion": c, "status": "met", "evidence": "synthetic"}
        for i, c in enumerate(bead.acceptance_criteria)
    ]


def ok_result(bead):
    from agent_takt.models import AgentRunResult

    verdict = "approved" if bead.agent_type in {"review", "tester"} else ""
    return AgentRunResult(
        outcome="completed",
        summary="done",
        completed="done",
        verdict=verdict,
        criteria_status=met_criteria(bead),
    )


def _scripted_runner_class():
    from helpers import FakeRunner

    class ScriptedRunner(FakeRunner):
        """FakeRunner that answers every bead through ``respond(bead)``."""

        def __init__(self, respond=ok_result, file_writes=None, on_run=None) -> None:
            super().__init__()
            self.respond = respond
            self.file_writes = file_writes or {}
            self.on_run = on_run
            self.started: list[str] = []

        def run_bead(self, bead, **kwargs):
            self.started.append(bead.bead_id)
            self.results[bead.bead_id] = self.respond(bead)
            if self.file_writes:
                self.writes[bead.bead_id] = dict(self.file_writes)
            if self.on_run is not None:
                self.on_run(bead, kwargs["workdir"])
            return super().run_bead(bead, **kwargs)

    return ScriptedRunner


@pytest.fixture
def scripted_runner_cls():
    return _scripted_runner_class()


@pytest.fixture(scope="session")
def sample(tmp_path_factory) -> Path:
    """Synthetic results directory, generated once per session (read-only for tests)."""
    from evals.harness.sample_results import write_sample_results

    return write_sample_results(tmp_path_factory.mktemp("sample") / "E-sample", suites=("memory-usage",))


@pytest.fixture(scope="session")
def sample_multi(tmp_path_factory) -> Path:
    """Two-suite (smoke + memory-usage) synthetic results directory."""
    from evals.harness.sample_results import write_sample_results

    return write_sample_results(tmp_path_factory.mktemp("sample-multi") / "E-sample")


@pytest.fixture(scope="session")
def page(sample) -> str:
    """Rendered HTML report of ``sample``, rendered once per session."""
    from evals.harness import html_report

    return html_report.render_report_html(sample)


@pytest.fixture(scope="session")
def report_data(sample) -> dict:
    from evals.harness import reporting

    return reporting.build_report_data(sample)
