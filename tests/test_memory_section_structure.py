"""Locks in the top-placed Memory section of the five worker guardrail templates."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ("developer", "defect", "tester", "documentation", "review")
DIRS = (ROOT / "templates" / "agents", ROOT / "src" / "agent_takt" / "_data" / "templates" / "agents")


def _memory_section(text: str) -> str:
    parts = re.split(r"(?m)^(?=## )", text)
    return next(p for p in parts if p.startswith("## Memory"))


@pytest.mark.parametrize("directory", DIRS, ids=("source", "packaged"))
@pytest.mark.parametrize("agent", AGENTS)
def test_memory_is_first_section(agent: str, directory: Path) -> None:
    text = (directory / f"{agent}.md").read_text(encoding="utf-8")
    headings = re.findall(r"(?m)^## .*$", text)
    assert headings[0] == "## Memory"
    section = _memory_section(text)
    assert "MANDATORY FIRST STEP" in section
    assert "four searches" in section
    assert "three" not in section
    assert "<feature_root_id>" not in section
    assert 'feature:$AGENT_TAKT_FEATURE_ROOT_ID' in section
    assert section.count("$TAKT_CMD memory search") == 2
    assert section.count("$TAKT_CMD spec search") == 1
    assert section.count("$TAKT_CMD adr search") == 1
