"""Run ingest (PLAN Task 10, DESIGN 3.3, 4.3, Review Focus 1-4).

Real HTTP route on a real app, real git repositories, real catalogue (``world.World``).

    POST /api/projects/{p}/runs   multipart: ``meta`` (JSON) + ``report`` (file)
      meta: {suite, tool, format, branch, commit, dirty, trigger, tool_version?, tool_error?, started_at?}
      200 {"run_id", "status": "ok"|"failed"|"invalid"|"error", "counts": {critical, warning, note, unmapped,
                                                                          outside_profile}}
      404 unknown project (lists the registry keys) | 422 bad meta / commit not in THIS project's repository |
      409 no catalogue version to evaluate against | 413 body above ingest.max_bytes

Counts partition the findings of ONE run: critical / warning / note are mapped findings of rules that apply to the
project; ``unmapped`` are findings without a rule (rule_id NULL); ``outside_profile`` are mapped findings of rules that
do not apply (they are stored, flagged, and stay out of the totals).

Storage columns used (DESIGN 3.2): run(id, suite, branch, "commit", dirty, trigger, status, catalogue_version,
settings_hash, mapping_hash, raw_ref); finding(run_id, rule_id, raw_rule, severity, severity_source, path, line,
symbol, message, fingerprint, test_id, outside_profile, value, threshold, unit); recommendation(kind, ...).

Domain: ``domain.fingerprint.fingerprint(*, rule, path, symbol, message, test_id=None, partial=None) -> str``.
"""
import gzip
import json
import unittest

from adapters.driven.mappings_yaml import MappingsYaml
from domain.fingerprint import fingerprint
from support import TESTDATA
from world import BASE_CASES, MAPPING, World, canonical, junit

SEMGREP = TESTDATA / "reports" / "semgrep"
GO = TESTDATA / "reports" / "sample" / "go-test-helper-domain.jsonl"


class IngestCase(unittest.TestCase):
    world_kwargs: dict = {}

    def setUp(self):
        self.w = World(**self.world_kwargs)
        self.addCleanup(self.w.close)

    def post(self, cases, base=True, **kw):
        """Post a JUnit report; ``base`` adds passing tests that match every pattern of suite unit (no stale ones)."""
        r = self.w.post_run(junit(list(cases) + (BASE_CASES if base else [])), **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class StatusTest(IngestCase):
    def test_a_green_run_is_ok_and_counts_nothing(self):
        out = self.post([("m", "stable one", "pass"), ("m", "probe one", "pass")])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["counts"], {"critical": 0, "warning": 0, "note": 0, "unmapped": 0, "outside_profile": 0})
        self.assertEqual(self.w.findings(), [])

    def test_run_row_records_what_was_sent(self):
        out = self.post([("m", "stable one", "pass")], branch="dev", trigger="manual", tool_version="3.2.1")
        row = self.w.runs()[0]
        self.assertEqual((row["id"], row["suite"], row["branch"], row["commit"], row["trigger"], row["status"]),
                         (out["run_id"], "unit", "dev", self.w.main_commit, "manual", "ok"))
        self.assertEqual(row["catalogue_version"], self.w.version)

    def test_empty_junit_is_invalid_not_green(self):
        for body in (b'<testsuites name="t" tests="0"></testsuites>', b"<testsuites/>", b"", b"garbage"):
            with self.subTest(body=body):
                out = self.post_raw(body)
                self.assertEqual(out["status"], "invalid")
                self.assertEqual(out["counts"], {"critical": 0, "warning": 0, "note": 0, "unmapped": 0,
                                                 "outside_profile": 0})
        self.assertEqual({r["status"] for r in self.w.runs()}, {"invalid"})

    def post_raw(self, body, **kw):
        r = self.w.post_run(body, **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_empty_sarif_and_go_reports_are_invalid(self):
        out = self.post_raw(b'{"version":"2.1.0","runs":[]}', format="sarif", suite="semgrep", tool="semgrep")
        self.assertEqual(out["status"], "invalid")
        out = self.post_raw(b'{"Action":"start","Package":"p"}\n', format="go-test-json", suite="go", tool="go-test")
        self.assertEqual(out["status"], "invalid")

    def test_unknown_format_is_invalid(self):
        out = self.post_raw(b"whatever", format="weird-format")
        self.assertEqual(out["status"], "invalid")

    def test_tool_error_status(self):
        r = self.w.post_run(with_report=False, tool_error=2)
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["counts"]["critical"] + out["counts"]["warning"] + out["counts"]["note"], 0)
        self.assertEqual(self.w.runs()[0]["status"], "error")
        self.assertEqual(self.w.findings(), [])

    def test_no_report_and_no_tool_error_is_422(self):
        r = self.w.post_run(with_report=False)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.w.runs(), [])

    def test_dirty_run_is_flagged_not_reproducible(self):
        self.post([("m", "stable one", "pass")], dirty=True)
        self.post([("m", "stable one", "pass")], dirty=False)
        self.assertEqual([bool(r["dirty"]) for r in self.w.runs()], [True, False])

    def test_hashes_of_settings_and_mapping_are_recorded(self):
        self.post([("m", "stable one", "pass")])
        self.w.set_level("strict")
        self.post([("m", "stable one", "pass")])
        a, b = self.w.runs()
        self.assertTrue(a["settings_hash"] and b["settings_hash"])
        self.assertNotEqual(a["settings_hash"], b["settings_hash"])
        from domain.mapping import mapping_hash

        expected = mapping_hash(MappingsYaml(str(self.w.env.mappings_dir)).load("sample"))
        self.assertEqual(a["mapping_hash"], expected)
        self.assertEqual(a["mapping_hash"], b["mapping_hash"])

    def test_raw_report_is_kept_gzipped_in_the_volume(self):
        body = junit([("m", "stable one", "pass")])
        out = self.post_raw(body)
        files = list((self.w.env.data_dir / "raw" / "sample").glob(f"{out['run_id']}.*.gz"))
        self.assertEqual(len(files), 1, list((self.w.env.data_dir).rglob("*")))
        self.assertEqual(gzip.decompress(files[0].read_bytes()), body)
        self.assertEqual(self.w.runs()[0]["raw_ref"], f"raw/sample/{files[0].name}")


