"""Tests of the test-selection layer (testedges, cleanup_registry, scip2kuzu, graph_mcp tools).

Run inside the graph image (stdlib unittest, no extra deps):
  docker run --rm --network none -v <overlay>/services/graph/server/tests:/opt/graph/tests:ro \
    --entrypoint python codeintel-graph:scip2kuzu-3 -m unittest discover -s /opt/graph/tests -v
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixture")
RULES = os.path.join(HERE, "fixture-runtime-readers.json")
sys.path.insert(0, os.path.dirname(HERE))

import cleanup_registry  # noqa: E402
import runtime_reads  # noqa: E402
import scip_pb2  # noqa: E402
import testedges  # noqa: E402
from _reg import configure_fixture_layout, fixture_layout, registry as _registry  # noqa: E402


def setUpModule():
    configure_fixture_layout()

PKG = "scip-python python api 0 "


def _sym(desc: str) -> str:
    return PKG + desc


def _occ(doc, sym, line, c0, c1, roles=0, enc=None):
    o = doc.occurrences.add()
    o.symbol, o.symbol_roles = sym, roles
    o.range.extend([line, c0, c1])
    if enc:
        o.enclosing_range.extend(enc)


def _api_index(path: str) -> None:
    ix = scip_pb2.Index()
    ix.metadata.tool_info.name, ix.metadata.tool_info.version = "fixture", "0"
    d = ix.documents.add()
    d.relative_path, d.language = "app/services/poller.py", "python"
    own, run = _sym("`app.services.poller`/open_own_connection()."), _sym("`app.services.poller`/run_check().")
    _occ(d, own, 0, 4, 23, 1, [0, 0, 1, 30])
    _occ(d, run, 4, 4, 13, 1, [4, 0, 5, 33])
    _occ(d, own, 5, 11, 30)
    t = ix.documents.add()
    t.relative_path, t.language = "tests/test_check_registry.py", "python"
    tp = _sym("`tests.test_check_registry`/test_check().")
    _occ(t, run, 0, 33, 42)                      # module-level import use
    _occ(t, tp, 3, 4, 14, 1, [3, 0, 4, 22])
    _occ(t, run, 4, 11, 20)
    with open(path, "wb") as fh:
        fh.write(ix.SerializeToString())


class TextEdges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = testedges.extract(FIX)
        cls.edges = {(t, k, g) for t, k, g, _ in cls.res.edges}

    def test_python_folded_path_and_repo_mount(self):
        self.assertIn(("api/tests/test_reads_faq.py", "file", "api/app/content/faq.json"), self.edges)
        self.assertIn(("api/tests/test_reads_faq.py", "file", "frontend/src/lib/a.ts"), self.edges)

    def test_python_glob_on_root_variable_gives_root_dir(self):
        self.assertIn(("api/tests/test_reads_faq.py", "dir", "api"), self.edges)

    def test_ts_url_and_join_folding(self):
        self.assertIn(("frontend/tests/walk.test.ts", "dir", "frontend/src"), self.edges)
        self.assertIn(("frontend/tests/walk.test.ts", "file", "frontend/src/app/page.tsx"), self.edges)

    def test_go_join_relative_to_package(self):
        self.assertIn(("gateway/internal/x/x_test.go", "file", "contracts/c.json"), self.edges)

    def test_noise_is_ignored_not_a_gap(self):
        gaps = {g for t, k, g in self.edges if k == "gap"}
        self.assertEqual(gaps, {"lib/not-yet.ts"})
        for reason in ("mime", "cidr-or-ip", "package-or-word", "css-class", "bare-extension"):
            self.assertGreater(self.res.ignored[reason], 0, reason)

    def test_select(self):
        sel = testedges.select(self.res.edges, ["frontend/src/components/new.tsx"])
        self.assertIn("frontend/tests/walk.test.ts", sel)
        self.assertNotIn("api/tests/test_reads_faq.py", sel)
        sel = testedges.select(self.res.edges, ["frontend/src/lib/not-yet.ts"])
        self.assertIn("api/tests/test_reads_faq.py", sel)


class Registry(unittest.TestCase):
    def test_load_v1(self):
        r = cleanup_registry.load(os.path.join(FIX, "api/tests/cleanup_registry.json"))
        self.assertEqual((r.version, r.default_mode, len(r.sites), len(r.tests)), (1, "delete_touched", 2, 1))
        e = r.tests[0]
        self.assertEqual((e.test_file, e.mode, e.tables), ("api/tests/test_check_registry.py", "truncate_all",
                                                           ["items", "messages"]))
        self.assertEqual(r.tables["items"]["triggers"], ["trg_items_del"])

    def test_qualname_split(self):
        self.assertEqual(cleanup_registry.symbol_candidates("app.services.c.Cls._process", "app.services.c"),
                         [("api/app/services/c.py", ["Cls", "_process"]),
                          ("api/app/services/c/__init__.py", ["Cls", "_process"])])
        self.assertEqual(cleanup_registry.symbol_candidates("app.x.f")[0], ("api/app/x.py", ["f"]))

    def test_same_symbol_twice_is_one_site(self):
        # registry 0dee3ec0: health_rules.evaluate opens InternalSessionLocal AND internal_engine
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write('{"version": 1, "own_connection_sites": ['
                     '{"module": "app.x", "symbol": "app.x.f", "opens": "app.database.InternalSessionLocal"},'
                     '{"module": "app.x", "symbol": "app.x.f", "opens": "app.database.internal_engine"},'
                     '{"module": "app.x", "symbol": "app.x.f", "opens": "app.database.internal_engine"}]}')
        r = cleanup_registry.load(fh.name)
        self.assertEqual([(x.symbol, x.opens) for x in r.sites],
                         [("app.x.f", "app.database.InternalSessionLocal, app.database.internal_engine")])

    def test_rejects_unknown_version(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write('{"version": 2}')
        with self.assertRaises(ValueError):
            cleanup_registry.load(fh.name)


class GraphTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="cg-test-")
        scip = os.path.join(cls.tmp, "api.scip")
        _api_index(scip)
        sha = "f" * 40
        os.makedirs(os.path.join(cls.tmp, "demo", sha))   # per-project layout <db>/<project>/<sha>
        layout = os.path.join(cls.tmp, "layout.json")   # what bin/projects.sh layout <project> gives reindex.sh
        with open(layout, "w") as fh:
            json.dump(fixture_layout(), fh)
        import scip2kuzu
        rc = scip2kuzu.main(["scip2kuzu", "--src", FIX, "--layout-file", layout, "--cleanup-registry",
                             os.path.join(FIX, "api/tests/cleanup_registry.json"), "--runtime-readers", RULES,
                             os.path.join(cls.tmp, "demo", sha, "graph.kuzu"), sha, "fixture", f"api={scip}"])
        assert rc == 0
        with open(os.path.join(cls.tmp, "demo", "CURRENT"), "w") as fh:
            fh.write(sha)
        os.environ["CGC_DB_ROOT"] = cls.tmp
        import graph_mcp
        cls.g = importlib.reload(graph_mcp)
        cls.g.REG = _registry()

    def test_graph_info_counts(self):
        info = self.g.graph_info(project="demo")
        self.assertEqual(info["graph_schema"], "5")
        self.assertIn("test_depends_on_connection=2", info["test_edges"])   # depth 1 (tests[] reason) + depth 2 (walk)
        self.assertIn("sites=2 sites_resolved=1", info["cleanup_registry"])

    def test_by_symbol_of_file(self):
        r = self.g.tests_for_change(["api/app/services/poller.py"], project="demo")
        files = {t["file"]: t["reasons"] for t in r["tests"]}
        self.assertIn("api/tests/test_check_registry.py", files)
        self.assertTrue(any(x.startswith("symbol:") for x in files["api/tests/test_check_registry.py"]))
        self.assertTrue(any(x.startswith("connection:") for x in files["api/tests/test_check_registry.py"]))
        self.assertIn("api/tests/test_reads_faq.py", files)          # glob over app/services via API_ROOT

    def test_project_is_required(self):
        # no default project: omitting it is an error that lists the registered projects
        for call in (lambda: self.g.graph_info(), lambda: self.g.tests_for_change(["api/app/services/poller.py"]),
                     lambda: self.g.cypher("MATCH (f:File) RETURN count(f) AS n"), lambda: self.g.cleanup_registry_for()):
            with self.assertRaises(ValueError) as cm:
                call()
            self.assertIn("project is required; registered: demo", str(cm.exception))
        r = self.g.tests_for_change(["api/app/services/poller.py"], project="demo")
        self.assertEqual(r["project"], "demo")

    def test_stale_warning_in_results(self):
        git = tempfile.mkdtemp(prefix="cg-git-")
        os.makedirs(os.path.join(git, "demo", "git", "refs", "heads"))
        saved = self.g.REPOS_ROOT
        self.g.REPOS_ROOT = git
        try:
            with open(os.path.join(git, "demo", "git", "refs", "heads", "local"), "w") as fh:
                fh.write("e" * 40)
            r = self.g.tests_for_change(["api/app/services/poller.py"], project="demo")
            self.assertTrue(r["freshness"]["stale"])
            self.assertTrue(r["warning"].startswith("GRAPH IS STALE"))
            self.assertEqual(list(r)[0], "warning")
            self.assertTrue(self.g.graph_info(project="demo")["stale"])
            self.assertIn("GRAPH IS STALE", self.g.cleanup_registry_for(project="demo", file="api/app/services/poller.py")["warning"])
            with open(os.path.join(git, "demo", "git", "refs", "heads", "local"), "w") as fh:
                fh.write("f" * 40)
            r = self.g.tests_for_change(["api/app/services/poller.py"], project="demo")
            self.assertFalse(r["freshness"]["stale"])
            self.assertNotIn("GRAPH IS STALE", r.get("warning", ""))
            self.assertFalse(self.g.graph_info(project="demo")["stale"])
        finally:
            self.g.REPOS_ROOT = saved

    def test_by_text_read(self):
        r = self.g.tests_for_change(["contracts/c.json"], project="demo")
        self.assertEqual([t["file"] for t in r["tests"]], ["gateway/internal/x/x_test.go"])
        r = self.g.tests_for_change(["frontend/src/new/thing.tsx"], project="demo")
        self.assertEqual(r["not_in_graph"], ["frontend/src/new/thing.tsx"])
        self.assertIn("frontend/tests/walk.test.ts", [t["file"] for t in r["tests"]])

    def test_cleanup_registry_for(self):
        r = self.g.cleanup_registry_for(project="demo", symbol="open_own_connection")
        self.assertEqual(len(r["sites"]), 1)
        site = r["sites"][0]
        self.assertEqual(site["opens"], "app.database.SessionLocal")
        self.assertEqual([(t["test"], t["depth"]) for t in site["tests"]], [("api/tests/test_check_registry.py", 0)])
        self.assertEqual([(x["test"], x["mode"]) for x in r["listed_tests"]],
                         [("tests/test_check_registry.py::test_check", "truncate_all")])
        self.assertEqual(r["tables_not_default"][0]["table"], "items")
        self.assertEqual(self.g.cleanup_registry_for(project="demo", file="api/app/services/poller.py")["sites"][0]["site"],
                         "app.services.poller.open_own_connection")
        self.assertEqual([g["site"] for g in self.g.cleanup_registry_for(project="demo", symbol="func")["unresolved_sites"]],
                         ["app.services.missing.func"])
        summary = self.g.cleanup_registry_for(project="demo")
        self.assertEqual({m["mode"] for m in summary["modes"]}, {"delete_touched", "truncate_all"})
        self.assertEqual([(s["site"], s["tests"]) for s in summary["sites"] if s["resolved"]],
                         [("app.services.poller.open_own_connection", 1)])

    def test_walk_depth_without_listing(self):
        rows = self.g._rows(self.g._project("demo"), "MATCH (t:File)-[e:TEST_DEPENDS_ON_CONNECTION]->(s:Symbol) "
                            "RETURN e.depth AS d, e.via AS via ORDER BY d")
        self.assertEqual([(r["d"], r["via"]) for r in rows],
                         [(0, "registry tests[] reason"), (2, "run_check -> open_own_connection")])

    def test_runtime_reads_in_tests_for_change(self):
        info = self.g.graph_info(project="demo")
        self.assertIn("rule:fastapi-app=", info["text_edges_by_via"])
        self.assertIn("kinds=fastapi-app", info["runtime_readers"])
        r = self.g.tests_for_change(["api/app/routers/orders.py"], project="demo")
        files = {t["file"]: t["reasons"] for t in r["tests"]}
        self.assertIn("reads-dir:api/app/routers (via rule:fastapi-app)", files["api/tests/test_routes_walk.py"])
        r = self.g.tests_for_change(["api/tests/test_orders_refund_cancel.py"], project="demo")
        files = {t["file"]: t["reasons"] for t in r["tests"]}
        self.assertIn("reads-dir:api/tests rglob:*.py (via ast-path)", files["api/tests/test_own_dir_walk.py"])
        # a router change selects the helper _routes.py; the own-directory walker must not follow it
        r = self.g.tests_for_change(["api/app/routers/orders.py"], project="demo")
        self.assertNotIn("api/tests/test_own_dir_walk.py", [t["file"] for t in r["tests"]])
        r = self.g.tests_for_change(["api/tests/fixtures/x.json"], project="demo")
        self.assertNotIn("api/tests/test_own_dir_walk.py", [t["file"] for t in r["tests"]])
        r = self.g.tests_for_change(["frontend/src/lib/a.ts"], project="demo")
        self.assertIn("frontend/tests/mutants-anchors.test.ts", [t["file"] for t in r["tests"]])

    def test_http_route_callers(self):
        self.assertIn("test_calls_route=", self.g.graph_info(project="demo")["test_edges"])
        self.assertIn("routes=12", self.g.graph_info(project="demo")["http_routes"])
        r = self.g.tests_for_change(["api/app/routers/extras.py"], project="demo")
        files = {t["file"]: t["reasons"] for t in r["tests"]}
        self.assertEqual(files["api/tests/test_http_calls.py"],
                         ["calls-route:api/app/routers/extras.py (via http:DELETE /api/extras/v2/closed, "
                          "http:GET /api/extras/v2/inner/deep/{item_id}, http:WS /ws/stream)"])
        self.assertNotIn("api/tests/test_http_constants.py", files)
        r = self.g.tests_for_change(["api/app/routers/orders.py"], project="demo")
        self.assertIn("e2e/test_e2e_orders.py", [t["file"] for t in r["tests"]])
        r = self.g.tests_for_change(["api/app/routers/extras.py"], project="demo", http=False)
        self.assertNotIn("api/tests/test_http_calls.py", [t["file"] for t in r["tests"]])

    def test_change_lists_cleanup_site(self):
        r = self.g.tests_for_change(["api/app/services/poller.py"], project="demo")
        self.assertEqual([x["site"] for x in r["cleanup_sites_changed"]], ["app.services.poller.open_own_connection"])


if __name__ == "__main__":
    unittest.main()
