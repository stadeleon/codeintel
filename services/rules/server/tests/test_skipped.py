"""Skipped tests are not checked tests (0c4b488).

* they go into ``tests_skipped`` and are NOT in ``tests_total`` and never produce a finding;
* a mapping pattern all of whose matching tests were skipped measured nothing: its rules are ``not_checked``, not ``passed``;
* a report in which everything was skipped is ``invalid`` (it checked nothing), like a report with 0 tests.
Covered for JUnit and ``go test -json``, and for the real case: a vitest report whose dist-graph tests were skipped because
the dist was missing.
"""
import json
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

from adapters.driven.parsers.go_test_json import GoTestJsonParser
from adapters.driven.parsers.junit import JUnitParser
from support import TESTDATA
from world import BASE_CASES, MAPPING, World, junit, selection

MAPPING_FILE = (TESTDATA / "mappings" / "sample.yaml")
STALE_DIST = TESTDATA / "reports" / "sample" / "vitest-web-stale-dist.xml"


def go(*events):
    return b"\n".join(json.dumps({"Package": "p", **e}).encode() for e in events) + b"\n"


def go_test(name, final):
    return [{"Action": "run", "Test": name}, {"Action": final, "Test": name}]


class JUnitSkipTest(unittest.TestCase):
    parser = JUnitParser()

    def test_skipped_cases_are_counted_apart_and_are_no_findings(self):
        res = self.parser.parse(junit([("m", "a", "pass"), ("m", "b", "skip"), ("m", "c", "skip"), ("m", "d", "fail")]))
        self.assertEqual((res.status, res.tests_total, res.tests_skipped), ("ok", 2, 2))
        self.assertEqual([f.test_id for f in res.findings], ["d"])

    def test_the_names_that_ran_exclude_the_skipped_ones_but_the_seen_names_keep_them(self):
        res = self.parser.parse(junit([("m", "a", "pass"), ("m", "b", "skip")]))
        self.assertEqual(sorted(res.seen_names), ["a", "b"])
        self.assertEqual(res.ran_names, ["a"])

    def test_nothing_skipped_leaves_the_old_numbers(self):
        res = self.parser.parse(junit([("m", "a", "pass"), ("m", "b", "fail")]))
        self.assertEqual((res.tests_total, res.tests_skipped), (2, 0))

    def test_a_report_of_only_skipped_tests_is_invalid_and_says_why(self):
        for cases in ([("m", "a", "skip")], [("m", "a", "skip"), ("m", "b", "skip"), ("m", "c", "skip")]):
            with self.subTest(n=len(cases)):
                res = self.parser.parse(junit(cases))
                self.assertEqual(res.status, "invalid")
                self.assertIn("skipped", res.reason)
                self.assertIn(str(len(cases)), res.reason)
                self.assertEqual(list(res.findings), [])

    def test_a_single_failure_among_skipped_tests_is_not_all_skipped(self):
        self.assertEqual(self.parser.parse(junit([("m", "a", "skip"), ("m", "b", "fail")])).status, "ok")

    def test_the_skipped_marker_with_attributes_and_text_still_counts(self):
        xml = (b'<testsuites><testsuite name="s" tests="2"><testcase classname="m" name="a"/>'
               b'<testcase classname="m" name="b"><skipped type="pending" message="needs dist">why</skipped></testcase>'
               b'</testsuite></testsuites>')
        res = self.parser.parse(xml)
        self.assertEqual((res.tests_total, res.tests_skipped), (1, 1))


