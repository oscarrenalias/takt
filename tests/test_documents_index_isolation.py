"""Regression tests: test isolation, index pruning and stats counts."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_takt.documents import index

from test_documents_index import DocIndexBase, spec_text


class IsolationFixtureTests(unittest.TestCase):
    def test_autouse_fixture_redirects_agent_memory_db(self):
        env_db = os.environ.get("AGENT_MEMORY_DB")
        self.assertTrue(env_db)
        self.assertEqual(Path(env_db), index.document_index_db(Path(tempfile.gettempdir())))
        self.assertFalse(Path(env_db).exists())
        self.assertNotIn(os.path.join(".takt", "memory"), env_db)


class PruneTests(DocIndexBase):
    def _insert_row(self, doc_type, doc_id, path):
        index.ensure_index_schema(self.db)
        index.mark_stale(self.db, doc_type, doc_id, path, "draft", "t", [])

    def test_sync_prunes_rows_with_missing_or_outside_paths(self):
        self.write("specs/drafts/a.md", spec_text("spec-aaaa1111", "Alpha"))
        self._insert_row("spec", "spec-dead0001", "/var/folders/xx/T/tmpabc/specs/drafts/x.md")
        self._insert_row("spec", "spec-dead0002", self.root / "specs" / "drafts" / "gone.md")
        outside = Path(tempfile.mkdtemp()) / "o.md"
        outside.write_text("x", encoding="utf-8")
        self._insert_row("spec", "spec-dead0003", outside)
        r = index.sync_index(self.root, self.db, doc_types=("spec",), dry_run=True)
        self.assertEqual(r.removed, 3)
        r = index.sync_index(self.root, self.db, doc_types=("spec",))
        self.assertEqual((r.added, r.removed), (1, 3))
        ids = [x[0] for x in self.query("SELECT doc_id FROM doc_index_documents")]
        self.assertEqual(ids, ["spec-aaaa1111"])

    def test_reindex_cli_prunes_polluted_rows(self):
        import argparse
        from agent_takt.cli.doc_search import run_reindex

        self.write("specs/drafts/a.md", spec_text("spec-aaaa1111", "Alpha"))
        self._insert_row("spec", "spec-dead0001", "/var/folders/xx/T/tmpabc/x.md")
        args = argparse.Namespace(root=str(self.root), check=False)
        console = type("C", (), {"emit": lambda s, m: None, "error": lambda s, m: None})()
        with patch.dict(os.environ, {"AGENT_MEMORY_DB": str(self.db)}):
            self.assertEqual(run_reindex(args, console, "spec"), 0)
        ids = [x[0] for x in self.query("SELECT doc_id FROM doc_index_documents")]
        self.assertEqual(ids, ["spec-aaaa1111"])


class StatsCountTests(DocIndexBase):
    def test_document_counts_match_rows_per_type(self):
        index.ensure_index_schema(self.db)
        for i in range(5):
            self.write(f"specs/drafts/s{i}.md", spec_text(f"spec-0000000{i}", f"S{i}"))
        index.sync_index(self.root, self.db, doc_types=("spec",))
        index.mark_stale(self.db, "adr", "ADR-00000001", "/x/a.md", "approved", "A", [])
        index.mark_stale(self.db, "adr", "ADR-00000002", "/x/b.md", "approved", "B", [])
        stats = index.index_stats(self.db)
        self.assertEqual(stats["spec"]["documents"], 5)
        self.assertEqual(stats["adr"]["documents"], 2)
        self.assertEqual(stats["adr"]["stale"], 2)
        conn = sqlite3.connect(self.db)
        try:
            for t in ("spec", "adr"):
                n = conn.execute(
                    "SELECT COUNT(*) FROM doc_index_documents WHERE doc_type=?", (t,)
                ).fetchone()[0]
                self.assertEqual(stats[t]["documents"], n)
        finally:
            conn.close()
