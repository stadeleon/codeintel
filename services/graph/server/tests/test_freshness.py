"""Freshness of the graph against `local` (graph_info.stale, tests_for_change warning), 2026-11-19.

Run inside the graph image together with the other tests:
  docker run --rm --network none -v <overlay>/services/graph/server/tests:/opt/graph/tests:ro \
    --entrypoint python codeintel-graph:scip2kuzu-2 -m unittest discover -s /opt/graph/tests -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import graph_mcp  # noqa: E402
from _reg import registry  # noqa: E402

G, L = "a" * 40, "b" * 40


def _iso(delta_s: int = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=delta_s)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Freshness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cg-fresh-")
        self.db = os.path.join(self.tmp, "db"); os.makedirs(os.path.join(self.db, "demo"))
        self.repos = os.path.join(self.tmp, "repos")
        self.git = os.path.join(self.repos, "demo", "git"); os.makedirs(os.path.join(self.git, "refs", "heads"))
        self.status_root = os.path.join(self.tmp, "status")
        os.makedirs(os.path.join(self.status_root, "demo"))
        self.status = os.path.join(self.status_root, "demo", "status.json")
        self._saved = (graph_mcp.DB_ROOT, graph_mcp.REPOS_ROOT, graph_mcp.STATUS_ROOT, graph_mcp.REG)
        graph_mcp.DB_ROOT, graph_mcp.REPOS_ROOT, graph_mcp.STATUS_ROOT = self.db, self.repos, self.status_root
        graph_mcp.REG = registry()
        self.P = graph_mcp._project("demo")
        self._write(os.path.join(self.db, "demo", "CURRENT"), G)

    def tearDown(self):
        graph_mcp.DB_ROOT, graph_mcp.REPOS_ROOT, graph_mcp.STATUS_ROOT, graph_mcp.REG = self._saved

    def _write(self, p, s):
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(s)

    def _local(self, sha):
        self._write(os.path.join(self.git, "refs", "heads", "local"), sha + "\n")

    def _status(self, **kw):
        d = {"updated_at": _iso(), "graph_sha": G, "local_sha": L, "behind_commits": 3,
             "consecutive_failures": 0, "last_success_at": _iso(3600), "last_error": None}
        d.update(kw)
        self._write(self.status, json.dumps(d))

    def test_fresh(self):
        self._local(G); self._status(local_sha=G, behind_commits=0)
        fr = graph_mcp._freshness(self.P)
        self.assertFalse(fr["stale"])
        self.assertTrue(fr["watcher_alive"])
        self.assertEqual(fr["behind_local"], {"sha": G, "commits": 0})
        self.assertIsNone(graph_mcp._stale_warning(fr))

    def test_stale_pending_live_local(self):
        # local moved; the watcher has not run since (its status still describes G..G)
        self._local(L); self._status(local_sha=G, behind_commits=0)
        fr = graph_mcp._freshness(self.P)
        self.assertTrue(fr["stale"])
        self.assertIsNone(fr["behind_local"]["commits"])          # watcher's count is for another pair
        self.assertIn("pending", fr["reason"])
        self.assertIn("GRAPH IS STALE", graph_mcp._stale_warning(fr))

    def test_stale_failing(self):
        self._local(L); self._status(consecutive_failures=4, last_error="rc=137 (killed, OOM?): x")
        fr = graph_mcp._freshness(self.P)
        self.assertTrue(fr["stale"])
        self.assertEqual(fr["consecutive_failures"], 4)
        self.assertEqual(fr["behind_local"], {"sha": L, "commits": 3})
        self.assertIn("reindex failing", fr["reason"])
        self.assertIn("3 commits behind", graph_mcp._stale_warning(fr))

    def test_packed_ref(self):
        self._write(os.path.join(self.git, "packed-refs"), f"# pack-refs\n{L} refs/heads/local\n")
        self.assertEqual(graph_mcp._local_sha(self.P), L)

    def test_unknown_local_is_stale(self):
        self._status()
        fr = graph_mcp._freshness(self.P)
        self.assertTrue(fr["stale"])
        self.assertIn("unknown", fr["reason"])

    def test_silent_watcher(self):
        self._local(G); self._status(local_sha=G, updated_at=_iso(3 * 3600))
        fr = graph_mcp._freshness(self.P)
        self.assertFalse(fr["stale"])
        self.assertFalse(fr["watcher_alive"])
        self.assertIn("silent", graph_mcp._stale_warning(fr))

    def test_no_status_file(self):
        self._local(L)
        fr = graph_mcp._freshness(self.P)
        self.assertTrue(fr["stale"])
        self.assertFalse(fr["watcher_alive"])
        self.assertIn("watcher silent", fr["reason"])


if __name__ == "__main__":
    unittest.main()
