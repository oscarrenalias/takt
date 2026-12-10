"""Regression tests: planner cost is attributed; total_cost_usd reconciles with by_model."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from agent_takt.cli.commands.telemetry import aggregate_telemetry
from agent_takt.models import PlanChild, PlanProposal
from agent_takt.planner import PlanningService
from agent_takt.storage import RepositoryStorage

RepositoryStorage._auto_commit = False

from helpers import FakeRunner, OrchestratorTests as _Base  # noqa: E402


class PlannerCostTests(_Base):
    def _proposal(self, telemetry):
        return PlanProposal(
            epic_title="Epic", epic_description="d",
            feature=PlanChild(title="F", agent_type="developer", description="x"),
            telemetry=telemetry,
        )

    def test_planner_cost_is_persisted_and_reported(self) -> None:
        svc = PlanningService(self.storage, FakeRunner())
        created = svc.persist_plan(self._proposal(
            {"cost_usd": 1.25, "duration_ms": 900, "model": "claude-x", "num_turns": 3}
        ))
        epic = self.storage.load_bead(created[0])
        self.assertEqual(epic.metadata["telemetry"]["cost_usd"], 1.25)
        agg = aggregate_telemetry([epic], self.storage)
        self.assertEqual(agg["total_cost_usd"], 1.25)
        self.assertEqual(agg["by_model"]["claude-x"]["total_cost_usd"], 1.25)

    def test_no_telemetry_leaves_cost_none(self) -> None:
        svc = PlanningService(self.storage, FakeRunner())
        created = svc.persist_plan(self._proposal(None))
        epic = self.storage.load_bead(created[0])
        self.assertIsNone(aggregate_telemetry([epic], self.storage)["total_cost_usd"])

    def test_by_model_sums_to_total_with_multiple_attempts(self) -> None:
        bead = self.storage.create_bead(title="w", agent_type="developer", description="d")
        # Two attempts; bead metadata only reflects the latest (cost 2.0).
        for attempt, cost in ((1, 3.0), (2, 2.0)):
            self.storage.write_telemetry_artifact(
                bead_id=bead.bead_id, agent_type="developer", attempt=attempt,
                started_at="", finished_at="", outcome="completed",
                prompt_text=None, response_text=None, parsed_result=None,
                metrics={"model": "m1", "cost_usd": cost, "duration_ms": 10}, error=None,
            )
        bead.metadata["telemetry"] = {"cost_usd": 2.0, "model": "m1"}
        self.storage.save_bead(bead)
        # Bead with only metadata cost (no artifact).
        b2 = self.storage.create_bead(title="w2", agent_type="developer", description="d")
        b2.metadata["telemetry"] = {"cost_usd": 0.5}
        self.storage.save_bead(b2)
        agg = aggregate_telemetry([bead, b2], self.storage)
        self.assertAlmostEqual(
            sum(m["total_cost_usd"] for m in agg["by_model"].values()), agg["total_cost_usd"], places=4
        )
        self.assertEqual(agg["total_cost_usd"], 5.5)


if __name__ == "__main__":
    unittest.main()