class InputChecksTest(IngestCase):
    def test_foreign_commit_422(self):
        """A report of Sample sent into the project ``demo`` is refused (Review Focus 1)."""
        r = self.w.post_run(junit([("m", "stable one", "pass")]), project="demo", branch="local",
                            commit=self.w.main_commit)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("commit", r.text.lower())
        self.assertEqual(self.w.runs("demo"), [])
        self.assertEqual(self.w.findings("demo"), [])

    def test_unknown_or_malformed_commit_422(self):
        for commit in ("0" * 40, "deadbeef", "HEAD", "", "not a sha", "x" * 40):
            with self.subTest(commit=commit):
                r = self.w.post_run(junit([("m", "stable one", "pass")]), commit=commit)
                self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.w.runs(), [])

    def test_a_commit_of_the_project_on_another_branch_is_accepted(self):
        sha = self.w.commit_on("feature/x", message="feat")
        r = self.w.post_run(junit([("m", "stable one", "pass")]), branch="feature/x", commit=sha)
        self.assertEqual(r.status_code, 200, r.text)

    def test_unknown_project_404_lists_the_registry(self):
        r = self.w.post_run(junit([("m", "stable one", "pass")]), project="ghost")
        self.assertEqual(r.status_code, 404)
        self.assertIn("sample", r.text)
        self.assertIn("demo", r.text)

    def test_bad_meta_422(self):
        for body in ('{"suite": "unit"}', "not json", "[]", json.dumps({"suite": "", "tool": "t", "format": "junit",
                                                                         "branch": "dev", "commit": "0" * 40})):
            with self.subTest(meta=body[:30]):
                r = self.w.client.post("/api/projects/sample/runs", headers=self.w.H, data={"meta": body},
                                       files={"report": ("r.xml", junit([("m", "n", "pass")]), "text/xml")})
                self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.w.runs(), [])

    def test_missing_meta_422(self):
        r = self.w.client.post("/api/projects/sample/runs", headers=self.w.H,
                               files={"report": ("r.xml", b"<testsuites/>", "text/xml")})
        self.assertEqual(r.status_code, 422)

    def test_trigger_must_be_agent_or_manual(self):
        r = self.w.post_run(junit([("m", "stable one", "pass")]), trigger="cron")
        self.assertEqual(r.status_code, 422, r.text)

    def test_no_catalogue_version_is_refused_not_silently_green(self):
        w = World(with_catalogue=False)
        try:
            r = w.post_run(junit([("m", "stable one", "pass")]))
            self.assertIn(r.status_code, (409, 422, 503), r.text)
            self.assertEqual(w.runs(), [])
        finally:
            w.close()


