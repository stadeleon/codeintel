"""An exception with ``paths`` acts only on those paths (the old blocker: a scoped `disable` switched the rule off for the
whole project).  World facts: ``stable *`` -> TEST-018 (warning on strict/standard), ``outside *`` -> ARCH-005 (not in force
by default: it needs the hexagonal approach).  A JUnit ``classname`` is the path of a finding.
"""
import unittest

from domain.applicability import Override, Selection, applicable, applies_at
from domain.catalogue import parse_catalogue
from support import CATALOGUE_FIXTURE
from world import BASE_CASES, World, junit

import yaml


class ScopedDisableTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.w.override("TEST-018", "disable", paths=["server/**"], reason="the server suite is being replaced")

    def run_cases(self, cases, **kw):
        r = self.w.post_run(junit(list(cases) + BASE_CASES), **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def findings(self):
        return {f["raw_rule"]: f for f in self.w.findings() if f["rule_id"] == "TEST-018"}

    def test_a_finding_inside_the_paths_is_disabled_and_one_outside_keeps_rule_and_severity(self):
        out = self.run_cases([("server/a.py", "stable s1", "fail"), ("web/b.ts", "stable w1", "fail")])
        f = self.findings()
        self.assertTrue(f["stable s1"]["outside_profile"], "inside server/**: the rule is switched off there")
        self.assertFalse(f["stable w1"]["outside_profile"], "outside the paths the rule still applies")
        self.assertEqual((f["stable w1"]["severity"], f["stable w1"]["severity_source"]), ("warning", "catalogue"))
        self.assertEqual((out["counts"]["warning"], out["counts"]["outside_profile"]), (1, 1))

    def test_the_glob_is_a_glob_not_a_prefix(self):
        self.run_cases([("server/deep/er/a.py", "stable d1", "fail"), ("servers/a.py", "stable d2", "fail"), ("webserver/a.py", "stable d3", "fail")])
        f = self.findings()
        self.assertTrue(f["stable d1"]["outside_profile"])
        self.assertFalse(f["stable d2"]["outside_profile"], "servers/ is not server/**")
        self.assertFalse(f["stable d3"]["outside_profile"])

    def test_the_rule_stays_in_force_for_coverage_and_says_where_it_is_off(self):
        self.run_cases([("server/a.py", "stable s1", "fail"), ("web/b.ts", "stable w1", "pass")])
        cov = {r["rule_id"]: r for r in self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["coverage"]["rules"]}
        self.assertIn("TEST-018", cov, "a scoped disable does not remove the rule from the rules in force")
        self.assertEqual(cov["TEST-018"]["disabled_paths"], ["server/**"])
        self.assertEqual(cov["TEST-018"]["only_paths"], [])
        self.assertEqual(cov["TEST-018"]["state"], "passed", "the only counting finding passed; the disabled one does not fail the rule")

    def test_a_failing_finding_outside_the_paths_fails_the_rule_in_coverage(self):
        self.run_cases([("server/a.py", "stable s1", "pass"), ("web/b.ts", "stable w1", "fail")])
        cov = {r["rule_id"]: r for r in self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["coverage"]["rules"]}
        self.assertEqual(cov["TEST-018"]["state"], "failed")

    def test_only_a_disabled_path_failure_does_not_fail_the_rule(self):
        self.run_cases([("server/a.py", "stable s1", "fail"), ("web/b.ts", "stable w1", "pass")])
        cov = {r["rule_id"]: r for r in self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["coverage"]["rules"]}
        self.assertNotEqual(cov["TEST-018"]["state"], "failed")

    def test_rules_for_lists_the_rule_as_applicable_with_its_disabled_paths(self):
        from support import mcp_call
        out = {r["id"]: r for r in mcp_call(self.w.client, "rules_for", {"project": "sample", "include": "all"})["rules"]}
        self.assertTrue(out["TEST-018"]["applicable"])
        self.assertEqual(out["TEST-018"]["disabled_paths"], ["server/**"])
        self.assertEqual(out["TEST-018"]["only_paths"], [])
        self.assertEqual(out["DOC-001"]["disabled_paths"], [], "an unrelated rule has no disabled paths")
        applicable_only = {r["id"] for r in mcp_call(self.w.client, "rules_for", {"project": "sample"})["rules"]}
        self.assertIn("TEST-018", applicable_only)

    def test_the_settings_page_data_shows_the_scope_of_the_exception(self):
        rows = self.w.client.get("/api/projects/sample/settings", headers=self.w.H).json()["overrides"]
        scoped = next(o for o in rows if o["rule_id"] == "TEST-018")
        self.assertEqual((scoped["action"], scoped["paths"]), ("disable", ["server/**"]))

    def test_a_project_wide_disable_still_switches_the_rule_off_everywhere(self):
        w = World()
        self.addCleanup(w.close)
        w.override("TEST-018", "disable", reason="gone")
        out = w.post_run(junit([("server/a.py", "stable s1", "fail"), ("web/b.ts", "stable w1", "fail")] + BASE_CASES)).json()
        self.assertEqual((out["counts"]["warning"], out["counts"]["outside_profile"]), (0, 2))
        cov = {r["rule_id"] for r in w.client.get("/api/projects/sample/summary", headers=w.H).json()["coverage"]["rules"]}
        self.assertNotIn("TEST-018", cov)


class ScopedEnableTest(unittest.TestCase):
    """ARCH-005 needs the hexagonal approach, so by default it is outside the profile; a scoped `enable` brings it in
    only at its paths."""

    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def run_cases(self):
        r = self.w.post_run(junit([("web/x.ts", "outside w", "fail"), ("server/y.py", "outside s", "fail")] + BASE_CASES))
        self.assertEqual(r.status_code, 200, r.text)
        return {f["raw_rule"]: f for f in self.w.findings() if f["rule_id"] == "ARCH-005"}

    def test_without_an_exception_the_rule_is_outside_everywhere(self):
        f = self.run_cases()
        self.assertTrue(f["outside w"]["outside_profile"] and f["outside s"]["outside_profile"])

    def test_a_scoped_enable_brings_the_rule_in_only_at_its_paths(self):
        self.w.override("ARCH-005", "enable", paths=["web/**"], reason="web is the pilot")
        f = self.run_cases()
        self.assertFalse(f["outside w"]["outside_profile"])
        self.assertTrue(f["outside s"]["outside_profile"], "outside web/** the rule is still not in force")

    def test_a_scoped_enable_shows_as_only_paths_in_coverage_and_rules_for(self):
        self.w.override("ARCH-005", "enable", paths=["web/**"], reason="web is the pilot")
        cov = {r["rule_id"]: r for r in self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["coverage"]["rules"]}
        self.assertEqual(cov["ARCH-005"]["only_paths"], ["web/**"])
        self.assertEqual(cov["ARCH-005"]["disabled_paths"], [])
        from support import mcp_call
        out = {r["id"]: r for r in mcp_call(self.w.client, "rules_for", {"project": "sample"})["rules"]}
        self.assertEqual((out["ARCH-005"]["applicable"], out["ARCH-005"]["only_paths"]), (True, ["web/**"]))

    def test_a_project_wide_enable_brings_it_in_everywhere(self):
        self.w.override("ARCH-005", "enable", reason="everywhere")
        f = self.run_cases()
        self.assertFalse(f["outside w"]["outside_profile"] or f["outside s"]["outside_profile"])
        cov = {r["rule_id"]: r for r in self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["coverage"]["rules"]}
        self.assertEqual(cov["ARCH-005"]["only_paths"], [], "no scope: the rule applies at every path")

    def test_a_scoped_enable_of_a_rule_already_in_force_changes_nothing(self):
        self.w.override("TEST-018", "enable", paths=["web/**"], reason="belt and braces")
        self.w.post_run(junit([("server/a.py", "stable s1", "fail")] + BASE_CASES))
        f = [x for x in self.w.findings() if x["raw_rule"] == "stable s1"][0]
        self.assertFalse(f["outside_profile"], "a rule that applies everywhere is not limited by a redundant scoped enable")


class DomainTest(unittest.TestCase):
    """The pure functions, on the real catalogue snapshot (no I/O)."""

    @classmethod
    def setUpClass(cls):
        data = yaml.safe_load((CATALOGUE_FIXTURE / "rules" / "index.yaml").read_text(encoding="utf-8"))
        cls.cat, _ = parse_catalogue(data, lambda ref: True)
        cls.sel = Selection(profile="none", approaches=frozenset(), facets=frozenset(), dims={}, level="standard")

    def view(self, rule_id, overrides):
        return next((v for v in applicable(self.cat, self.sel, overrides) if v.id == rule_id), None)

    def ov(self, action, paths=()):
        return Override(rule_id="TEST-018", action=action, severity=None, paths=tuple(paths), reason="r")

    def test_scoped_disable_keeps_the_view_and_records_the_paths(self):
        v = self.view("TEST-018", [self.ov("disable", ["server/**", "tools/**"])])
        self.assertIsNotNone(v)
        self.assertEqual(v.disabled_paths, ("server/**", "tools/**"))
        self.assertFalse(applies_at(v, "server/x.py"))
        self.assertFalse(applies_at(v, "tools/a/b.py"))
        self.assertTrue(applies_at(v, "web/x.ts"))
        self.assertTrue(applies_at(v, None), "a finding without a path is outside every scope")

    def test_project_wide_disable_removes_the_view(self):
        self.assertIsNone(self.view("TEST-018", [self.ov("disable")]))

    def test_scoped_enable_of_an_outside_rule_limits_it_to_its_paths(self):
        ov = Override(rule_id="ARCH-005", action="enable", severity=None, paths=("web/**",), reason="r")
        v = self.view("ARCH-005", [ov])
        self.assertIsNotNone(v)
        self.assertEqual(v.only_paths, ("web/**",))
        self.assertTrue(applies_at(v, "web/a.ts"))
        self.assertFalse(applies_at(v, "server/a.py"))
        self.assertFalse(applies_at(v, None))


if __name__ == "__main__":
    unittest.main()
