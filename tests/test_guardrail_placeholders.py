"""Regression: guardrail placeholders must be substituted at load time."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml

from agent_takt.config import CommonConfig, default_config, load_config
from agent_takt.models import Bead
from agent_takt.onboarding import InitAnswers, generate_config_yaml
from agent_takt.prompts import (
    apply_guardrail_placeholders,
    build_worker_prompt,
    load_guardrail_template,
)
from agent_takt.skills import prepare_isolated_execution_root

REPO = Path(__file__).resolve().parent.parent


def _bead() -> Bead:
    return Bead(bead_id="B-test0001", title="t", agent_type="developer", description="d")


class ApplyPlaceholdersTests(unittest.TestCase):
    def test_substitutes_from_config(self):
        cfg = CommonConfig(test_command="pytest", language="Python", build_check_command="py_compile")
        out = apply_guardrail_placeholders("{{LANGUAGE}} | {{TEST_COMMAND}} | {{BUILD_CHECK_COMMAND}}", cfg)
        self.assertEqual(out, "Python | pytest | py_compile")

    def test_neutral_fallbacks(self):
        for cfg in (None, CommonConfig()):
            out = apply_guardrail_placeholders("{{LANGUAGE}} | {{TEST_COMMAND}} | {{BUILD_CHECK_COMMAND}}", cfg)
            self.assertEqual(
                out, "code | the project test command | the project's quick syntax or compile check"
            )

    def test_already_substituted_unchanged(self):
        self.assertEqual(apply_guardrail_placeholders("run pytest", CommonConfig(test_command="x")), "run pytest")


class WorkerPromptTests(unittest.TestCase):
    def test_worker_prompt_substituted(self):
        cfg = CommonConfig(test_command="pytest -q", language="Python", build_check_command="py_compile")
        prompt = build_worker_prompt(_bead(), [], REPO, common_config=cfg)
        self.assertNotIn("{{", prompt)
        self.assertIn("py_compile", prompt)

    def test_worker_prompt_fallbacks(self):
        prompt = build_worker_prompt(_bead(), [], REPO)
        self.assertNotIn("{{", prompt)
        self.assertIn("the project's quick syntax or compile check", prompt)

    def test_load_guardrail_template_substitutes(self):
        _, text = load_guardrail_template("developer", root=REPO, common_config=CommonConfig(language="Go"))
        self.assertNotIn("{{", text)


class ClaudeMdTests(unittest.TestCase):
    def _generate(self, config) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            ws = Path(tmp) / "ws"
            ws.mkdir()
            exec_root, _ = prepare_isolated_execution_root(
                orchestrator_state_dir=state,
                catalog_repo_root=REPO,
                workspace_repo_root=ws,
                bead=_bead(),
                config=config,
                runner_backend="claude",
            )
            return (exec_root / "CLAUDE.md").read_text(encoding="utf-8")

    def test_claude_md_substituted(self):
        base = default_config()
        from dataclasses import replace
        cfg = replace(base, common=CommonConfig(language="Rust", build_check_command="cargo check", test_command="cargo test"))
        text = self._generate(cfg)
        self.assertNotIn("{{", text)
        self.assertIn("cargo check", text)

    def test_claude_md_fallbacks(self):
        text = self._generate(default_config())
        self.assertNotIn("{{", text)
        self.assertIn("the project's quick syntax or compile check", text)


class ConfigAndInitTests(unittest.TestCase):
    def test_defaults_none(self):
        self.assertIsNone(default_config().common.language)
        self.assertIsNone(default_config().common.build_check_command)

    def test_load_config_reads_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".takt").mkdir()
            (root / ".takt" / "config.yaml").write_text(
                "common:\n  language: Go\n  build_check_command: go build ./...\n"
            )
            cfg = load_config(root)
            self.assertEqual(cfg.common.language, "Go")
            self.assertEqual(cfg.common.build_check_command, "go build ./...")

    def test_init_writes_keys(self):
        answers = InitAnswers(runner="claude", max_workers=1, language="TypeScript/Node.js",
                              test_command="npm test", build_check_command="tsc --noEmit")
        data = yaml.safe_load(generate_config_yaml(answers))
        self.assertEqual(data["common"]["language"], "TypeScript/Node.js")
        self.assertEqual(data["common"]["build_check_command"], "tsc --noEmit")
        self.assertEqual(data["common"]["test_command"], "npm test")


if __name__ == "__main__":
    unittest.main()
