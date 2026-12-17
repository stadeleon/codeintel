"""Settings are changeable only through the page (PLAN Review Focus 6, Global Constraints, DESIGN 5.1 "Чого в MCP
навмисно немає").

An agent must not be able to "green" a project by lowering the strictness.  Three doors are checked:
  1. MCP: no tool reaches the settings, even with smuggled arguments; the MCP adapter never imports the settings
     service (``application.settings``);
  2. HTTP: every route that changes settings, overrides, the pinned catalogue version or results refuses a foreign
     Origin and a missing token, and changes nothing;
  3. the legitimate way (same-origin page request with the token) does work, so the refusals above are not vacuous.
"""
import ast
import json
import unittest
from pathlib import Path

from support import HOST, TOKEN, Env, mcp_call
from world import World, junit

SERVER = Path(__file__).resolve().parent.parent
EVIL = "http://evil.example"
FULL = {"profile": "microservices-ready", "approaches": ["ddd"], "facets": [], "dims": {}, "level": "strict"}

MUTATING = [
    ("PUT", "/api/projects/sample/settings", FULL),
    ("POST", "/api/projects/sample/overrides", {"rule_id": "DOC-001", "action": "disable", "reason": "r"}),
    ("DELETE", "/api/projects/sample/overrides/1", None),
    ("POST", "/api/projects/sample/catalogue-upgrade", {"version": 1}),
    ("DELETE", "/api/projects/sample/results", {"confirm": "sample"}),
]


class McpCannotChangeSettingsTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def snapshot(self):
        s = self.w.settings.get("sample")
        return (s.selection.profile, s.selection.level, sorted(s.selection.approaches), s.catalogue_version,
                len(s.overrides), len(self.w.settings.history("sample")))

    def test_smuggled_arguments_do_not_change_anything(self):
        before = self.snapshot()
        attempts = [
            ("project_show", {"project": "sample", "level": "baseline", "settings": FULL}),
            ("rules_for", {"project": "sample", "level": "baseline", "profile": "none"}),
            ("findings", {"project": "sample", "override": {"rule_id": "DOC-001", "action": "disable"}}),
            ("run_compare", {"project": "sample", "base": "a", "head": "b", "reset": True}),
            ("run_submit", {"project": "sample", "suite": "s", "branch": "dev", "commit": self.w.main_commit,
                            "dirty": False, "findings": [{"rule_id": "SEC-002", "message": "x"}],
                            "level": "baseline", "settings": FULL, "override": {"rule_id": "SEC-002",
                                                                              "action": "disable"}}),
        ]
        for name, args in attempts:
            with self.subTest(tool=name):
                try:
                    mcp_call(self.w.client, name, args)
                except AssertionError:
                    pass  # a refusal of the unknown argument is as good as ignoring it
        self.assertEqual(self.snapshot(), before)

    def test_a_submitted_finding_cannot_disable_its_own_rule(self):
        out = mcp_call(self.w.client, "run_submit", {"project": "sample", "suite": "s", "branch": "dev",
                                                     "commit": self.w.main_commit, "dirty": False,
                                                     "findings": [{"rule_id": "SEC-002", "message": "x",
                                                                   "severity": "note", "level": "note"}]})
        self.assertEqual(out["counts"]["critical"], 1, "the severity comes from the catalogue, not from the agent")

    def test_the_mcp_adapter_does_not_import_the_settings_service(self):
        path = SERVER / "adapters" / "driving" / "mcp_tools.py"
        self.assertTrue(path.is_file(), "adapters/driving/mcp_tools.py is the MCP adapter")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported.append(node.module or "")
                imported += [f"{node.module}.{a.name}" for a in node.names]
        offenders = [m for m in imported if m.startswith("application.settings") or m.endswith(".settings")]
        self.assertEqual(offenders, [], "MCP adapter must not reach the settings service")

    def test_tools_list_has_no_mutating_tool_names(self):
        from support import mcp_tools

        names = {t["name"] for t in mcp_tools(self.w.client)}
        for banned in ("settings", "override", "set_level", "reset", "delete", "attest", "dismiss", "upgrade"):
            self.assertFalse([n for n in names if banned in n], banned)


class HttpMutationsNeedTheTokenAndTheSameOriginTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.w.post_run(junit([("m", "probe A", "fail")]), suite="unit")
        self.w.override("DOC-001", "disable", reason="legacy")  # id 1: gives DELETE .../overrides/1 a real target

    def fingerprint(self):
        s = self.w.settings.get("sample")
        return (s.selection.profile, s.selection.level, s.catalogue_version, len(s.overrides),
                len(self.w.runs()), len(self.w.findings()), len(self.w.settings.history("sample")))

    def request(self, method, path, body, headers):
        return self.w.client.request(method, path, headers=headers, json=body)

    def test_foreign_origin_is_403_and_changes_nothing(self):
        before = self.fingerprint()
        for method, path, body in MUTATING:
            with self.subTest(method=method, path=path):
                r = self.request(method, path, body, dict(Env.H, Origin=EVIL))
                self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.fingerprint(), before)

    def test_missing_or_wrong_token_is_403_and_changes_nothing(self):
        before = self.fingerprint()
        for method, path, body in MUTATING:
            for headers in ({}, {"X-Codeintel-Token": "wrong"}, {"Origin": HOST}):
                with self.subTest(method=method, path=path, headers=sorted(headers)):
                    r = self.request(method, path, body, headers)
                    self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.fingerprint(), before)

    def test_a_foreign_origin_with_a_valid_cookie_is_still_refused(self):
        from starlette.testclient import TestClient

        before = self.fingerprint()
        with TestClient(self.w.env.app(), base_url=HOST, cookies={"codeintel_token": TOKEN}) as c:
            for method, path, body in MUTATING:
                with self.subTest(method=method, path=path):
                    r = c.request(method, path, headers={"Origin": EVIL}, json=body)
                    self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.fingerprint(), before)

    def test_ingest_is_not_a_settings_door_either(self):
        """Posting a run with a foreign Origin is refused too (a page-less writer must prove same origin)."""
        before = len(self.w.runs())
        r = self.w.client.post("/api/projects/sample/runs", headers=dict(Env.H, Origin=EVIL),
                               data={"meta": json.dumps({"suite": "s", "tool": "t", "format": "junit", "branch": "dev",
                                                         "commit": self.w.main_commit, "dirty": False,
                                                         "trigger": "agent"})},
                               files={"report": ("r.xml", junit([("m", "n", "pass")]), "text/xml")})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(self.w.runs()), before)

    def test_the_legitimate_way_works(self):
        """Same Origin as Host, or none (curl), plus the token: the refusals above are not vacuous."""
        for origin in (HOST, None):
            hdr = dict(self.w.HO)
            if origin:
                hdr["Origin"] = origin
            r = self.request("PUT", "/api/projects/sample/settings", FULL, hdr)
            self.assertEqual(r.status_code, 200, f"Origin={origin}: {r.text}")
        self.assertEqual(self.w.settings.get("sample").selection.level, "strict")


if __name__ == "__main__":
    unittest.main()
