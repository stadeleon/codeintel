"""Tests of http_routes.py: route table of the app + test URL templates -> TEST_CALLS_ROUTE (2026-11-19).

Run inside the graph image (see test_testlayer.py).
"""
from __future__ import annotations

import ast
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixture")
RULES = os.path.join(HERE, "fixture-runtime-readers.json")
sys.path.insert(0, os.path.dirname(HERE))

import http_routes  # noqa: E402
import runtime_reads  # noqa: E402
import testedges  # noqa: E402
from _reg import configure_fixture_layout  # noqa: E402


def setUpModule():
    configure_fixture_layout()


def _table():
    repo = testedges.scan_repo(FIX)
    pp = runtime_reads.PyPaths(FIX, repo.files)
    return pp, http_routes.RouteTable(pp, "api/app/main.py", "app")


class Table(unittest.TestCase):
    def test_routes_in_registration_order(self):
        _, t = _table()
        got = [(",".join(sorted(r.methods)), r.template, r.file.split("/")[-1], r.endpoint) for r in t.routes]
        self.assertEqual(got, [
            ("GET", "/openapi.json", "main.py", "openapi_json"),           # constant path
            ("GET", "/api/orders", "orders.py", "orders"),
            ("GET", "/api/groups/stats", "groups.py", "stats"),
            ("GET", "/api/groups/{group_id}", "groups.py", "get_group"),
            ("POST", "/api/groups/{group_id}/members", "groups.py", "add_member"),
            ("POST", "/api/groups/actions/repair/apply", "groups.py", "apply_action"),  # imported constant
            ("DELETE", "/api/groups/{group_id}", "groups.py", "delete_group"),
            ("GET,POST", "/api/extras/v2/any", "extras.py", "any_method"),  # APIRouter(prefix=) + api_route
            ("DELETE", "/api/extras/v2/closed", "extras.py", "closed"),     # add_api_route
            ("GET", "/api/extras/v2/inner/deep/{item_id}", "extras.py", "deep"),  # nested include_router
            ("WS", "/ws/stream", "extras.py", "stream"),                    # imported router name
            ("GET", "/health", "main.py", "health"),                        # after the includes
        ])
        self.assertEqual(t.problems, [])

    def test_match_is_exact_and_ordered(self):
        _, t = _table()
        m = lambda p, meth="*": (t.match(p, meth) or http_routes.Route(0, frozenset(), "-", None, "", "", 0)).template
        self.assertEqual(m("/api/groups/stats"), "/api/groups/stats")         # first registered wins
        self.assertEqual(m("/api/groups/42"), "/api/groups/{group_id}")
        self.assertEqual(m(f"/api/groups/{http_routes.PLACEHOLDER}"), "/api/groups/{group_id}")
        self.assertEqual(m("/api/group"), "-")                                    # no prefix match
        self.assertEqual(m("/api/groups/1/members/extra"), "-")
        self.assertEqual(m("/api/groups"), "-")
        self.assertEqual(m("/api/orders/"), "/api/orders")                         # redirect_slashes
        # path matches, method does not -> that route answers 405: still the dependency
        self.assertEqual(m("/api/groups/1/members", "GET"), "/api/groups/{group_id}/members")

    def test_placeholder_never_matches_a_literal_segment(self):
        _, t = _table()
        r = t.match(f"/api/extras/v2/{http_routes.PLACEHOLDER}", "GET")
        self.assertIsNone(r)


class Templates(unittest.TestCase):
    def _tpl(self, src, env=None):
        node = ast.parse(src, mode="eval").body
        return http_routes._template(node, env or {})

    def test_forms(self):
        P = http_routes.PLACEHOLDER
        self.assertEqual(self._tpl('"/api/x?y=1"'), "/api/x")
        self.assertEqual(self._tpl('f"/api/x/{i}/y"'), f"/api/x/{P}/y")
        self.assertEqual(self._tpl('f"{BASE}/x"', {"BASE": "/api"}), "/api/x")
        self.assertEqual(self._tpl('f"{host}/api/x"'), "/api/x")                    # base URL dropped
        self.assertEqual(self._tpl('"http://testserver/api/x"'), "/api/x")
        self.assertEqual(self._tpl('BASE + "/api/x"'), "/api/x")
        self.assertIsNone(self._tpl('"see /api/x"'))
        self.assertIsNone(self._tpl('"/"'))
        self.assertIsNone(self._tpl('"//cdn"'))


class Calls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = testedges.extract(FIX, rules=runtime_reads.load_rules(RULES))
        cls.calls = {(t, f.split("/")[-1], m, route) for t, f, _l, m, _tpl, route, _ep in cls.res.route_calls}

    def test_calls(self):
        T = "api/tests/test_http_calls.py"
        self.assertIn((T, "orders.py", "GET", "/api/orders"), self.calls)
        self.assertIn((T, "groups.py", "POST", "/api/groups/{group_id}/members"), self.calls)
        self.assertIn((T, "groups.py", "GET", "/api/groups/{group_id}"), self.calls)
        self.assertIn((T, "extras.py", "DELETE", "/api/extras/v2/closed"), self.calls)
        self.assertIn((T, "extras.py", "GET", "/api/extras/v2/inner/deep/{item_id}"), self.calls)
        self.assertIn((T, "extras.py", "WS", "/ws/stream"), self.calls)

    def test_no_false_matches(self):
        T = "api/tests/test_http_calls.py"
        routes = {r for t, _f, _m, r in self.calls if t == T}
        # the docstring's "/api/groups/stats" and the placeholder must not reach the literal route
        self.assertNotIn("/api/groups/stats", routes)
        self.assertEqual(len([c for c in self.calls if c[0] == T]), 6)

    def test_constants_and_literal(self):
        T = "api/tests/test_http_constants.py"
        self.assertIn((T, "groups.py", "POST", "/api/groups/actions/repair/apply"), self.calls)
        self.assertIn((T, "groups.py", "GET", "/api/groups/stats"), self.calls)
        delete = {(m, r) for t, _f, m, r in self.calls if t == T and m == "DELETE"}
        self.assertEqual(delete, {("DELETE", "/api/groups/{group_id}")})
        eps = {ep for t, _f, _l, m, _tpl, _r, ep in self.res.route_calls if t == T and m == "DELETE"}
        self.assertEqual(eps, {"delete_group"})

    def test_e2e_base_url(self):
        self.assertIn(("e2e/test_e2e_orders.py", "orders.py", "GET", "/api/orders"), self.calls)

    def test_info(self):
        info = self.res.http_info["api/app/main.py"]
        self.assertEqual((info["routes"], info["problems"]), (12, []))

    def test_rules_need_callers(self):
        import json
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump({"version": 1, "http_apps": [{"app": "a", "var": "app", "why": "w"}]}, fh)
        with self.assertRaises(runtime_reads.RulesError):
            runtime_reads.load_rules(fh.name)


if __name__ == "__main__":
    unittest.main()