class TooLargeTest(IngestCase):
    world_kwargs = {"config": {"ingest": {"max_bytes": 4000, "mcp_max_bytes": 1000}}}

    def test_too_large_413(self):
        big = junit([("m", f"stable {i:06d} " + "x" * 40, "pass") for i in range(200)])
        self.assertGreater(len(big), 4000)
        r = self.w.post_run(big)
        self.assertEqual(r.status_code, 413, r.text)
        self.assertEqual(self.w.runs(), [])

    def test_a_report_under_the_limit_is_accepted(self):
        r = self.w.post_run(junit([("m", "stable one", "pass")]))
        self.assertEqual(r.status_code, 200)


class SeverityAndBucketsTest(IngestCase):
    def test_severity_on_project_level(self):
        """The same report is a warning on ``standard`` and critical on ``strict`` (Review Focus 3)."""
        report = [("m", "probe one", "fail")]
        a = self.post(report)
        self.assertEqual((a["counts"]["critical"], a["counts"]["warning"]), (0, 1))
        self.w.set_level("strict")
        b = self.post(report)
        self.assertEqual((b["counts"]["critical"], b["counts"]["warning"]), (1, 0))
        fa, fb = self.w.findings(run_id=a["run_id"])[0], self.w.findings(run_id=b["run_id"])[0]
        self.assertEqual((fa["rule_id"], fa["severity"], fa["severity_source"]), ("TEST-004", "warning", "catalogue"))
        self.assertEqual((fb["rule_id"], fb["severity"], fb["severity_source"]), ("TEST-004", "critical", "catalogue"))

    def test_override_severity_wins_and_is_marked(self):
        self.w.override("TEST-004", "severity", severity="critical", reason="owner decision")
        out = self.post([("m", "probe one", "fail")])
        self.assertEqual(out["counts"]["critical"], 1)
        f = self.w.findings()[0]
        self.assertEqual((f["severity"], f["severity_source"]), ("critical", "override"))

    def test_one_failing_test_mapped_to_two_rules_gives_two_findings(self):
        out = self.post([("m", "double one", "fail")])
        self.assertEqual({f["rule_id"] for f in self.w.findings()}, {"TEST-018", "SEC-002"})
        self.assertEqual((out["counts"]["critical"], out["counts"]["warning"]), (1, 1))

    def test_a_failing_rule_outside_the_profile_is_stored_flagged_and_not_counted(self):
        out = self.post([("m", "outside one", "fail")])
        self.assertEqual(out["counts"], {"critical": 0, "warning": 0, "note": 0, "unmapped": 0, "outside_profile": 1})
        f = self.w.findings()[0]
        self.assertEqual(f["rule_id"], "ARCH-005")
        self.assertTrue(f["outside_profile"])

    def test_a_disabled_rule_is_outside_the_profile(self):
        self.w.override("TEST-018", "disable", reason="legacy")
        out = self.post([("m", "stable one", "fail")])
        self.assertEqual(out["counts"]["outside_profile"], 1)
        self.assertEqual(out["counts"]["warning"], 0)

    def test_error_elements_count_like_failures(self):
        out = self.post([("m", "probe one", "error")])
        self.assertEqual(out["counts"]["warning"], 1)

    def test_skipped_tests_make_no_findings(self):
        out = self.post([("m", "probe one", "skip"), ("m", "stable one", "pass")])
        self.assertEqual(out["counts"], {"critical": 0, "warning": 0, "note": 0, "unmapped": 0, "outside_profile": 0})

    def test_a_passing_unmapped_test_makes_no_finding(self):
        out = self.post([("m", "mystery", "pass")])
        self.assertEqual(out["counts"]["unmapped"], 0)
        self.assertEqual(self.w.findings(), [])

    def test_a_failing_unmapped_test_is_an_unmapped_finding_with_no_rule(self):
        out = self.post([("m", "mystery one", "fail")])
        self.assertEqual(out["counts"], {"critical": 0, "warning": 0, "note": 0, "unmapped": 1, "outside_profile": 0})
        f = self.w.findings()[0]
        self.assertIsNone(f["rule_id"])
        self.assertEqual((f["raw_rule"], f["test_id"]), ("mystery one", "mystery one"))

    def test_unmapped_policy_ignore_drops_the_finding(self):
        out = self.post([("m", "mystery one", "fail")], suite="quiet", tool="pytest")
        self.assertEqual(out["counts"]["unmapped"], 0)
        self.assertEqual(self.w.findings(), [])

    def test_unmapped_creates_mapping_recommendation(self):
        self.post([("m", "mystery one", "fail"), ("m", "mystery two", "fail")])
        rows = self.w.q("sample", "SELECT kind FROM recommendation")
        self.assertEqual({r["kind"] for r in rows}, {"mapping"})
        self.assertGreaterEqual(len(rows), 1)

    def test_the_same_unmapped_test_does_not_pile_up_recommendations(self):
        self.post([("m", "mystery one", "fail")])
        n = len(self.w.q("sample", "SELECT id FROM recommendation"))
        self.post([("m", "mystery one", "fail")])
        self.assertEqual(len(self.w.q("sample", "SELECT id FROM recommendation")), n)

    def test_stale_pattern_meta_finding(self):
        """A pattern that matched no test of the report is a ``mapping.stale`` note; its rule is not checked."""
        out = self.post([("m", "stable one", "pass")], suite="stale", base=False)
        stale = [f for f in self.w.findings(run_id=out["run_id"]) if f["raw_rule"] == "mapping.stale"]
        patterns = {f["message"] for f in stale}
        self.assertTrue(any("ghost *" in m for m in patterns), patterns)
        self.assertTrue(all(f["severity"] in ("warning", "note") for f in stale))
        self.assertTrue(all(f["rule_id"] is None for f in stale))
        # the stale-pattern meta findings are a mapping problem, not a violation of a project rule
        self.assertEqual(out["counts"]["critical"], 0)