class GoSkipTest(unittest.TestCase):
    parser = GoTestJsonParser()

    def test_skip_events_are_counted_apart(self):
        res = self.parser.parse(go(*go_test("TestA", "pass"), *go_test("TestB", "skip"), *go_test("TestC", "skip")))
        self.assertEqual((res.status, res.tests_total, res.tests_skipped), ("ok", 1, 2))
        self.assertEqual(res.ran_names, ["TestA"])
        self.assertEqual(res.seen_names, ["TestA", "TestB", "TestC"])
        self.assertEqual(list(res.findings), [])

    def test_a_skipped_test_is_not_a_failure(self):
        res = self.parser.parse(go(*go_test("TestA", "fail"), *go_test("TestB", "skip")))
        self.assertEqual([f.test_id for f in res.findings], ["TestA"])
        self.assertEqual((res.tests_total, res.tests_skipped), (1, 1))

    def test_a_report_of_only_skipped_tests_is_invalid(self):
        res = self.parser.parse(go(*go_test("TestA", "skip"), *go_test("TestB", "skip")))
        self.assertEqual(res.status, "invalid")
        self.assertIn("skipped", res.reason)
        self.assertIn("2", res.reason)

    def test_nothing_skipped_leaves_the_old_numbers(self):
        res = self.parser.parse(go(*go_test("TestA", "pass"), *go_test("TestB", "pass")))
        self.assertEqual((res.tests_total, res.tests_skipped), (2, 0))


