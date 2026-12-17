"""``tests_skipped`` stored per run (schema v4): ingest -> store -> run detail, runs list and summary suites; migration 3 -> 4.

A run's skipped count comes from the parser and is NOT part of ``tests_total``.  A run without a report, a format that
cannot say (SARIF) and a run recorded before v4 all read 0 (never null): the column is ``NOT NULL DEFAULT 0``.
"""
import json
import sqlite3
import unittest

from adapters.driven.sqlite_project_store import SCHEMA_VERSION
from support import make_settings
from world import BASE_CASES, World, canonical, junit

SARIF = json.dumps({"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "semgrep"}}, "results": []}]}).encode()
GO = b"\n".join(json.dumps(x).encode() for x in (
    {"Action": "run", "Package": "p", "Test": "TestA"}, {"Action": "pass", "Package": "p", "Test": "TestA"},
    {"Action": "run", "Package": "p", "Test": "TestB"}, {"Action": "skip", "Package": "p", "Test": "TestB"},
    {"Action": "pass", "Package": "p"})) + b"\n"


class SkippedIngestToApiTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def post(self, report, **kw):
        r = self.w.post_run(report, **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["run_id"]

    def get(self, path):
        r = self.w.client.get(f"/api/projects/sample{path}", headers=self.w.H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_junit_skipped_cases_reach_the_run_detail_apart_from_the_total(self):
        run_id = self.post(junit(BASE_CASES + [("m", "x1", "skip"), ("m", "x2", "skip"), ("m", "x3", "skip")]))
        d = self.get(f"/runs/{run_id}")
        self.assertEqual((d["tests_total"], d["tests_skipped"]), (len(BASE_CASES), 3))

    def test_go_test_json_skips_reach_the_run_detail(self):
        run_id = self.post(GO, suite="go", format="go-test-json", tool="go-test")
        d = self.get(f"/runs/{run_id}")
        self.assertEqual((d["tests_total"], d["tests_skipped"]), (1, 1))

    def test_the_runs_list_carries_it_per_run(self):
        a = self.post(junit(BASE_CASES + [("m", "s", "skip")]))
        b = self.post(junit(BASE_CASES))
        runs = {r["id"]: r for r in self.get("/runs")["runs"]}
        self.assertEqual((runs[a]["tests_skipped"], runs[b]["tests_skipped"]), (1, 0))

    def test_the_summary_suites_carry_it(self):
        run_id = self.post(junit(BASE_CASES + [("m", "s1", "skip"), ("m", "s2", "skip")]))
        suites = self.get("/summary")["suites"]
        self.assertEqual([(s["tests_total"], s["tests_skipped"]) for s in suites if s["run_id"] == run_id],
                         [(len(BASE_CASES), 2)])

    def test_a_report_without_skips_reads_zero_not_null(self):
        run_id = self.post(junit(BASE_CASES))
        self.assertEqual(self.get(f"/runs/{run_id}")["tests_skipped"], 0)

    def test_a_format_that_cannot_count_and_a_run_without_a_report_read_zero(self):
        sarif = self.post(SARIF, suite="semgrep", format="sarif", tool="semgrep")
        self.assertEqual(self.get(f"/runs/{sarif}")["tests_skipped"], 0)
        r = self.w.post_run(with_report=False, tool_error=2)
        self.assertEqual(self.get(f"/runs/{r.json()['run_id']}")["tests_skipped"], 0)

    def test_a_canonical_report_reads_zero(self):
        run_id = self.post(canonical([], tests_total=7), suite="semgrep", format="canonical-json", tool="timing")
        self.assertEqual(self.get(f"/runs/{run_id}")["tests_skipped"], 0)

    def test_an_all_skipped_report_is_invalid_and_the_reason_carries_the_number(self):
        run_id = self.post(junit([("m", "a", "skip"), ("m", "b", "skip")]))
        d = self.get(f"/runs/{run_id}")
        self.assertEqual(d["status"], "invalid")
        self.assertIn("all 2 tests", d["reason"])

    def test_skips_do_not_change_the_findings_or_the_counts(self):
        plain = self.post(junit([("m", "probe A", "fail")] + BASE_CASES))
        skippy = self.post(junit([("m", "probe A", "fail")] + BASE_CASES + [("m", "stable z", "skip")]))
        a, b = self.get(f"/runs/{plain}"), self.get(f"/runs/{skippy}")
        self.assertEqual(a["counts"], b["counts"])
        self.assertEqual(len(a["findings"]), len(b["findings"]))
        self.assertEqual(a["tests_total"], b["tests_total"])


class SchemaV4MigrationTest(unittest.TestCase):
    """Migration 3 -> 4 adds ``run.tests_skipped``; idempotent (a column already there is skipped) and backed up first."""

    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.run_id = self.w.post_run(junit([("m", "probe A", "fail"), ("m", "s", "skip")] + BASE_CASES)).json()["run_id"]
        self.path = self.w.env.project_db("sample")

    def sql(self, *statements):
        con = sqlite3.connect(self.path)
        try:
            for s in statements:
                con.execute(s)
            con.commit()
        finally:
            con.close()

    def reopen(self):
        store, svc = make_settings(self.w.env)
        try:
            svc.get("sample")
        finally:
            store.close()

    def info(self):
        con = sqlite3.connect(self.path)
        try:
            return ({r[1] for r in con.execute("PRAGMA table_info(run)")}, con.execute("PRAGMA user_version").fetchone()[0],
                    con.execute("SELECT id, suite, tests_total, tests_skipped FROM run").fetchall())
        finally:
            con.close()

    def test_a_fresh_database_has_the_column_at_version_4(self):
        columns, version, rows = self.info()
        self.assertIn("tests_skipped", columns)
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertEqual(rows[0][3], 1)

    def test_a_version_3_database_gets_the_column_zero_for_old_runs_and_is_backed_up_first(self):
        self.sql("ALTER TABLE run DROP COLUMN tests_skipped", "PRAGMA user_version = 3")
        before = self.w.env.sha256_of(self.path)
        self.reopen()
        columns, version, rows = self.info()
        self.assertIn("tests_skipped", columns)
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertEqual([(r[0], r[1], r[3]) for r in rows], [(self.run_id, "unit", 0)], "old runs read 0 skipped")
        self.assertEqual(rows[0][2], 1 + len(BASE_CASES), "the rest of the run is untouched")
        backups = list(self.path.parent.glob("sample.db.bak-v3-*"))
        self.assertEqual([self.w.env.sha256_of(b) for b in backups], [before], "a byte copy of the v3 file, taken before")

    def test_a_version_3_database_that_already_has_the_column_migrates_without_error(self):
        self.sql("PRAGMA user_version = 3")  # column present: a half-applied or hand-fixed database
        self.reopen()
        columns, version, rows = self.info()
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertEqual(rows[0][3], 1, "the stored skipped count is untouched")
        self.assertEqual(len([c for c in columns if c == "tests_skipped"]), 1)

    def test_migrating_twice_is_the_same_as_once(self):
        self.sql("ALTER TABLE run DROP COLUMN tests_skipped", "PRAGMA user_version = 3")
        self.reopen()
        once = self.w.env.sha256_of(self.path)
        self.reopen()
        self.assertEqual(self.w.env.sha256_of(self.path), once)
        self.assertEqual(len(list(self.path.parent.glob("sample.db.bak-v3-*"))), 1, "no second backup")

    def test_a_version_2_database_walks_both_steps_with_one_backup_of_v2(self):
        self.sql("ALTER TABLE run DROP COLUMN tests_skipped", "ALTER TABLE run DROP COLUMN tests_total", "PRAGMA user_version = 2")
        self.reopen()
        columns, version, rows = self.info()
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertTrue({"tests_total", "tests_skipped"} <= columns)
        self.assertEqual([(r[2], r[3]) for r in rows], [(None, 0)])
        self.assertEqual(len(list(self.path.parent.glob("sample.db.bak-v2-*"))), 1)

    def test_reopening_a_version_4_database_changes_nothing(self):
        before = self.w.env.sha256_of(self.path)
        self.reopen()
        self.assertEqual(self.w.env.sha256_of(self.path), before)
        self.assertEqual(list(self.path.parent.glob("sample.db.bak*")), [])

    def test_a_database_newer_than_the_service_is_refused(self):
        self.sql(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        with self.assertRaises(RuntimeError):
            self.reopen()


if __name__ == "__main__":
    unittest.main()