class OtherFormatsTest(IngestCase):
    def test_sarif_mapped_and_unmapped(self):
        body = (SEMGREP / "findings.sarif").read_bytes()
        out = self.post_raw(body, format="sarif", suite="semgrep", tool="semgrep")
        self.assertIn(out["status"], ("ok", "failed"))
        self.assertEqual(out["counts"], {"critical": 0, "warning": 1, "note": 0, "unmapped": 1, "outside_profile": 0})
        by_raw = {f["raw_rule"]: f for f in self.w.findings()}
        mapped, unmapped = by_raw["rules.no-print-debug"], by_raw["rules.no-eval"]
        self.assertEqual((mapped["rule_id"], mapped["severity"], mapped["severity_source"]),
                         ("TEST-013", "warning", "catalogue"))
        self.assertEqual((mapped["path"], mapped["line"]), ("tree/bad.py", 2))
        # an unmapped finding keeps the tool's level: SARIF "error" is critical, source "tool"
        self.assertEqual((unmapped["rule_id"], unmapped["severity"], unmapped["severity_source"]),
                         (None, "critical", "tool"))

    def post_raw(self, body, **kw):
        r = self.w.post_run(body, **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_clean_sarif_is_ok_with_no_findings(self):
        out = self.post_raw((SEMGREP / "clean.sarif").read_bytes(), format="sarif", suite="semgrep", tool="semgrep")
        self.assertEqual((out["status"], out["counts"]["critical"] + out["counts"]["warning"]), ("ok", 0))

    def test_go_test_json_green_and_failed(self):
        green = GO.read_bytes()
        out = self.post_raw(green, format="go-test-json", suite="go", tool="go-test")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(sum(out["counts"][k] for k in ("critical", "warning", "note", "unmapped")), 0)
        lines = []
        for line in green.decode().splitlines():
            e = json.loads(line)
            if e.get("Test") == "TestBackoffGrowsAndCaps" and e["Action"] == "pass":
                e["Action"] = "fail"
            lines.append(json.dumps(e))
        out = self.post_raw("\n".join(lines).encode(), format="go-test-json", suite="go", tool="go-test")
        self.assertEqual(out["counts"]["warning"], 1)
        self.assertEqual(self.w.findings(run_id=out["run_id"])[0]["rule_id"], "TEST-018")

    def test_canonical_json_rule_id_is_taken_directly(self):
        body = canonical([{"rule_id": "SEC-002", "message": "secret in log", "path": "a.py", "line": 3}], tool="repo")
        out = self.post_raw(body, format="canonical-json", suite="repo", tool="repo")
        self.assertEqual(out["counts"]["critical"], 1)
        f = self.w.findings()[0]
        self.assertEqual((f["rule_id"], f["severity"], f["path"], f["line"]), ("SEC-002", "critical", "a.py", 3))

    def test_canonical_json_unknown_rule_id_is_unmapped(self):
        body = canonical([{"rule_id": "NOPE-999", "message": "x"}], tool="repo")
        out = self.post_raw(body, format="canonical-json", suite="repo", tool="repo")
        self.assertEqual(out["counts"]["unmapped"], 1)
        self.assertIsNone(self.w.findings()[0]["rule_id"])

    def test_canonical_json_rule_outside_the_profile(self):
        body = canonical([{"rule_id": "ARCH-005", "message": "x"}], tool="repo")
        out = self.post_raw(body, format="canonical-json", suite="repo", tool="repo")
        self.assertEqual(out["counts"]["outside_profile"], 1)

    def test_measurement_over_the_threshold_is_a_finding(self):
        body = canonical([{"rule_id": "TEST-011", "message": "suite time", "value": 12.5, "threshold": 10,
                           "unit": "s"}])
        out = self.post_raw(body, format="canonical-json", suite="timing", tool="timing")
        self.assertEqual(out["counts"]["warning"], 1)
        f = self.w.findings()[0]
        self.assertEqual((f["rule_id"], f["value"], f["threshold"], f["unit"]), ("TEST-011", 12.5, 10, "s"))

    def test_measurement_under_the_threshold_or_without_a_number_is_not_a_finding(self):
        for value in (7.0, 10, None):
            with self.subTest(value=value):
                body = canonical([{"rule_id": "TEST-011", "message": "suite time", "value": value, "threshold": 10,
                                   "unit": "s"}])
                out = self.post_raw(body, format="canonical-json", suite="timing", tool="timing")
                self.assertEqual(out["status"], "ok")
                self.assertEqual(sum(out["counts"].values()), 0)
        self.assertEqual(self.w.findings(), [])

    def test_empty_canonical_json_is_invalid(self):
        out = self.post_raw(canonical([], tests_total=0), format="canonical-json", suite="repo", tool="repo")
        self.assertEqual(out["status"], "invalid")


class IndependenceAtIngestTest(unittest.TestCase):
    """Same rule ids, same fingerprints, in two projects: nothing crosses (Review Focus 1)."""

    def setUp(self):
        self.w = World(extra_mappings={"demo": dict(MAPPING, project="demo")})
        self.addCleanup(self.w.close)

    def test_identical_reports_in_two_projects_stay_apart(self):
        rep = junit([("m", "probe one", "fail")] + BASE_CASES)
        a = self.w.post_run(rep, project="sample")
        b = self.w.post_run(rep, project="demo", branch="local", commit=self.w.other_commit)
        self.assertEqual((a.status_code, b.status_code), (200, 200), (a.text, b.text))
        fa, fc = self.w.findings("sample"), self.w.findings("demo")
        self.assertEqual(len(fa), 1)
        self.assertEqual(len(fc), 1)
        self.assertEqual(fa[0]["fingerprint"], fc[0]["fingerprint"], "same finding, same fingerprint, own file")
        self.assertEqual(len(self.w.runs("sample")), 1)
        self.assertEqual(len(self.w.runs("demo")), 1)
        self.assertNotEqual(self.w.env.project_db("sample"), self.w.env.project_db("demo"))

    def test_raw_reports_live_under_the_project_key(self):
        rep = junit([("m", "stable one", "pass")] + BASE_CASES)
        self.w.post_run(rep, project="sample")
        self.w.post_run(rep, project="demo", branch="local", commit=self.w.other_commit)
        self.assertEqual(len(list((self.w.env.data_dir / "raw" / "sample").glob("*.gz"))), 1)
        self.assertEqual(len(list((self.w.env.data_dir / "raw" / "demo").glob("*.gz"))), 1)


class FingerprintTest(unittest.TestCase):
    base = dict(rule="TEST-004", path="web/src/a.ts", symbol=None, message="imports a forbidden module at line 10")

    def test_stable_across_line_shift(self):
        a = fingerprint(**self.base)
        b = fingerprint(**dict(self.base, message="imports a forbidden module at line 15"))
        self.assertEqual(a, b)
        c = fingerprint(**dict(self.base, message="web/src/a.ts:10: imports a forbidden module"))
        d = fingerprint(**dict(self.base, message="web/src/a.ts:42: imports a forbidden module"))
        self.assertEqual(c, d)

    def test_differs_by_rule_path_and_message_text(self):
        a = fingerprint(**self.base)
        self.assertNotEqual(a, fingerprint(**dict(self.base, rule="TEST-018")))
        self.assertNotEqual(a, fingerprint(**dict(self.base, path="web/src/b.ts")))
        self.assertNotEqual(a, fingerprint(**dict(self.base, message="a different complaint")))

    def test_symbol_replaces_the_message(self):
        a = fingerprint(**dict(self.base, symbol="pkg.f", message="m1"))
        b = fingerprint(**dict(self.base, symbol="pkg.f", message="completely different"))
        self.assertEqual(a, b)
        self.assertNotEqual(a, fingerprint(**dict(self.base, symbol="pkg.g", message="m1")))

    def test_partial_fingerprint_of_the_tool_is_used_when_present(self):
        a = fingerprint(**dict(self.base, partial="abc"))
        b = fingerprint(**dict(self.base, partial="abc", path="elsewhere.ts", message="other"))
        self.assertEqual(a, b)
        self.assertNotEqual(a, fingerprint(**dict(self.base, partial="abd")))

    def test_a_finding_without_a_place_is_the_rule_and_the_test(self):
        base = dict(rule="TEST-004", path=None, symbol=None, message="expected 3 got 4", test_id="probe one")
        a = fingerprint(**base)
        self.assertEqual(a, fingerprint(**dict(base, message="expected 5 got 6")))
        self.assertNotEqual(a, fingerprint(**dict(base, test_id="probe two")))
        self.assertNotEqual(a, fingerprint(**dict(base, rule="TEST-018")))

    def test_is_a_sha256_hex_and_deterministic(self):
        a = fingerprint(**self.base)
        self.assertRegex(a, r"^[0-9a-f]{64}$")
        self.assertEqual(a, fingerprint(**self.base))


class FingerprintStoredTest(IngestCase):
    def test_fingerprint_stable_across_line_shift_through_the_service(self):
        body = json.dumps({"tool": "t", "tests_total": 1, "findings": [
            {"rule_id": "SEC-002", "path": "a.py", "line": 10, "message": "secret at line 10"}]})
        body2 = json.dumps({"tool": "t", "tests_total": 1, "findings": [
            {"rule_id": "SEC-002", "path": "a.py", "line": 25, "message": "secret at line 25"}]})
        self.w.post_run(body.encode(), format="canonical-json", suite="repo", tool="t")
        self.w.post_run(body2.encode(), format="canonical-json", suite="repo", tool="t")
        f = self.w.findings()
        self.assertEqual(len(f), 2)
        self.assertEqual(f[0]["fingerprint"], f[1]["fingerprint"])
        self.assertNotEqual((f[0]["line"]), f[1]["line"])


if __name__ == "__main__":
    unittest.main()
