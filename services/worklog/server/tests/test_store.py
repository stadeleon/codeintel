import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone

import seed
import store
from store import Db, normalize_ticket, open_store

# neutral synthetic seed (testdata/seed); WORKLOG_SEED_DIR points elsewhere only on purpose
SEED_DIR = os.environ.get("WORKLOG_SEED_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdata", "seed"))


class Clock:
    def __init__(self, dt):
        self.dt = dt

    def __call__(self):
        return self.dt


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "worklog.db")
        self.clock = Clock(utc(2026, 11, 17, 8, 0))
        self.s = open_store(self.path, clock=self.clock)

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def test_start_stop_two_intervals(self):
        wid = self.s.work_start(["DEMO-1"], "first")
        self.clock.dt = utc(2026, 11, 17, 8, 30)
        self.s.work_stop(wid)
        self.clock.dt = utc(2026, 11, 17, 9, 0)
        self.assertEqual(self.s.work_start([], None, work_id=wid), wid)
        self.clock.dt = utc(2026, 11, 17, 9, 45)
        self.s.work_stop(wid, description="Did the thing.")
        w = self.s.get_work(wid)
        self.assertEqual(self.s.work_minutes(w), 75)
        self.assertEqual(w["description"], "Did the thing.")
        self.assertEqual(len(w["intervals"]), 2)

    def test_open_interval_counts_until_now(self):
        wid = self.s.work_start(["DEMO-1"], "x")
        self.clock.dt = utc(2026, 11, 17, 8, 20)
        self.assertEqual(self.s.work_minutes(self.s.get_work(wid)), 20)

    def test_stop_without_open_interval_errors(self):
        wid = self.s.work_start(["DEMO-1"], "x")
        self.s.work_stop(wid)
        with self.assertRaises(ValueError):
            self.s.work_stop(wid)

    def test_start_twice_errors(self):
        wid = self.s.work_start(["DEMO-1"], "x")
        with self.assertRaises(ValueError):
            self.s.work_start([], None, work_id=wid)

    def test_unknown_work_errors(self):
        with self.assertRaises(KeyError):
            self.s.work_stop(999)

    def test_work_add_intervals_warsaw_naive(self):
        wid = self.s.work_add(["399", "demo-400"], [("2026-11-17T09:00", "2026-11-17T10:30")], "Batch.")
        w = self.s.get_work(wid)
        self.assertEqual(w["tickets"], ["DEMO-399", "DEMO-400"])
        self.assertEqual(w["intervals"][0]["start_utc"], "2026-11-17T08:00:00.000000Z")
        self.assertEqual(self.s.work_minutes(w), 90)

    def test_work_add_rejects_reversed_interval(self):
        with self.assertRaises(ValueError):
            self.s.work_add(["DEMO-1"], [("2026-11-17T10:00", "2026-11-17T09:00")], "x")

    def test_ticket_normalization(self):
        self.assertEqual(normalize_ticket("399"), "DEMO-399")
        self.assertEqual(normalize_ticket(" demo-7 "), "DEMO-7")
        for bad in ("OPS-1", "DEMO-", "DEMO-1a", "", "1;DROP", "DEMO-0", "DEMO-00"):
            with self.assertRaises(ValueError):
                normalize_ticket(bad)
        self.assertEqual(normalize_ticket("DEMO-07"), "DEMO-7")  # канонічна форма Jira — без нулів

    def test_ticket_normalization_with_digits(self):
        for t in ("SMP-01", "smp-1", "1", "SMP-001"):
            self.assertEqual(normalize_ticket(t, ("SMP",), 2), "SMP-01")
        self.assertEqual(normalize_ticket("SMP-123", ("SMP",), 2), "SMP-123")
        s = self.s.dbo.project("sample", keys=("SMP",), digits=2)
        wid = s.work_add(["smp-3"], [("2026-11-20T23:00", "2026-11-20T23:30")], "x")
        self.assertEqual(s.get_work(wid)["tickets"], ["SMP-03"])

    def test_hours_override_and_estimate_cleared(self):
        wid = self.s.work_add(["DEMO-1"], [("2026-11-17T09:00", "2026-11-17T09:30")], "x", minutes=60,
                              estimate=True)
        self.s.update_work(wid, minutes=45)
        w = self.s.get_work(wid)
        self.assertEqual(self.s.work_minutes(w), 45)
        self.assertFalse(w["estimate"])

    def test_seed_counts(self):
        n = seed.load_if_empty(self.s, SEED_DIR)
        self.assertEqual(n, {"buffer": 4, "logged": 3})
        self.assertEqual(seed.load_if_empty(self.s, SEED_DIR), {"buffer": 0, "logged": 0})
        works = self.s.list_works()
        self.assertEqual(len(works), 7)
        w399 = [w for w in works if w["hint_key"] == "DEMO-399"][0]
        self.assertEqual(w399["hint_started"], "2026-11-17T09:00")
        self.assertEqual(self.s.work_minutes(w399), 60)
        rel = [w for w in works if w["description"].startswith("Production release 2026-11-15")][0]
        self.assertEqual(len(rel["tickets"]), 9)
        self.assertEqual(self.s.work_minutes(rel), 180)
        self.assertTrue(rel["estimate"])

    def test_migration_backup_created(self):
        self.s.close()
        store.MIGRATIONS.append(["CREATE TABLE IF NOT EXISTS extra_test(x INTEGER)"])
        try:
            s2 = Db(self.path, clock=self.clock)
            s2.close()
        finally:
            store.MIGRATIONS.pop()
        backups = [f for f in os.listdir(self.tmp.name) if f.startswith("worklog.db.bak-")]
        self.assertEqual(len(backups), 1)
        con = sqlite3.connect(os.path.join(self.tmp.name, backups[0]))
        self.assertEqual(con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], str(len(store.MIGRATIONS)))
        con.close()
        self.s = open_store(self.path, clock=self.clock)

    def test_schedule_roundtrip(self):
        self.s.save_schedule("abc", {"k": 1})
        self.assertEqual(self.s.get_schedule("abc")["payload"], {"k": 1})
        self.assertEqual(self.s.get_schedule("abc")["status"], "draft")
        self.s.set_schedule_status("abc", "done")
        self.assertEqual(self.s.get_schedule("abc")["status"], "done")


    def test_projects_isolated(self):
        other = self.s.dbo.project("other", keys=("OPS",))
        a = self.s.create_work(["DEMO-1"], "x", "mcp", minutes=60)
        b = other.create_work(["OPS-2"], "y", "mcp", minutes=30)
        self.assertEqual([w["id"] for w in self.s.list_works()], [a])
        self.assertEqual([w["id"] for w in other.list_works()], [b])
        for call in (lambda: other.get_work(a), lambda: other.work_stop(a), lambda: other.update_work(a, 5),
                     lambda: other.set_match("1", a)):
            with self.assertRaises(KeyError):
                call()
        with self.assertRaises(ValueError):
            other.create_work(["DEMO-1"], "x", "mcp")
        self.assertEqual(other.get_work(b)["tickets"], ["OPS-2"])
        self.s.replace_jira_worklogs([{"id": "1", "issue_key": "DEMO-1", "started_utc": "2026-11-17T08:00:00Z",
                                       "seconds": 60}], "2026-11-01T00:00:00Z")
        other.replace_jira_worklogs([{"id": "1", "issue_key": "OPS-2", "started_utc": "2026-11-17T08:00:00Z",
                                      "seconds": 120}], "2026-11-01T00:00:00Z")
        other.replace_jira_worklogs([], "2026-11-01T00:00:00Z")
        self.assertEqual([w["issue_key"] for w in self.s.jira_worklogs()], ["DEMO-1"])
        self.assertEqual(other.jira_worklogs(), [])
        self.s.meta_set("x", "1")
        self.assertIsNone(other.meta_get("x"))
        self.s.save_schedule("s", {})
        self.assertIsNone(other.get_schedule("s"))

    def test_normalize_with_project_keys(self):
        self.assertEqual(normalize_ticket("7", ("OPS", "INF")), "OPS-7")
        self.assertEqual(normalize_ticket("inf-3", ("OPS", "INF")), "INF-3")
        with self.assertRaises(ValueError):
            normalize_ticket("DEMO-3", ("OPS",))

    def test_naive_interval_in_project_tz(self):
        from zoneinfo import ZoneInfo
        kyiv = self.s.dbo.project("k", tz=ZoneInfo("Europe/Kyiv"), keys=("OPS",))
        wid = kyiv.work_add(["OPS-1"], [("2026-11-17T09:00", "2026-11-17T10:00")], "x")
        self.assertEqual(kyiv.get_work(wid)["intervals"][0]["start_utc"], "2026-11-17T07:00:00.000000Z")


    def test_stop_adds_interval_to_manual_hours(self):
        wid = self.s.work_start(["DEMO-1"], "x")
        self.clock.dt = utc(2026, 11, 17, 8, 30)
        self.s.work_stop(wid)
        self.s.update_work(wid, minutes=60)
        self.clock.dt = utc(2026, 11, 17, 9, 0)
        self.s.work_start([], None, work_id=wid)
        self.clock.dt = utc(2026, 11, 17, 9, 45)
        self.s.work_stop(wid)
        self.assertEqual(self.s.work_minutes(self.s.get_work(wid)), 105)

    def test_start_without_ticket_refused(self):
        with self.assertRaises(ValueError):
            self.s.work_start([], "x")

    def test_seed_is_atomic(self):
        import shutil
        bad = os.path.join(self.tmp.name, "seed")
        shutil.copytree(SEED_DIR, bad)
        with open(os.path.join(bad, "jira-2026-11-18-logged.tsv"), "w") as f:
            f.write("OPS-1\t09:00\t60\tBroken.\n")
        with self.assertRaises(ValueError):
            seed.load_if_empty(self.s, bad)
        self.assertEqual(self.s.list_works(), [])
        self.assertIsNone(self.s.meta_get("seeded"))
        self.assertEqual(seed.load_if_empty(self.s, SEED_DIR), {"buffer": 4, "logged": 3})


    def test_migration_v1_to_v2_keeps_matches_manual(self):
        import sqlite3 as sq
        self.s.close()
        path = os.path.join(self.tmp.name, "v1.db")
        con = sq.connect(path)
        for sql in store.MIGRATIONS[0]:
            con.execute(sql)
        con.execute("INSERT INTO meta(key, value) VALUES('schema_version', '1')")
        con.execute("INSERT INTO works(project, tickets, description, source, created_at, minutes_override)"
                    " VALUES('demo', '[\"DEMO-1\"]', 'm', 'jira', 'x', 60)")
        con.execute("INSERT INTO matches(project, worklog_id, work_id) VALUES('demo', '77', 1)")
        con.commit()
        con.close()
        s2 = open_store(path, clock=self.clock)
        try:
            self.assertEqual(s2.matches(), {"77": 1})
            self.assertEqual(s2.matches(auto=True), {})
            self.assertTrue(any(f.startswith("v1.db.bak-v1-") for f in os.listdir(self.tmp.name)))
        finally:
            s2.close()
        self.s = open_store(self.path, clock=self.clock)


if __name__ == "__main__":
    unittest.main()
