"""Regression: worker prompts honour common.templates_dir (absolute and relative)."""
from __future__ import annotations

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from agent_takt.config import default_config
from agent_takt.models import Bead
from agent_takt.prompts import build_worker_prompt
from agent_takt.runner import ClaudeCodeAgentRunner, CodexAgentRunner

MARKER = "DISTINCTIVE-GUARDRAIL-MARKER-7f3a"


def _bead() -> Bead:
    return Bead(bead_id="B-tdir0001", title="t", agent_type="developer", description="d",
                feature_root_id="B-tdir0001")


class TemplatesDirTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.root = self.base / "repo"
        self.root.mkdir()
        # Default dir exists but holds different text: must not be consulted.
        (self.root / "templates" / "agents").mkdir(parents=True)
        (self.root / "templates" / "agents" / "developer.md").write_text("DEFAULT-DIR-TEXT")

    def _custom(self, path: Path) -> Path:
        path.mkdir(parents=True)
        (path / "developer.md").write_text(f"{MARKER}\n")
        return path

    def test_absolute_templates_dir(self):
        custom = self._custom(self.base / "elsewhere" / "agents")
        prompt = build_worker_prompt(_bead(), [], self.root, templates_dir=str(custom))
        self.assertIn(MARKER, prompt)
        self.assertNotIn("DEFAULT-DIR-TEXT", prompt)

    def test_absolute_templates_dir_without_default_dir(self):
        (self.root / "templates" / "agents" / "developer.md").unlink()
        custom = self._custom(self.base / "elsewhere" / "agents")
        prompt = build_worker_prompt(_bead(), [], self.root, templates_dir=str(custom))
        self.assertIn(MARKER, prompt)

    def test_relative_templates_dir_resolves_against_root(self):
        self._custom(self.root / "custom" / "guards")
        prompt = build_worker_prompt(_bead(), [], self.root, templates_dir="custom/guards")
        self.assertIn(MARKER, prompt)
        self.assertNotIn("DEFAULT-DIR-TEXT", prompt)

    def _run(self, runner_cls, backend_attr: str, templates_dir: str) -> str:
        config = dataclasses.replace(default_config(), templates_dir=templates_dir)
        runner = runner_cls(config)
        captured: dict = {}

        def fake(prompt, **kw):
            captured["prompt"] = prompt
            raise RuntimeError("stop")

        with patch.object(runner, backend_attr, side_effect=fake):
            try:
                runner.run_bead(_bead(), workdir=self.root, context_paths=[])
            except RuntimeError:
                pass
        return captured["prompt"]

    def test_codex_runner_uses_configured_dir(self):
        custom = self._custom(self.base / "abs" / "agents")
        self.assertIn(MARKER, self._run(CodexAgentRunner, "_exec_json", str(custom)))

    def test_claude_runner_uses_configured_dir(self):
        custom = self._custom(self.base / "abs" / "agents")
        self.assertIn(MARKER, self._run(ClaudeCodeAgentRunner, "_exec_json_with_response", str(custom)))

    def test_runner_relative_dir(self):
        self._custom(self.root / "rel" / "agents")
        self.assertIn(MARKER, self._run(CodexAgentRunner, "_exec_json", "rel/agents"))
        self.assertIn(MARKER, self._run(ClaudeCodeAgentRunner, "_exec_json_with_response", "rel/agents"))


if __name__ == "__main__":
    unittest.main()
