"""Shared pytest fixtures."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_agent_memory_db(monkeypatch, tmp_path_factory):
    """Point AGENT_MEMORY_DB at a throwaway path so no test touches the real memory.db.

    Worker subprocesses export AGENT_MEMORY_DB pointing at the main checkout DB;
    without this, tests that sync/mark the document index would write into it.
    Tests that need a specific DB override the variable themselves.
    """
    db = tmp_path_factory.mktemp("agent-memory-isolated") / "memory.db"
    monkeypatch.setenv("AGENT_MEMORY_DB", str(db))
