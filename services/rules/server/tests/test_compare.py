"""Reading the state of a branch: compare, staleness, coverage (PLAN Task 10; reached through the MCP tool
``run_compare`` of Task 11 and ``GET /api/projects/{p}/summary`` of Task 12 -- the read side has no other door).

Branch state = the LAST run of every suite on that branch (DESIGN 4.3).

    MCP run_compare(project, base, head) -> {"new": [...], "fixed": [...], "unchanged": [...]}
        every entry is a finding dict with at least ``test_id``, ``rule_id``, ``fingerprint``
        (new = in head only, fixed = in base only, matched by fingerprint)
    GET /api/projects/{p}/summary?branch=<b>
        "suites":   [{"suite", "commit", "status", "stale": bool, "branch_head": <sha>}]   last run per suite
        "counts":   {critical, warning, note, unmapped, outside_profile}   over the last runs of the branch
        "coverage": {"rules": [{"rule_id", "state": passed|failed|not_checked|human, "checked_by": [suites]}],
                     "totals": {"passed", "failed", "not_checked", "human"}}   one entry per EFFECTIVE rule
"""
import unittest

from support import mcp_call
from world import BASE_CASES, World, junit


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.c1 = self.w.main_commit

    def run_suite(self, cases, *, branch, commit, suite="unit", base=True):
        r = self.w.post_run(junit(list(cases) + (BASE_CASES if base else [])), branch=branch, commit=commit,
                            suite=suite)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def compare(self, base="dev", head="feature/x"):
        return mcp_call(self.w.client, "run_compare", {"project": "sample", "base": base, "head": head})

    def two_branches(self):
        self.run_suite([("m", "probe A", "fail"), ("m", "probe B", "fail")], branch="dev", commit=self.c1)
        c2 = self.w.commit_on("feature/x", message="feat")
        self.run_suite([("m", "probe B", "fail"), ("m", "probe C", "fail")], branch="feature/x", commit=c2)

    def test_compare_new_fixed_unchanged(self):
        self.two_branches()
        out = self.compare()
        self.assertEqual([f["test_id"] for f in out["new"]], ["probe C"])
        self.assertEqual([f["test_id"] for f in out["fixed"]], ["probe A"])
        self.assertEqual([f["test_id"] for f in out["unchanged"]], ["probe B"])
        for f in out["new"] + out["fixed"] + out["unchanged"]:
            self.assertEqual(f["rule_id"], "TEST-004")
            self.assertRegex(f["fingerprint"], r"^[0-9a-f]{64}$")

    def test_compare_is_symmetric(self):
        self.two_branches()
        back = self.compare(base="feature/x", head="dev")
        self.assertEqual([f["test_id"] for f in back["new"]], ["probe A"])
        self.assertEqual([f["test_id"] for f in back["fixed"]], ["probe C"])
        self.assertEqual([f["test_id"] for f in back["unchanged"]], ["probe B"])

    def test_compare_with_itself_is_all_unchanged(self):
        self.two_branches()
        out = self.compare(base="dev", head="dev")
        self.assertEqual((out["new"], out["fixed"]), ([], []))
        self.assertEqual(len(out["unchanged"]), 2)

    def test_only_the_last_run_of_a_suite_counts(self):
        self.two_branches()
        self.run_suite([], branch="dev", commit=self.c1)  # a newer, green run of the same suite on dev
        out = self.compare()
        self.assertEqual(sorted(f["test_id"] for f in out["new"]), ["probe B", "probe C"])
        self.assertEqual(out["fixed"], [])

    def test_a_finding_moved_to_another_line_is_still_unchanged(self):
        body = lambda line: ('{"tool":"t","tests_total":1,"findings":[{"rule_id":"SEC-002","path":"a.py",'
                             f'"line":{line},"message":"secret at line {line}"}}]}}').encode()
        self.w.post_run(body(10), format="canonical-json", suite="repo", tool="t", branch="dev", commit=self.c1)
        c2 = self.w.commit_on("feature/x", message="shift")
        self.w.post_run(body(25), format="canonical-json", suite="repo", tool="t", branch="feature/x", commit=c2)
        out = self.compare()
        self.assertEqual((len(out["new"]), len(out["fixed"]), len(out["unchanged"])), (0, 0, 1))

    def test_project_is_required_and_unknown_project_lists_the_keys(self):
        err = mcp_call(self.w.client, "run_compare", {"base": "dev", "head": "x"}, expect_error=True)
        self.assertIn("project", err)
        err = mcp_call(self.w.client, "run_compare", {"project": "ghost", "base": "dev", "head": "x"},
                       expect_error=True)
        self.assertIn("sample", err)
        self.assertIn("demo", err)

    def test_compare_does_not_read_the_other_project(self):
        self.two_branches()
        out = mcp_call(self.w.client, "run_compare", {"project": "demo", "base": "dev", "head": "feature/x"})
        self.assertEqual((out["new"], out["fixed"], out["unchanged"]), ([], [], []))


class SuiteStalenessTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def summary(self, branch="dev"):
        r = self.w.client.get(f"/api/projects/sample/summary?branch={branch}", headers=self.w.H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def suite(self, name, branch="dev"):
        return next(s for s in self.summary(branch)["suites"] if s["suite"] == name)

    def post(self, suite="unit", commit=None, branch="dev"):
        r = self.w.post_run(junit([("m", "stable one", "pass")] + BASE_CASES), suite=suite, branch=branch,
                            commit=commit)
        self.assertEqual(r.status_code, 200, r.text)

    def test_suite_stale_vs_branch_head(self):
        c1 = self.w.main_commit
        self.post(commit=c1)
        s = self.suite("unit")
        self.assertEqual((s["commit"], s["branch_head"], s["stale"]), (c1, c1, False))
        c3 = self.w.commit_on("dev", message="newer")
        s = self.suite("unit")
        self.assertEqual((s["commit"], s["branch_head"], s["stale"]), (c1, c3, True))
        self.post(commit=c3)
        s = self.suite("unit")
        self.assertEqual((s["commit"], s["branch_head"], s["stale"]), (c3, c3, False))

    def test_each_suite_is_judged_on_its_own_last_run(self):
        c1 = self.w.main_commit
        self.post("unit", c1)
        self.post("quiet", c1)
        c2 = self.w.commit_on("dev", message="newer")
        self.post("unit", c2)
        self.assertEqual(self.suite("unit")["stale"], False)
        self.assertEqual(self.suite("quiet")["stale"], True)

    def test_a_run_of_another_branch_does_not_make_a_suite_of_this_branch_fresh(self):
        c1 = self.w.main_commit
        self.post("unit", c1)
        c2 = self.w.commit_on("dev", message="newer")
        c3 = self.w.commit_on("feature/y", message="other")
        self.post("unit", c3, branch="feature/y")
        self.assertEqual(self.suite("unit", "dev")["commit"], c1)
        self.assertEqual(self.suite("unit", "dev")["branch_head"], c2)
        self.assertTrue(self.suite("unit", "dev")["stale"])
        self.assertFalse(self.suite("unit", "feature/y")["stale"])

    def test_counts_cover_the_last_runs_of_the_branch(self):
        self.w.post_run(junit([("m", "probe A", "fail")] + BASE_CASES), suite="unit")
        counts = self.summary()["counts"]
        self.assertEqual(counts, {"critical": 0, "warning": 1, "note": 0, "unmapped": 0, "outside_profile": 0})
        self.w.post_run(junit(BASE_CASES), suite="unit")  # the last run is green: the state is green
        self.assertEqual(self.summary()["counts"]["warning"], 0)


class CoverageTest(unittest.TestCase):
    """What is checked, what failed, what is only a human's job (Review Focus 2)."""

    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        r = self.w.post_run(junit([("m", "probe A", "fail"), ("m", "stable x", "pass")] + BASE_CASES), suite="unit")
        self.assertEqual(r.status_code, 200, r.text)
        r = self.w.client.get("/api/projects/sample/summary?branch=dev", headers=self.w.H)
        self.assertEqual(r.status_code, 200, r.text)
        self.cov = r.json()["coverage"]
        self.by_rule = {x["rule_id"]: x for x in self.cov["rules"]}

    def test_one_entry_per_effective_rule(self):
        self.assertEqual(len(self.cov["rules"]), 55)
        self.assertEqual(len(self.by_rule), 55)
        self.assertNotIn("ARCH-005", self.by_rule, "a rule outside the profile has no coverage entry")

    def test_failed_and_passed_come_from_the_runs(self):
        self.assertEqual(self.by_rule["TEST-004"]["state"], "failed")
        self.assertEqual(self.by_rule["TEST-004"]["checked_by"], ["unit"])
        self.assertEqual(self.by_rule["TEST-018"]["state"], "passed")
        self.assertEqual(self.by_rule["SEC-002"]["state"], "passed")

    def test_human_only_rules_not_counted_as_passed(self):
        """DOC-001 is [review] only; even a passing test mapped to it does not make it 'passed'."""
        self.assertEqual(self.by_rule["DOC-001"]["state"], "human")

    def test_a_rule_with_a_machine_kind_and_no_check_is_not_checked(self):
        for rid in ("TEST-012", "VER-003", "TEST-011"):
            self.assertEqual(self.by_rule[rid]["state"], "not_checked", rid)
            self.assertEqual(self.by_rule[rid]["checked_by"], [])

    def test_a_rule_whose_only_pattern_is_stale_is_not_checked_not_passed(self):
        r = self.w.post_run(junit([("m", "stable one", "pass")]), suite="stale")
        self.assertEqual(r.status_code, 200, r.text)
        cov = self.w.client.get("/api/projects/sample/summary?branch=dev", headers=self.w.H).json()["coverage"]
        entry = next(x for x in cov["rules"] if x["rule_id"] == "TEST-017")
        self.assertEqual(entry["state"], "not_checked")

    def test_the_stale_pattern_is_checked_once_a_matching_test_runs(self):
        r = self.w.post_run(junit([("m", "ghost one", "pass")]), suite="stale")
        self.assertEqual(r.status_code, 200, r.text)
        cov = self.w.client.get("/api/projects/sample/summary?branch=dev", headers=self.w.H).json()["coverage"]
        entry = next(x for x in cov["rules"] if x["rule_id"] == "TEST-017")
        self.assertEqual((entry["state"], entry["checked_by"]), ("passed", ["stale"]))

    def test_totals_add_up(self):
        t = self.cov["totals"]
        self.assertEqual(t, {"passed": 2, "failed": 1, "not_checked": 17, "human": 35})
        self.assertEqual(sum(t.values()), 55)

    def test_a_project_without_runs_has_everything_unchecked_except_human_rules(self):
        cov = self.w.client.get("/api/projects/demo/summary?branch=local", headers=self.w.H).json()["coverage"]
        self.assertEqual(cov["totals"], {"passed": 0, "failed": 0, "not_checked": 20, "human": 35})


if __name__ == "__main__":
    unittest.main()
