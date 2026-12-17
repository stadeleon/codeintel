"""Tests of runtime_reads.py: reads whose target the test finds while running (2026-11-19).

The three blind spots that let regressions into `local` (memory impact-tests-blind-spot-app-introspection):
  1. guards walking the whole FastAPI app            -> rule kind `fastapi-app` (runtime-readers.json)
  2. targets lying as data in tests/mutants/mutants.mjs -> data-module pass
  3. a walk over the test's own directory (rglob)     -> AST evaluator, own directory allowed for walks
plus what the AST evaluator resolves that the regex pass did not (`parents[1]`, `m.VERSIONS`,
`from app.help import FAQ_FILE`, `pkgutil.iter_modules(pkg.__path__)`).

Run inside the graph image (see test_testlayer.py).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixture")
RULES = os.path.join(HERE, "fixture-runtime-readers.json")
sys.path.insert(0, os.path.dirname(HERE))

import runtime_reads  # noqa: E402
import testedges  # noqa: E402
from _reg import configure_fixture_layout  # noqa: E402


def setUpModule():
    configure_fixture_layout()


class WithRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = runtime_reads.load_rules(RULES)
        cls.res = testedges.extract(FIX, rules=cls.rules)
        cls.edges = {(t, k, g): cls.res.via.get((t, k, g)) for t, k, g, _ in cls.res.edges}

    def via(self, test, kind, target):
        self.assertIn((test, kind, target), self.edges, f"no edge {test} -> {kind}:{target}")
        return self.edges[(test, kind, target)]

    # 1. whole-app guards
    def test_route_walk_gets_rule_edges(self):
        for tgt, kind in (("api/app/routers", "dir"), ("api/app/schemas", "dir"), ("api/app/main.py", "file")):
            self.assertEqual(self.via("api/tests/test_routes_walk.py", kind, tgt), "rule:fastapi-app")

    def test_openapi_json_string_argument_is_detected(self):
        self.assertEqual(self.via("api/tests/test_openapi_doc.py", "dir", "api/app/routers"), "rule:fastapi-app")
        # the literal bound to a name first, then passed (test_docs_access: SPEC = "/openapi.json")
        self.assertEqual(self.via("api/tests/test_spec_constant.py", "dir", "api/app/routers"), "rule:fastapi-app")

    def test_prose_and_comments_do_not_trigger_a_rule(self):
        hits = {h[0] for h in self.res.rule_hits}
        self.assertNotIn("api/tests/test_mentions_only.py", hits)
        self.assertNotIn(("api/tests/test_mentions_only.py", "dir", "api/app/routers"), self.edges)

    def test_rule_selects_guard_for_router_change(self):
        sel = testedges.select(self.res.edges, ["api/app/routers/orders.py"], self.res.pattern)
        self.assertIn("api/tests/test_routes_walk.py", sel)
        self.assertIn("api/tests/test_openapi_doc.py", sel)
        self.assertIn("api/tests/test_imported_paths.py", sel)      # pkgutil.iter_modules(routers.__path__)
        sel = testedges.select(self.res.edges, ["api/app/schemas/new_model.py"], self.res.pattern)
        self.assertIn("api/tests/test_routes_walk.py", sel)          # a new schema file: directory edge

    def test_declared_test(self):
        self.assertEqual(self.via("api/tests/test_mentions_only.py", "dir", "api/app/content"), "declared")

    # 2. data module
    def test_mutants_data_module(self):
        self.assertEqual(self.via("frontend/tests/mutants-anchors.test.ts", "file", "frontend/src/lib/a.ts"),
                         "data-module:frontend/tests/mutants/mutants.mjs")
        sel = testedges.select(self.res.edges, ["frontend/src/lib/a.ts"])
        self.assertIn("frontend/tests/mutants-anchors.test.ts", sel)
        self.assertEqual(self.via("frontend/tests/mutants-anchors.test.ts", "file", "frontend/tests/mutants/mutants.mjs"),
                         "data-module:frontend/tests/mutants/mutants.mjs")
        # a path in a comment of the data module is prose: no edge to frontend/src/app
        self.assertNotIn(("frontend/tests/mutants-anchors.test.ts", "dir", "frontend/src/app"), self.edges)

    # 3. own directory and AST-resolved paths
    def test_own_directory_walk_is_an_edge_with_pattern(self):
        self.assertEqual(self.via("api/tests/test_own_dir_walk.py", "dir", "api/tests"), "ast-path")
        self.assertEqual(self.res.pattern[("api/tests/test_own_dir_walk.py", "dir", "api/tests")], "rglob:*.py")
        sel = testedges.select(self.res.edges, ["api/tests/test_orders_refund_cancel.py"], self.res.pattern)
        self.assertIn("api/tests/test_own_dir_walk.py", sel)
        sel = testedges.select(self.res.edges, ["api/tests/fixtures/data.json"], self.res.pattern)
        self.assertNotIn("api/tests/test_own_dir_walk.py", sel)     # the pattern narrows the directory

    def test_parents_index(self):
        # regex pass read `.parents[1]` as `.parent` (+ "s[1]"): api/tests, dropped as own directory
        self.assertEqual(self.via("api/tests/test_parents_index.py", "dir", "api/app"), "ast-path")

    def test_imported_module_constant_with_glob(self):
        key = ("api/tests/test_imported_paths.py", "dir", "api/alembic/versions")
        self.assertEqual(self.via(*key), "ast-path")
        self.assertEqual(self.res.pattern[key], "glob:001*.py")
        sel = testedges.select(self.res.edges, ["api/alembic/versions/001_other.py"], self.res.pattern)
        self.assertIn("api/tests/test_imported_paths.py", sel)        # a NEW matching file selects it
        sel = testedges.select(self.res.edges, ["api/alembic/versions/002_x.py"], self.res.pattern)
        self.assertNotIn("api/tests/test_imported_paths.py", sel)

    def test_imported_name_from_app(self):
        self.assertEqual(self.via("api/tests/test_imported_paths.py", "file", "api/app/content/faq.json"),
                         "ast-path")

    def test_package_walk(self):
        self.assertEqual(self.via("api/tests/test_imported_paths.py", "dir", "api/app/routers"), "ast-path")

    def test_counts(self):
        self.assertGreater(self.res.runtime["rule:fastapi-app"], 0)
        self.assertGreater(self.res.runtime["ast_path"], 0)
        self.assertGreater(self.res.runtime["data_module"], 0)
        self.assertEqual(self.res.unresolved, [])
        self.assertNotIn("api/tests/test_own_dir_walk.py", self.res.no_literal)


class WithoutRules(unittest.TestCase):
    def test_no_rules_no_rule_edges(self):
        res = testedges.extract(FIX)
        self.assertFalse(any(v.startswith("rule:") for v in res.via.values()))
        # AST and data-module passes do not depend on the rules file
        self.assertIn(("frontend/tests/mutants-anchors.test.ts", "file", "frontend/src/lib/a.ts"),
                      {(t, k, g) for t, k, g, _ in res.edges})


class Rules(unittest.TestCase):
    def _load(self, data):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(data, fh)
        return runtime_reads.load_rules(fh.name)

    def test_absent_file_is_empty(self):
        r = runtime_reads.load_rules(os.path.join(HERE, "nope.json"))
        self.assertEqual((r["kinds"], r["tests"], r["sha256"]), ({}, [], ""))

    def test_reason_required_everywhere(self):
        base = {"version": 1, "kinds": {"k": {"reason": "r", "calls": [{"name": "f", "why": "w"}],
                                               "reads": [{"path": "api", "why": "w"}]}}}
        self._load(base)
        for broken in (
            {"version": 1, "kinds": {"k": {"calls": [{"name": "f", "why": "w"}], "reads": [{"path": "a", "why": "w"}]}}},
            {"version": 1, "kinds": {"k": {"reason": "r", "calls": [{"name": "f"}], "reads": [{"path": "a", "why": "w"}]}}},
            {"version": 1, "kinds": {"k": {"reason": "r", "calls": [{"name": "f", "why": "w"}], "reads": [{"path": "a"}]}}},
            {"version": 1, "kinds": {"k": {"reason": "r", "reads": [{"path": "a", "why": "w"}]}}},
            {"version": 1, "tests": [{"test": "t", "reads": [{"path": "a", "why": "w"}]}]},
            {"version": 1, "kinds": {"k": {**base["kinds"]["k"], "exclude": [{"test": "t"}]}}},
            {"version": 2},
        ):
            with self.assertRaises(runtime_reads.RulesError, msg=json.dumps(broken)):
                self._load(broken)

    def test_unresolved_rule_target_is_reported(self):
        r = self._load({"version": 1, "kinds": {"fastapi-app": {
            "service": "api", "reason": "r", "calls": [{"name": "all_routes", "why": "w"}],
            "reads": [{"path": "api/app/routerz", "why": "typo"}]}}})
        res = testedges.extract(FIX, rules=r)
        self.assertIn(("kind:fastapi-app", "api/app/routerz", ""), res.unresolved)

    def test_exclude(self):
        r = self._load({"version": 1, "kinds": {"fastapi-app": {
            "service": "api", "reason": "r", "calls": [{"name": "all_routes", "why": "w"}],
            "reads": [{"path": "api/app/routers", "why": "w"}],
            "exclude": [{"test": "api/tests/test_routes_walk.py", "why": "fixture"}]}}})
        res = testedges.extract(FIX, rules=r)
        self.assertNotIn("api/tests/test_routes_walk.py", {h[0] for h in res.rule_hits})


class Patterns(unittest.TestCase):
    def test_pattern_matches(self):
        m = runtime_reads.pattern_matches
        self.assertTrue(m("", "api/tests", "api/tests/x/y.json"))
        self.assertTrue(m("rglob:*.py", "api/tests", "api/tests/alerts/test_a.py"))
        self.assertFalse(m("rglob:*.py", "api/tests", "api/tests/a.json"))
        self.assertTrue(m("glob:*.py", "api/alembic/versions", "api/alembic/versions/150_x.py"))
        self.assertFalse(m("glob:*.py", "api/alembic/versions", "api/alembic/versions/sub/150_x.py"))
        self.assertTrue(m("glob:Dockerfile*|glob:*.yml", "api", "api/Dockerfile.test"))
        self.assertFalse(m("glob:Dockerfile*", "api", "api/app/main.py"))
        self.assertFalse(m("", "api/tests", "api/testsuite/x.py"))


if __name__ == "__main__":
    unittest.main()