class SkippedInIngestTest(unittest.TestCase):
    """World: ``probe *`` -> TEST-004, ``stable *`` -> TEST-018 (suite ``unit``)."""

    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def post(self, cases, **kw):
        r = self.w.post_run(junit(cases), **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def states(self):
        cov = self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["coverage"]["rules"]
        return {r["rule_id"]: r["state"] for r in cov}

    def test_tests_total_of_the_run_excludes_skipped_ones(self):
        out = self.post([("m", "probe a", "pass"), ("m", "probe b", "skip"), ("m", "stable c", "pass")] + [c for c in BASE_CASES])
        detail = self.w.client.get(f"/api/projects/sample/runs/{out['run_id']}", headers=self.w.H).json()
        self.assertEqual(detail["tests_total"], 3 + len(BASE_CASES) - 1)

    def test_a_pattern_whose_tests_were_all_skipped_measured_nothing(self):
        # `probe *` matches only the skipped test; `stable *` really ran.  The other patterns of the suite are matched by BASE_CASES.
        cases = [("m", "probe only", "skip"), ("m", "stable ok", "pass"), ("m", "double base", "pass"),
                 ("m", "outside base", "pass"), ("m", "human base", "pass")]
        self.post(cases)
        s = self.states()
        self.assertEqual(s["TEST-018"], "passed", "its tests ran")
        self.assertEqual(s["TEST-004"], "not_checked", "its only test was skipped: nothing passed")

    def test_a_pattern_with_at_least_one_test_that_ran_is_measured(self):
        self.post([("m", "probe skipped", "skip"), ("m", "probe ran", "pass")] + BASE_CASES)
        self.assertEqual(self.states()["TEST-004"], "passed")

    def test_skipped_does_not_hide_a_failure_of_the_same_pattern(self):
        self.post([("m", "probe skipped", "skip"), ("m", "probe fails", "fail")] + BASE_CASES)
        self.assertEqual(self.states()["TEST-004"], "failed")

    def test_a_report_of_nothing_but_skipped_tests_is_invalid_and_leaves_coverage_alone(self):
        first = self.post([("m", "probe ran", "pass")] + BASE_CASES)
        self.assertEqual(first["status"], "ok")
        before = self.states()
        out = self.post([("m", "probe a", "skip"), ("m", "stable b", "skip")])
        self.assertEqual(out["status"], "invalid")
        self.assertIn("skipped", out["reason"])
        self.assertEqual(out["counts"], {"critical": 0, "warning": 0, "note": 0, "unmapped": 0, "outside_profile": 0})
        self.assertEqual(self.states(), before, "an invalid run does not replace the last valid state")
        runs = self.w.client.get("/api/projects/sample/runs", headers=self.w.H).json()["runs"]
        self.assertEqual([r["status"] for r in runs][:2], ["invalid", "ok"])

    def test_the_stale_pattern_check_still_sees_skipped_names(self):
        # a skipped test exists in the report, so its pattern is not "stale" (renamed / removed) even though it measured nothing
        out = self.post([("m", "probe only", "skip"), ("m", "stable ok", "pass"), ("m", "double base", "pass"),
                         ("m", "outside base", "pass"), ("m", "human base", "pass")])
        self.assertEqual(out["counts"]["warning"], 0, out)
        self.assertEqual([f for f in self.w.findings() if f["raw_rule"] == "mapping.stale"], [])


class DistGraphSkipTest(unittest.TestCase):
    """The real case: with no dist the dist-graph tests of vitest are SKIPPED, not failed.  A green-looking run must not
    claim that the bundle isolation (ARCH-028), the React dist rule (ARCH-027) or a fresh dist (VER-007) were checked."""

    FACETS = ("ui", "i18n", "server", "http-api", "multi-tenant", "sensitive-data", "ml-models", "containers", "admin-surface",
              "polyglot", "persistent-data", "code-intel", "worklog", "web-bundle")

    def setUp(self):
        mapping = yaml.safe_load(MAPPING_FILE.read_text(encoding="utf-8"))
        self.w = World(mapping=mapping)
        self.addCleanup(self.w.close)
        self.w.settings.save("sample", selection(level="strict", profile="modular-monolith",
                                                   approaches=("ddd", "hexagonal"), facets=self.FACETS,
                                                   process=("spec-driven", "agent-team")), self.w.version)

    def report(self, skip_dist: bool, also_skip=()) -> bytes:
        root = ET.parse(STALE_DIST).getroot()
        for case in root.iter("testcase"):
            if (skip_dist and case.get("classname") == "build/dist-graph.test.ts") or case.get("classname") in also_skip:
                for child in list(case):
                    case.remove(child)
                ET.SubElement(case, "skipped")
        return ET.tostring(root)

    def states(self):
        r = self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["coverage"]["rules"]
        return {x["rule_id"]: x["state"] for x in r}

    def post(self, skip_dist, also_skip=()):
        r = self.w.post_run(self.report(skip_dist, also_skip), suite="web-architecture", tool="vitest")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_rules_are_in_force_in_this_setup(self):
        s = self.states()
        for rid in ("ARCH-027", "ARCH-028", "VER-007"):
            self.assertIn(rid, s, f"{rid} must be a rule in force, or the test below proves nothing")

    def test_with_the_dist_tests_run_the_dist_rules_are_measured(self):
        out = self.post(skip_dist=False)
        self.assertEqual(out["status"], "ok")
        s = self.states()
        self.assertIn(s["ARCH-028"], ("passed", "failed"))
        self.assertIn(s["ARCH-027"], ("passed", "failed"))
        self.assertEqual(s["VER-007"], "failed", "the real report has a stale-dist failure under this rule")

    def test_with_the_dist_tests_skipped_the_rule_only_they_check_is_not_checked(self):
        out = self.post(skip_dist=True)
        self.assertEqual(out["status"], "ok", "the other tests of the same report still ran")
        s = self.states()
        self.assertEqual(s["VER-007"], "not_checked", "VER-007 is checked by the dist tests alone, and they were all skipped")
        for rid in ("ARCH-027", "ARCH-028"):
            self.assertIn(s[rid], ("passed", "failed"), f"{rid} is also checked by tests that ran (the deliberate-violation cases)")
        detail = self.w.client.get(f"/api/projects/sample/runs/{out['run_id']}", headers=self.w.H).json()
        cases = list(ET.parse(STALE_DIST).getroot().iter("testcase"))
        dist = [c for c in cases if c.get("classname") == "build/dist-graph.test.ts"]
        self.assertEqual(detail["tests_total"], len(cases) - len(dist), "the skipped dist-graph tests are not in tests_total")
        self.assertEqual(out["counts"]["critical"], 0, "skipped tests are not failures")

    def test_skipping_the_architecture_file_too_leaves_the_react_and_bundle_rules_unchecked(self):
        classes = {c.get("classname") for c in ET.parse(STALE_DIST).getroot().iter("testcase")}
        arch = {c for c in classes if c and c.endswith("architecture.test.ts")}
        if not arch:
            self.skipTest("this report has no architecture.test.ts cases")
        self.post(skip_dist=True, also_skip=arch)
        s = self.states()
        for rid in ("ARCH-027", "ARCH-028", "VER-007"):
            self.assertEqual(s[rid], "not_checked", rid)


if __name__ == "__main__":
    unittest.main()
