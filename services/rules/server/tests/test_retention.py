"""``retention.runs_per_branch`` (e2b27e0): after every ingest, the newest N runs of each (branch, suite) stay and the older ones
go with their raw reports, findings and coverage.  Never deleted: a run that makes the state of a branch (the last non-invalid
run of each suite) and the run just before it (what ``new_only`` compares with).  Open recommendations stay.
"""
import unittest

from support import Env
from world import BASE_CASES, World, junit


class RetentionCase(unittest.TestCase):
    keep = 2

    def setUp(self):
        self.w = World(config={"retention": {"runs_per_branch": self.keep}})
        self.addCleanup(self.w.close)

    def post(self, label, state="fail", **kw):
        r = self.w.post_run(junit([("m", f"probe {label}", state), ("m", "probe persistent", "fail")] + BASE_CASES), **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["run_id"]

    def invalid(self, **kw):
        r = self.w.post_run(junit([]), **kw)
        self.assertEqual(r.json()["status"], "invalid")
        return r.json()["run_id"]

    def ids(self, **q):
        params = "&".join(f"{k}={v}" for k, v in q.items())
        runs = self.w.client.get(f"/api/projects/sample/runs?{params}", headers=self.w.H).json()["runs"]
        return sorted(r["id"] for r in runs)

    def state_run(self, suite="unit", branch="dev"):
        suites = self.w.client.get(f"/api/projects/sample/summary?branch={branch}", headers=self.w.H).json()["suites"]
        return next(s["run_id"] for s in suites if s["suite"] == suite)

    def raw_ids(self):
        d = self.w.env.data_dir / "raw" / "sample"
        return sorted(int(p.name.split(".")[0]) for p in d.iterdir()) if d.is_dir() else []


class TheMeasuredCaseTest(RetentionCase):
    def test_five_good_runs_and_one_invalid_leave_runs_4_5_6_and_the_state_stays_on_5(self):
        for i in range(1, 6):
            self.assertEqual(self.post(f"r{i}"), i)
        self.assertEqual(self.invalid(), 6)
        self.assertEqual(self.ids(), [4, 5, 6])
        self.assertEqual(self.state_run(), 5, "the invalid run 6 did not push the state off run 5")

    def test_the_deleted_runs_take_their_findings_coverage_and_raw_reports_with_them(self):
        for i in range(1, 6):
            self.post(f"r{i}")
        self.invalid()
        self.assertEqual(self.raw_ids(), [4, 5, 6], "raw reports of deleted runs are removed from the volume")
        for gone in (1, 2, 3):
            self.assertEqual(self.w.client.get(f"/api/projects/sample/runs/{gone}", headers=self.w.H).status_code, 404)
            self.assertEqual(self.w.client.get(f"/api/projects/sample/runs/{gone}/raw", headers=self.w.H).status_code, 404)
        self.assertEqual(self.w.q("sample", "SELECT DISTINCT run_id FROM finding ORDER BY run_id"), [{"run_id": 4}, {"run_id": 5}])
        self.assertEqual(sorted({r["run_id"] for r in self.w.q("sample", "SELECT run_id FROM coverage")}), [4, 5])

    def test_the_kept_runs_are_whole(self):
        for i in range(1, 6):
            self.post(f"r{i}")
        for kept in (4, 5):
            d = self.w.client.get(f"/api/projects/sample/runs/{kept}", headers=self.w.H).json()
            self.assertTrue(d["has_raw"])
            self.assertEqual({f["raw_rule"] for f in d["findings"]}, {f"probe r{kept}", "probe persistent"})
            self.assertEqual(self.w.client.get(f"/api/projects/sample/runs/{kept}/raw", headers=self.w.H).status_code, 200)


class InvalidRunsDoNotPushTheStateOutTest(RetentionCase):
    keep = 1

    def test_with_keep_1_the_state_run_and_the_run_before_it_survive_a_row_of_invalid_runs(self):
        for i in range(1, 4):
            self.post(f"r{i}")
        for _ in range(3):
            self.invalid()
        ids = self.ids()
        self.assertEqual(self.state_run(), 3)
        self.assertIn(3, ids)
        self.assertIn(2, ids, "the run before the state run is what new_only compares with")
        self.assertNotIn(1, ids)
        self.assertEqual(ids[-1], 6, "the newest run (invalid) is within the newest N")
        self.assertEqual(ids, [2, 3, 6])

    def test_an_error_run_is_not_invalid_and_does_replace_the_state(self):
        self.post("r1")
        self.post("r2")
        r = self.w.post_run(with_report=False, tool_error=2)
        self.assertEqual(r.json()["status"], "error")
        self.assertIn(r.json()["run_id"], self.ids())


class OtherBranchesAndSuitesTest(RetentionCase):
    def test_runs_of_other_branches_and_suites_are_counted_apart_and_left_alone(self):
        c2 = self.w.commit_on("feature/x", message="feat")
        a = [self.post(f"a{i}") for i in range(4)]  # unit on dev: 4 runs, 2 over the limit
        b = [self.post(f"b{i}", branch="feature/x", commit=c2) for i in range(2)]  # unit on feature/x: exactly N
        q = self.w.post_run(junit([("m", "stable q", "fail")] + BASE_CASES), suite="quiet").json()["run_id"]  # one `quiet` run
        s = [self.w.post_run(junit([("m", f"ghost {i}", "pass")]), suite="stale").json()["run_id"] for i in range(2)]
        ids = set(self.ids())
        self.assertEqual(set(a) & ids, set(a[2:]), "dev/unit keeps its newest two")
        self.assertTrue(set(b) <= ids, "feature/x/unit has N runs: untouched")
        self.assertIn(q, ids)
        self.assertTrue(set(s) <= ids, "dev/stale has N runs: untouched")
        self.assertEqual(self.raw_ids(), sorted(ids))

    def test_another_project_is_never_touched(self):
        for i in range(5):
            self.post(f"r{i}")
        self.assertEqual(self.w.q("demo", "SELECT id FROM run") if self.w.env.project_db("demo").exists() else [], [])
        self.assertEqual(self.w.settings.get("demo").selection.level, "standard")

    def test_every_branch_keeps_its_own_state(self):
        c2 = self.w.commit_on("feature/x", message="feat")
        for i in range(4):
            self.post(f"d{i}")
            self.post(f"f{i}", branch="feature/x", commit=c2)
        self.assertEqual(self.state_run(branch="dev"), max(self.ids(branch="dev")))
        self.assertEqual(self.state_run(branch="feature/x"), max(self.ids(branch="feature/x")))
        self.assertEqual(len(self.ids(branch="dev")), 2)
        self.assertEqual(len(self.ids(branch="feature/x")), 2)


class RecommendationsAndNewOnlyTest(RetentionCase):
    def test_open_recommendations_outlive_the_run_that_made_them(self):
        self.w.post_run(junit([("m", "mystery thing", "fail")] + BASE_CASES))  # run 1: an unmapped test -> a recommendation
        for i in range(4):
            self.post(f"r{i}")
        self.assertNotIn(1, self.ids())
        recs = self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["recommendations"]
        mine = [r for r in recs if "mystery thing" in r["text"]]
        self.assertEqual(len(mine), 1, "the recommendation of the deleted run 1 is still open")
        self.assertEqual((mine[0]["created_run"], mine[0]["status"]), (1, "open"))

    def test_new_only_still_works_after_pruning(self):
        for i in range(1, 6):
            self.post(f"r{i}")  # runs 1..5; run 3 is deleted when run 5 arrives, runs 4 and 5 stay
        self.assertEqual(self.ids(), [4, 5])
        r = self.w.client.get("/api/projects/sample/findings?new_only=true", headers=self.w.H).json()
        self.assertEqual(sorted(f["raw_rule"] for f in r["findings"]), ["probe r5"], "run 4 was kept to compare with")

    def test_new_only_after_pruning_with_an_invalid_run_on_top(self):
        for i in range(1, 6):
            self.post(f"r{i}")
        self.invalid()
        r = self.w.client.get("/api/projects/sample/findings?new_only=true", headers=self.w.H).json()
        self.assertEqual(sorted(f["raw_rule"] for f in r["findings"]), ["probe r5"])
        self.assertEqual(self.ids(), [4, 5, 6])

    def test_the_comparison_of_two_branches_survives(self):
        c2 = self.w.commit_on("feature/x", message="feat")
        for i in range(4):
            self.post(f"d{i}")
        self.post("f", branch="feature/x", commit=c2)
        from support import mcp_call
        out = mcp_call(self.w.client, "run_compare", {"project": "sample", "base": "dev", "head": "feature/x"})
        self.assertEqual({f["raw_rule"] for f in out["new"]}, {"probe f"})
        self.assertEqual({f["raw_rule"] for f in out["fixed"]}, {"probe d3"})


class BaselineIsTheRunNewOnlyComparesWithTest(RetentionCase):
    """5907fab: ``baseline_run`` is ONE predicate for ``new_only`` and for retention (the latest earlier run that measured
    something: ok or failed), so retention keeps exactly what the comparison reads, invalid runs in between or not."""

    def new_rules(self, **q):
        params = "&".join(f"{k}={v}" for k, v in {"new_only": "true", **q}.items())
        r = self.w.client.get(f"/api/projects/sample/findings?{params}", headers=self.w.H).json()
        return sorted(f["raw_rule"] for f in r["findings"])

    def test_an_invalid_run_between_the_state_and_its_baseline_does_not_cost_the_baseline(self):
        for i in range(1, 5):
            self.post(f"r{i}")  # r1..r4 ok
        self.assertEqual(self.invalid(), 5)
        self.assertEqual(self.post("r6"), 6)  # N=2: the newest two are r5 (invalid) and r6 (the state)
        self.assertEqual(self.state_run(), 6)
        self.assertEqual(self.ids(), [4, 5, 6], "r4 is what r6 compares with (r5 measured nothing): it is kept, r3 goes")
        self.assertEqual(self.new_rules(), ["probe r6"], "only what r6 adds on top of r4; the old code compared with the empty r5")

    def test_a_baseline_that_was_deleted_would_make_every_old_finding_new_so_the_case_is_not_vacuous(self):
        for i in range(1, 5):
            self.post(f"r{i}")
        self.invalid()
        self.post("r6")
        # had the baseline been pruned (or taken from the empty invalid run), the persistent finding would show as new
        self.assertNotIn("probe persistent", self.new_rules())

    def test_two_invalid_runs_in_between(self):
        for i in range(1, 4):
            self.post(f"r{i}")
        self.invalid()
        self.invalid()
        self.post("r6")  # runs: 1 2 3 (ok) 4 5 (invalid) 6 (ok); the newest two are 5 and 6
        self.assertEqual(self.ids(), [3, 5, 6])
        self.assertEqual(self.new_rules(), ["probe r6"])

    def test_an_error_run_in_between_is_not_a_baseline_either(self):
        self.post("r1")
        self.post("r2")
        self.assertEqual(self.w.post_run(with_report=False, tool_error=2).json()["status"], "error")  # run 3
        self.post("r4")
        self.post("r5")  # N=2: newest are 4 and 5; the state is 5 and its baseline is r4; r3 (error) is not
        self.assertEqual(self.new_rules(), ["probe r5"])
        self.assertEqual(self.ids(), [4, 5])

    def test_the_main_branch_keeps_the_baseline_a_new_branchs_first_run_compares_with(self):
        for i in range(1, 4):
            self.post(f"m{i}")  # dev (the main branch): ok, ok, ok
        for _ in range(2):
            self.assertEqual(self.w.post_run(with_report=False, tool_error=2).json()["status"], "error")  # runs 4 and 5 on dev
        self.assertEqual(self.ids(branch="dev"), [3, 4, 5], "N=2 keeps 4 and 5; m3 stays too: the latest run that measured something")
        c2 = self.w.commit_on("feature/x", message="feat")
        self.post("fx", branch="feature/x", commit=c2)  # the first run of the branch
        self.assertEqual(self.new_rules(branch="feature/x"), ["probe fx"],
                         "compared with m3 (probe persistent is old, only probe fx is new)")

    def test_a_branchs_first_run_still_compares_with_main_after_main_is_pruned_hard(self):
        for i in range(1, 7):
            self.post(f"m{i}")  # dev: six ok runs, N=2: runs 5 and 6 stay (and 5 is the baseline of 6)
        self.assertEqual(self.ids(branch="dev"), [5, 6])
        c2 = self.w.commit_on("feature/x", message="feat")
        self.post("fx", branch="feature/x", commit=c2)
        self.post("fy", branch="feature/x", commit=c2)
        self.assertEqual(self.new_rules(branch="feature/x"), ["probe fy"], "the second run compares with the first")
        self.assertEqual(self.ids(branch="dev"), [5, 6], "main is untouched by the branch's runs")

    def test_a_feature_branch_does_not_protect_its_own_baseline_as_if_it_were_main(self):
        c2 = self.w.commit_on("feature/x", message="feat")
        for i in range(1, 6):
            self.post(f"f{i}", branch="feature/x", commit=c2)
        self.assertEqual(self.ids(branch="feature/x"), [4, 5], "only the newest two and the baseline of the state")


class BaselineRunPredicateTest(unittest.TestCase):
    """The domain function itself: the latest EARLIER run that measured something (ok or failed); input ascending."""

    def runs(self, *statuses):
        return [{"id": i, "status": s} for i, s in enumerate(statuses, 1)]

    def test_it_is_the_latest_earlier_ok_or_failed_run(self):
        from domain.findings import baseline_run
        rs = self.runs("ok", "failed", "invalid", "error", "ok")
        self.assertEqual(baseline_run(rs, 5)["id"], 2)
        self.assertEqual(baseline_run(rs, 2)["id"], 1)
        self.assertEqual(baseline_run(rs, 3)["id"], 2)
        self.assertEqual(baseline_run(rs, 4)["id"], 2, "an invalid run is skipped")
        self.assertEqual(baseline_run(rs, 5)["id"], 2, "an error run is skipped")

    def test_there_is_none_before_the_first_measuring_run(self):
        from domain.findings import baseline_run
        self.assertIsNone(baseline_run(self.runs("ok", "ok"), 1))
        self.assertIsNone(baseline_run([], 9))
        self.assertIsNone(baseline_run(self.runs("invalid", "error", "ok"), 3))

    def test_the_current_run_and_later_runs_are_never_the_baseline(self):
        from domain.findings import baseline_run
        rs = self.runs("ok", "ok", "ok")
        self.assertEqual(baseline_run(rs, 2)["id"], 1)
        self.assertEqual(baseline_run(rs, 1 << 62)["id"], 3, "a huge id = 'the latest measuring run' (the main-branch baseline)")


class WithoutALowLimitNothingIsPrunedTest(unittest.TestCase):
    def test_the_default_limit_keeps_a_normal_history(self):
        w = World()  # no retention in the config: the default (200 per branch and suite) applies
        self.addCleanup(w.close)
        ids = [w.post_run(junit([("m", f"probe {i}", "fail")] + BASE_CASES)).json()["run_id"] for i in range(12)]
        runs = w.client.get("/api/projects/sample/runs", headers=w.H).json()["runs"]
        self.assertEqual(sorted(r["id"] for r in runs), ids)
        self.assertEqual(len(list((w.env.data_dir / "raw" / "sample").iterdir())), 12)

    def test_the_option_is_validated_and_named(self):
        for bad in (0, -3, True, "5", 2.5, None):
            with self.subTest(runs_per_branch=bad):
                env = Env(config={"retention": {"runs_per_branch": bad}})
                self.addCleanup(env.close)
                with self.assertRaises(ValueError) as cm:
                    env.app()
                self.assertIn("retention.runs_per_branch", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
