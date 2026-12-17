"""``tests_total``: how many checks a report held, stored per run and exposed to the pages (schema v3).

Counts come from the parsers (JUnit test cases, ``go test -json`` finished tests, canonical ``tests_total``); a format
that cannot say (SARIF) and a run without a report have none (``null``), never a made-up zero.
"""
import json
import sqlite3
import unittest

from adapters.driven.sqlite_project_store import SCHEMA_VERSION
from support import Env, make_settings
from world import BASE_CASES, World, canonical, junit

GO_REPORT = b"\n".join(json.dumps(x).encode() for x in (
    {"Action": "run", "Package": "p", "Test": "TestA"}, {"Action": "pass", "Package": "p", "Test": "TestA"},
    {"Action": "run", "Package": "p", "Test": "TestB"}, {"Action": "pass", "Package": "p", "Test": "TestB"},
    {"Action": "pass", "Package": "p"})) + b"\n"
SARIF_REPORT = json.dumps({"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "semgrep"}}, "results": []}]}).encode()


class TestsTotalIngestTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def post(self, report, **kw):
        r = self.w.post_run(report, **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["run_id"]

    def detail(self, run_id):
        r = self.w.client.get(f"/api/projects/sample/runs/{run_id}", headers=self.w.H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_junit_stores_the_number_of_test_cases(self):
        run_id = self.post(junit([("m", "probe A", "fail")] + BASE_CASES))
        self.assertEqual(self.detail(run_id)["tests_total"], 1 + len(BASE_CASES))

    def test_go_test_json_stores_the_finished_tests(self):
        run_id = self.post(GO_REPORT, suite="go", format="go-test-json", tool="go-test")
        self.assertEqual(self.detail(run_id)["tests_total"], 2)

    def test_canonical_json_stores_the_declared_number(self):
        run_id = self.post(canonical([], tests_total=7), suite="semgrep", format="canonical-json", tool="timing")
        self.assertEqual(self.detail(run_id)["tests_total"], 7)

    def test_a_format_that_cannot_count_has_none(self):
        run_id = self.post(SARIF_REPORT, suite="semgrep", format="sarif", tool="semgrep")
        self.assertIsNone(self.detail(run_id)["tests_total"])

    def test_a_tool_error_without_a_report_has_none(self):
        r = self.w.post_run(with_report=False, tool_error=2)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(self.detail(r.json()["run_id"])["tests_total"])

    def test_the_runs_list_and_the_summary_expose_it(self):
        run_id = self.post(junit([("m", "probe A", "pass")] + BASE_CASES))
        expected = 1 + len(BASE_CASES)
        runs = self.w.client.get("/api/projects/sample/runs", headers=self.w.H).json()["runs"]
        self.assertEqual([r["tests_total"] for r in runs if r["id"] == run_id], [expected])
        suites = self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["suites"]
        self.assertEqual([s["tests_total"] for s in suites if s["run_id"] == run_id], [expected])


class SchemaV3MigrationTest(unittest.TestCase):
    """Migration 2 -> 3 adds ``run.tests_total`` and is idempotent like 1 -> 2 (a column already there is skipped)."""

    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.run_id = self.w.post_run(junit([("m", "probe A", "fail")] + BASE_CASES)).json()["run_id"]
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
                    con.execute("SELECT id, suite, tests_total FROM run").fetchall())
        finally:
            con.close()

    def test_a_fresh_database_is_at_the_current_version_with_the_column(self):
        columns, version, _ = self.info()
        self.assertIn("tests_total", columns)
        self.assertEqual(version, SCHEMA_VERSION)

    def test_a_version_2_database_gets_the_column_keeps_its_runs_and_is_backed_up(self):
        self.sql("ALTER TABLE run DROP COLUMN tests_total", "PRAGMA user_version = 2")
        before = self.w.env.sha256_of(self.path)
        self.reopen()
        columns, version, rows = self.info()
        self.assertIn("tests_total", columns)
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertEqual(rows, [(self.run_id, "unit", None)], "old runs keep their data; the count is unknown (null)")
        backups = list(self.path.parent.glob("sample.db.bak-v2-*"))
        self.assertEqual([self.w.env.sha256_of(b) for b in backups], [before])

    def test_a_version_2_database_that_already_has_the_column_migrates_without_error(self):
        self.sql("PRAGMA user_version = 2")  # the column is present: a half-applied or hand-fixed database
        self.reopen()
        columns, version, rows = self.info()
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertEqual(rows, [(self.run_id, "unit", 1 + len(BASE_CASES))], "the stored count is untouched")
        self.assertEqual(len([c for c in columns if c == "tests_total"]), 1)

    def test_reopening_a_current_database_changes_nothing(self):
        before = self.w.env.sha256_of(self.path)
        self.reopen()
        self.assertEqual(self.w.env.sha256_of(self.path), before)
        self.assertEqual(list(self.path.parent.glob("sample.db.bak*")), [])


if __name__ == "__main__":
    unittest.main()
