"""Store, closer and Service level day-close behaviour: schema v6, precision, closed-day refusals, closer."""
import os
import shutil
import sqlite3
import threading
import unittest
from datetime import date, datetime, timezone
from unittest import mock

import app as appmod
import closer
import seed
import standup as standupmod
import store as storemod
from daytest_env import SAMPLE, TZ, UTC, Clock, DayEnv, local
from store import Db, from_utc_str, to_utc_us


# ------------------------------------------------------------------ migration v6
def make_v5(path):
    """A database exactly as schema v5 left it (migrations 1..5), with second-format interval strings."""
    conn = sqlite3.connect(path)
    for sqls in storemod.MIGRATIONS[:5]:
        for sql in sqls:
            conn.execute(sql)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', '5')")
    conn.execute("INSERT INTO works(project, tickets, description, source, created_at)"
                 " VALUES('demo','[\"DEMO-1\"]','a','mcp','2026-11-16T08:00:00Z')")
    conn.execute("INSERT INTO intervals(work_id, start_utc, end_utc) VALUES(1,'2026-11-16T08:00:00Z','2026-11-16T10:30:00Z')")
    conn.execute("INSERT INTO intervals(work_id, start_utc, end_utc) VALUES(1,'2026-11-16T12:00:00Z',NULL)")
    conn.execute("INSERT INTO jira_worklogs(project, id, issue_key, started_utc, seconds, synced_at)"
                 " VALUES('demo','10','DEMO-1','2026-11-16T09:00:00Z',3600,'2026-11-16T11:00:00Z')")
    conn.execute("INSERT INTO schedules(id, project, payload, status, created_at) VALUES('s1','demo','{}','pending','2026-11-16T11:00:00Z')")
    conn.execute("INSERT INTO expected(schedule_id, seq, row_id, issue_key, started_utc, seconds, covers_min)"
                 " VALUES('s1',0,1,'DEMO-1','2026-11-16T09:00:00Z',3600,60)")
    conn.execute("INSERT INTO standups(project, standup_date, logged_date, title, source, text, created_at, updated_at)"
                 " VALUES('demo','2026-11-17','2026-11-16','t','auto','x','2026-11-17T08:00:00Z','2026-11-17T08:00:00Z')")
    conn.commit()
    conn.close()


class MigrationV6Test(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "w.db")
        self.clock = Clock(datetime(2026, 11, 29, 20, 0, 5, tzinfo=UTC))

    def baks(self):
        return sorted(f for f in os.listdir(self.tmp.name) if ".bak-" in f)

    def test_v7_is_the_current_schema_version(self):
        self.assertEqual(len(storemod.MIGRATIONS), 7)   # v7: ticket_briefs (опис тікета для стендапу)

    def test_migration_rewrites_intervals_keeps_values_and_makes_backup(self):
        make_v5(self.path)
        db = Db(self.path, clock=self.clock)
        self.addCleanup(db.close)
        self.assertEqual(db.meta_get("schema_version"), str(len(storemod.MIGRATIONS)))
        ivs = [tuple(r) for r in db.q("SELECT start_utc, end_utc FROM intervals ORDER BY id")]
        self.assertEqual(ivs, [("2026-11-16T08:00:00.000000Z", "2026-11-16T10:30:00.000000Z"),
                               ("2026-11-16T12:00:00.000000Z", None)])
        self.assertEqual(self.baks(), ["w.db.bak-v5-20261129T200005Z"])
        bak = sqlite3.connect(os.path.join(self.tmp.name, self.baks()[0]))
        self.addCleanup(bak.close)
        self.assertEqual(bak.execute("SELECT start_utc FROM intervals ORDER BY id").fetchall()[0][0], "2026-11-16T08:00:00Z")
        self.assertEqual(bak.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "5")

    def test_backup_is_a_usable_v5_database_for_rollback(self):
        make_v5(self.path)
        Db(self.path, clock=self.clock).close()
        restored = os.path.join(self.tmp.name, "restored.db")
        shutil.copy(os.path.join(self.tmp.name, self.baks()[0]), restored)
        conn = sqlite3.connect(restored)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT count(*) FROM intervals WHERE length(start_utc)=20").fetchone()[0], 2)
        self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='day_closes'").fetchone())

    def test_migration_creates_tables_and_indexes(self):
        make_v5(self.path)
        db = Db(self.path, clock=self.clock)
        self.addCleanup(db.close)
        names = {r[0] for r in db.q("SELECT name FROM sqlite_master")}
        self.assertTrue({"day_closes", "day_close_log", "standups_day", "intervals_start"} <= names)

    def test_jira_and_other_tables_keep_second_format(self):
        make_v5(self.path)
        db = Db(self.path, clock=self.clock)
        self.addCleanup(db.close)
        self.assertEqual(db.q("SELECT started_utc FROM jira_worklogs")[0][0], "2026-11-16T09:00:00Z")
        self.assertEqual(db.q("SELECT started_utc FROM expected")[0][0], "2026-11-16T09:00:00Z")
        self.assertEqual(db.q("SELECT created_at FROM schedules")[0][0], "2026-11-16T11:00:00Z")
        self.assertEqual(db.q("SELECT created_at FROM standups")[0][0], "2026-11-17T08:00:00Z")

    def test_new_writes_to_non_interval_tables_stay_second_format(self):
        st = Db(os.path.join(self.tmp.name, "n.db"), clock=self.clock).project("demo")
        self.addCleanup(st.dbo.close)
        wid = st.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "x")
        self.assertEqual(len(st.db.execute("SELECT created_at FROM works WHERE id=?", (wid,)).fetchone()[0]), 20)
        sid = st.standup_create("2026-11-17", "text")["id"]
        self.assertEqual(len(st.db.execute("SELECT created_at FROM standups WHERE id=?", (sid,)).fetchone()[0]), 20)

    def test_migration_is_idempotent_and_makes_no_second_backup(self):
        make_v5(self.path)
        Db(self.path, clock=self.clock).close()
        self.clock.now = datetime(2026, 11, 29, 21, 0, 0, tzinfo=UTC)
        Db(self.path, clock=self.clock).close()
        self.assertEqual(len(self.baks()), 1)

    def test_fresh_database_has_no_backup(self):
        Db(self.path, clock=self.clock).close()
        self.assertEqual(self.baks(), [])

    def test_migrated_rows_with_fraction_order_correctly(self):
        make_v5(self.path)
        db = Db(self.path, clock=self.clock)
        self.addCleanup(db.close)
        st = db.project("sample", TZ, ("SMP",), precision="microsecond")
        # after migration a row ending at 10:30:00.000000 and a new one at 10:30:00.500000 must sort by moment
        st.db.execute("INSERT INTO intervals(work_id, start_utc, end_utc) VALUES(1,'2026-11-16T10:30:00.500000Z','2026-11-16T10:31:00.250000Z')")
        got = [r[0] for r in db.q("SELECT start_utc FROM intervals WHERE start_utc LIKE '2026-11-16T1%' ORDER BY start_utc")]
        self.assertEqual(got, ["2026-11-16T10:30:00.500000Z", "2026-11-16T12:00:00.000000Z"])
        ends = db.q("SELECT max(end_utc) FROM intervals WHERE end_utc IS NOT NULL")[0][0]
        self.assertEqual(ends, "2026-11-16T10:31:00.250000Z")

    def test_mixed_fraction_string_order_matches_time_order_only_in_uniform_format(self):
        # why the uniform format matters: with "Z" directly after seconds, ".5" sorts BEFORE ":00Z" ('.' < 'Z')
        self.assertLess("2026-01-01T10:00:00.5Z", "2026-01-01T10:00:00Z")           # wrong order in the old format
        self.assertLess("2026-01-01T10:00:00.000000Z", "2026-01-01T10:00:00.500000Z")  # right in the uniform one
        self.assertEqual(to_utc_us(datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)), "2026-01-01T10:00:00.000000Z")


# ------------------------------------------------------------------ time precision
class PrecisionTest(DayEnv):
    def test_from_utc_str_reads_both_formats(self):
        a, b = from_utc_str("2026-11-16T08:00:00Z"), from_utc_str("2026-11-16T08:00:00.000000Z")
        self.assertEqual(a, b)
        self.assertEqual(from_utc_str("2026-11-16T08:00:00.654321Z").microsecond, 654321)
        self.assertEqual(from_utc_str("2026-11-16T08:00:00Z").tzinfo, UTC)

    def test_microsecond_project_keeps_fraction_on_start_and_stop(self):
        self.clock.now = datetime(2026, 11, 30, 7, 0, 0, 654321, tzinfo=UTC)
        wid = self.st.work_start(["SMP-1"], "x")
        self.clock.now = datetime(2026, 11, 30, 7, 30, 0, 111111, tzinfo=UTC)
        self.st.work_stop(wid)
        iv = self.st.get_work(wid)["intervals"][0]
        self.assertEqual((iv["start_utc"], iv["end_utc"]), ("2026-11-30T07:00:00.654321Z", "2026-11-30T07:30:00.111111Z"))

    def test_second_project_zero_fraction_same_moment_as_before(self):
        self.clock.now = datetime(2026, 11, 30, 7, 0, 0, 654321, tzinfo=UTC)
        wid = self.demo.store.work_start(["DEMO-1"], "x")
        self.clock.now = datetime(2026, 11, 30, 7, 30, 59, 999999, tzinfo=UTC)
        self.demo.store.work_stop(wid)
        iv = self.demo.store.get_work(wid)["intervals"][0]
        self.assertEqual((iv["start_utc"], iv["end_utc"]), ("2026-11-30T07:00:00.000000Z", "2026-11-30T07:30:59.000000Z"))

    def test_work_add_fractions_kept_for_microsecond_dropped_for_second(self):
        w = self.st.work_add(["SMP-1"], [("2026-11-25T10:00:00.250000", "2026-11-25T10:00:01.000001")], "x")
        iv = self.st.get_work(w)["intervals"][0]
        self.assertEqual((iv["start_utc"], iv["end_utc"]), ("2026-11-25T09:00:00.250000Z", "2026-11-25T09:00:01.000001Z"))
        c = self.demo.store.work_add(["DEMO-1"], [("2026-11-25T10:00:00.250000", "2026-11-25T10:00:05.999999")], "x")
        iv = self.demo.store.get_work(c)["intervals"][0]
        self.assertEqual((iv["start_utc"], iv["end_utc"]), ("2026-11-25T09:00:00.000000Z", "2026-11-25T09:00:05.000000Z"))

    def test_update_work_split_of_open_interval_uses_project_precision(self):
        self.clock.now = datetime(2026, 11, 30, 7, 0, 0, 5, tzinfo=UTC)
        wid = self.st.work_start(["SMP-1"], "x")
        self.clock.now = datetime(2026, 11, 30, 7, 10, 0, 123456, tzinfo=UTC)
        self.st.update_work(wid, minutes=30)
        ivs = self.st.get_work(wid)["intervals"]
        self.assertEqual((ivs[0]["end_utc"], ivs[1]["start_utc"]), ("2026-11-30T07:10:00.123456Z",) * 2)
        self.assertIsNone(ivs[1]["end_utc"])

    def test_stopped_at_only_for_microsecond_projects(self):
        self.clock.now = datetime(2026, 11, 30, 7, 0, 0, 1, tzinfo=UTC)
        w = self.svc.work_start(["SMP-1"])["work_id"]
        self.clock.now = datetime(2026, 11, 30, 7, 5, 0, 654321, tzinfo=UTC)
        out = self.svc.work_stop(w, "Готово.")
        self.assertEqual(out["stopped_at"], "2026-11-30T08:05:00.654321+01:00")
        c = self.demo.work_start(["DEMO-1"])["work_id"]
        self.assertNotIn("stopped_at", self.demo.work_stop(c, "Done."))


class WorkStopEndTest(DayEnv):
    def start(self, at="2026-11-30T07:00:00"):
        self.clock.at(at)
        return self.svc.work_start(["SMP-1"])["work_id"]

    def test_end_closes_with_past_moment_and_counts_those_minutes(self):
        w = self.start("2026-11-29T21:00")
        self.clock.at("2026-11-30T09:00")
        out = self.svc.work_stop(w, "Готово.", end="2026-11-29T22:30:15.5")
        self.assertEqual(out["stopped_at"], "2026-11-29T22:30:15.500000+01:00")
        iv = self.st.get_work(w)["intervals"][0]
        self.assertEqual(iv["end_utc"], "2026-11-29T21:30:15.500000Z")
        self.assertEqual(out["hours"], round(90 / 60, 2))

    def test_end_equal_to_start_refused(self):
        w = self.start("2026-11-30T07:00")
        self.clock.at("2026-11-30T09:00")
        with self.assertRaises(ValueError):
            self.svc.work_stop(w, None, end="2026-11-30T07:00")
        self.assertIsNone(self.st.get_work(w)["intervals"][0]["end_utc"])

    def test_end_before_start_refused(self):
        w = self.start("2026-11-30T07:00")
        self.clock.at("2026-11-30T09:00")
        with self.assertRaises(ValueError):
            self.svc.work_stop(w, None, end="2026-11-30T06:59:59.999999")

    def test_end_in_the_future_refused_and_end_equal_now_accepted(self):
        w = self.start("2026-11-30T07:00")
        self.clock.at("2026-11-30T09:00")
        with self.assertRaises(ValueError):
            self.svc.work_stop(w, None, end="2026-11-30T09:00:00.000001")
        self.svc.work_stop(w, None, end="2026-11-30T09:00:00")
        self.assertEqual(self.st.get_work(w)["intervals"][0]["end_utc"], "2026-11-30T08:00:00.000000Z")

    def test_end_with_offset(self):
        w = self.start("2026-11-30T07:00")
        self.clock.at("2026-11-30T09:00")
        self.svc.work_stop(w, None, end="2026-11-30T07:30:00+00:00")   # 08:30 Warsaw
        self.assertEqual(self.st.get_work(w)["intervals"][0]["end_utc"], "2026-11-30T07:30:00.000000Z")

    def test_stop_without_open_interval_refused(self):
        w = self.add(["SMP-1"], "2026-11-25T10:00", "2026-11-25T11:00")
        with self.assertRaises(ValueError):
            self.svc.work_stop(w, None, end="2026-11-25T10:30")

    def test_stop_without_end_unchanged_behaviour(self):
        w = self.start("2026-11-30T07:00")
        self.clock.at("2026-11-30T07:20")
        self.svc.work_stop(w, "x")
        iv = self.st.get_work(w)["intervals"][0]
        self.assertEqual(iv["end_utc"], "2026-11-30T06:20:00.000000Z")


# ------------------------------------------------------------------ closing, idempotence, catch-up
class CloseTest(DayEnv):
    def test_close_writes_snapshot_standup_and_log(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00", "Зробив перше.")
        row = self.close("2026-11-28")
        self.assertEqual(row["state"], "closed")
        self.assertEqual(row["snapshot"]["calendar_sec"], 7200.0)
        self.assertEqual(len(row["input_hash"]), 64)
        s = self.st.standup_get(row["standup_id"])
        self.assertEqual((s["source"], s["logged_date"], s["standup_date"], s["title"]),
                         ("day", "2026-11-28", "2026-11-29", "підсумок дня"))
        self.assertIn("Підсумок дня: субота, 28.11.2026", s["text"])
        self.assertEqual([(r[3], r[6]) for r in self.rows("SELECT * FROM day_close_log")], [("close", "mcp")])

    def test_close_is_idempotent(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00")
        first = self.close("2026-11-28")
        self.clock.at("2026-12-02T10:00")
        again = self.close("2026-11-28")
        self.assertEqual(first, again)
        self.assertEqual(self.rows("SELECT count(*) FROM day_closes"), [(1,)])
        self.assertEqual(self.rows("SELECT count(*) FROM standups WHERE source='day'"), [(1,)])
        self.assertEqual(self.rows("SELECT count(*) FROM day_close_log"), [(1,)])

    def test_closed_snapshot_not_changed_by_later_live_edits(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00")
        before = self.close("2026-11-28")
        self.add(["SMP-1"], "2026-11-28T14:00", "2026-11-28T15:00", refuse_closed=False)   # a store-level late add
        self.assertEqual(self.close("2026-11-28")["snapshot"], before["snapshot"])

    def test_empty_day_closes_without_standup(self):
        row = self.close("2026-11-27")
        self.assertEqual((row["state"], row["standup_id"], row["snapshot"]["calendar_sec"]), ("closed", None, 0.0))
        self.assertEqual(self.rows("SELECT count(*) FROM standups"), [(0,)])

    def test_standup_disabled_by_config_writes_no_standup(self):
        env = dict(SAMPLE, day_close=dict(SAMPLE["day_close"], standup=False))
        type(self).SMP = env
        try:
            self.setUp()
        finally:
            type(self).SMP = SAMPLE
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00")
        self.assertIsNone(self.close("2026-11-28")["standup_id"])

    def test_close_does_not_touch_intervals_or_works(self):
        w = self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00")
        before = (self.rows("SELECT * FROM intervals"), self.rows("SELECT * FROM works"))
        self.close("2026-11-28")
        self.assertEqual((self.rows("SELECT * FROM intervals"), self.rows("SELECT * FROM works")), before)
        self.assertTrue(w)

    def test_manual_close_of_today_future_or_before_from_refused(self):
        for day in ("2026-11-30", "2026-12-01", "2026-11-19"):
            with self.assertRaises(ValueError, msg=day):
                self.svc.day_close(day)
        self.assertEqual(self.rows("SELECT count(*) FROM day_closes"), [(0,)])

    def test_catchup_closes_missed_in_ascending_order_and_not_today(self):
        for d in (25, 26, 27, 28, 29):
            self.add(["SMP-1"], f"2026-11-{d}T10:00", f"2026-11-{d}T11:00")
        out = self.svc.day_close()
        want = [f"2026-11-{d}" for d in range(20, 30)]
        self.assertEqual(out["closed"], want)
        self.assertEqual([r[0] for r in self.rows("SELECT day FROM day_close_log ORDER BY id")], want)
        self.assertEqual(self.rows("SELECT count(*) FROM day_closes WHERE day='2026-11-30'"), [(0,)])
        self.assertEqual(self.svc.day_close()["closed"], [])   # nothing left

    def test_catchup_after_downtime_only_closes_what_is_due(self):
        self.clock.at("2026-11-22T07:00")
        self.assertEqual(self.svc.day_close()["closed"], ["2026-11-20", "2026-11-21"])

    def test_not_before_close_at(self):
        self.clock.at("2026-11-21T05:59:59.999999")
        self.assertEqual([d.isoformat() for d in closer.due_days(self.st, self.project)], [])
        self.clock.at("2026-11-21T06:00:00")
        self.assertEqual([d.isoformat() for d in closer.due_days(self.st, self.project)], ["2026-11-20"])

    def test_never_before_from(self):
        self.clock.at("2026-11-20T23:00")
        self.assertEqual(closer.due_days(self.st, self.project), [])
        self.clock.at("2026-11-25T07:00")
        self.assertEqual(closer.due_days(self.st, self.project)[0], date(2026, 11, 20))

    def test_close_at_uses_project_timezone_across_dst(self):
        # 2026-10-26 06:00 Warsaw (after the autumn change) is 05:00Z; 05:00:00Z is due, 04:59:59Z is not
        self.clock.now = datetime(2026, 10, 26, 4, 59, 59, tzinfo=UTC)
        self.assertNotIn(date(2026, 10, 25), closer.due_days(self.st, self.project))

    def test_disabled_day_close_means_nothing_is_due(self):
        dc = dict(SAMPLE["day_close"], enabled=False)
        type(self).SMP = dict(SAMPLE, day_close=dc)
        try:
            self.setUp()
        finally:
            type(self).SMP = SAMPLE
        self.assertEqual(closer.due_days(self.st, self.project), [])
        self.assertEqual(self.svc.day_tick(), [])
        with self.assertRaises(appmod.DayCloseOff):
            self.svc.day_list()


class ReopenTest(DayEnv):
    def setUp(self):
        super().setUp()
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00", "Перше.")
        self.first = self.close("2026-11-28")

    def test_reopen_requires_reason(self):
        for reason in ("", "   ", None):
            with self.assertRaises(ValueError):
                self.svc.day_reopen("2026-11-28", reason)
        self.assertEqual(self.st.day_row("2026-11-28")["state"], "closed")

    def test_reopen_of_unclosed_day_refused(self):
        with self.assertRaises(ValueError):
            self.svc.day_reopen("2026-11-27", "x")

    def test_reopen_keeps_snapshot_as_previous_and_logs_reason(self):
        out = self.svc.day_reopen("2026-11-28", "  забув пару годин ")
        self.assertEqual(out["state"], "reopened")
        row = self.st.day_row("2026-11-28")
        self.assertEqual((row["state"], row["previous"], row["snapshot"]), ("reopened", self.first["snapshot"], self.first["snapshot"]))
        log = self.st.day_log("2026-11-28")
        self.assertEqual([(x["action"], x["reason"]) for x in log], [("close", None), ("reopen", "забув пару годин")])

    def test_reopen_twice_is_a_noop_without_new_log_entry(self):
        self.svc.day_reopen("2026-11-28", "a")
        self.svc.day_reopen("2026-11-28", "b")
        self.assertEqual(len(self.st.day_log("2026-11-28")), 2)

    def test_reopened_day_skipped_by_the_automatic_closer(self):
        self.svc.day_reopen("2026-11-28", "fix")
        self.assertNotIn(date(2026, 11, 28), closer.due_days(self.st, self.project))
        closed = self.svc.day_tick()
        self.assertNotIn("2026-11-28", closed)
        self.assertEqual(self.st.day_row("2026-11-28")["state"], "reopened")
        self.assertEqual(closer.close_day(self.st, self.project, date(2026, 11, 28), None, "auto")["state"], "reopened")

    def test_explicit_close_recloses_with_fresh_data_and_three_log_entries(self):
        self.svc.day_reopen("2026-11-28", "fix")
        self.svc.work_add(["SMP-2"], [{"start": "2026-11-28T14:00", "end": "2026-11-28T15:00"}], "Друге.")
        out = self.svc.day_close("2026-11-28")
        self.assertEqual(out["state"], "closed")
        row = self.st.day_row("2026-11-28")
        self.assertEqual(row["snapshot"]["calendar_sec"], 10800.0)
        self.assertEqual(row["previous"]["calendar_sec"], 7200.0)
        self.assertEqual([x["action"] for x in self.st.day_log("2026-11-28")], ["close", "reopen", "close"])
        self.assertIn("SMP-02", self.st.standup_get(row["standup_id"])["text"])
        self.assertEqual(self.rows("SELECT count(*) FROM standups WHERE source='day'"), [(1,)])

    def test_hand_edited_day_standup_survives_reclose_new_text_goes_to_generated(self):
        sid = self.first["standup_id"]
        self.st.standup_save(sid, "Моя правка.")
        self.svc.day_reopen("2026-11-28", "fix")
        self.svc.work_add(["SMP-2"], [{"start": "2026-11-28T14:00", "end": "2026-11-28T15:00"}], "Друге.")
        self.svc.day_close("2026-11-28")
        s = self.st.standup_get(sid)
        self.assertEqual((s["text"], s["edited"]), ("Моя правка.", True))
        self.assertTrue(s["has_generated"])
        gen = self.rows("SELECT generated_text FROM standups WHERE id=?", sid)[0][0]
        self.assertIn("SMP-02", gen)

    def test_regenerate_day_standup_without_jira(self):
        sid = self.first["standup_id"]
        self.st.standup_save(sid, "Моя правка.")
        with self.assertRaises(ValueError):     # needs confirm
            self.svc.standup_regenerate(sid, False)
        s = self.svc.standup_regenerate(sid, True)
        self.assertFalse(s["edited"])
        self.assertIn("Підсумок дня", s["text"])
        self.assertEqual(self.st.standup_get(sid)["text"], s["text"])

    def test_regenerate_refused_for_reopened_day(self):
        self.svc.day_reopen("2026-11-28", "fix")
        with self.assertRaises(ValueError):
            self.svc.standup_regenerate(self.first["standup_id"], True)


# ------------------------------------------------------------------ refusals in closed days
class ClosedDayRefusalTest(DayEnv):
    def setUp(self):
        super().setUp()
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00")
        self.close("2026-11-28")

    def ivs(self):
        return self.rows("SELECT count(*) FROM intervals")[0][0]

    def test_work_add_into_closed_day_refused_with_the_three_steps(self):
        n = self.ivs()
        with self.assertRaises(ValueError) as cm:
            self.svc.work_add(["SMP-1"], [{"start": "2026-11-28T15:00", "end": "2026-11-28T16:00"}], "x")
        self.assertIn("2026-11-28", str(cm.exception))
        for word in ("day_reopen", "day_close"):
            self.assertIn(word, str(cm.exception))
        self.assertEqual((self.ivs(), self.rows("SELECT count(*) FROM works")[0][0]), (n, 1))

    def test_work_add_crossing_midnight_into_closed_day_refused_either_side(self):
        for s, e in (("2026-11-27T23:00", "2026-11-28T00:30"), ("2026-11-28T23:00", "2026-11-29T00:30"),
                     ("2026-11-27T10:00", "2026-11-29T10:00")):
            with self.assertRaises(ValueError, msg=(s, e)):
                self.svc.work_add(["SMP-1"], [{"start": s, "end": e}], "x")

    def test_work_add_touching_the_boundary_is_not_inside_the_day(self):
        # [27 20:00, 28 00:00) ends exactly at the start of the closed day; [29 00:00, ...) begins at its end
        self.svc.work_add(["SMP-1"], [{"start": "2026-11-27T20:00", "end": "2026-11-28T00:00"}], "x")
        self.svc.work_add(["SMP-1"], [{"start": "2026-11-29T00:00", "end": "2026-11-29T01:00"}], "x")

    def test_one_closed_interval_among_several_refuses_the_whole_call(self):
        n = self.ivs()
        with self.assertRaises(ValueError):
            self.svc.work_add(["SMP-1"], [{"start": "2026-11-29T10:00", "end": "2026-11-29T11:00"},
                                          {"start": "2026-11-28T10:00", "end": "2026-11-28T11:00"}], "x")
        self.assertEqual(self.ivs(), n)

    def test_work_add_into_reopened_day_ok(self):
        self.svc.day_reopen("2026-11-28", "fix")
        self.svc.work_add(["SMP-1"], [{"start": "2026-11-28T15:00", "end": "2026-11-28T16:00"}], "x")

    def test_work_add_into_open_unclosed_days_ok(self):
        self.svc.work_add(["SMP-1"], [{"start": "2026-11-29T15:00", "end": "2026-11-29T16:00"}], "x")

    def test_demo_work_add_never_refused(self):
        self.db.db.execute("INSERT INTO day_closes(project, day, state, algo, input_hash, snapshot, closed_at)"
                           " VALUES('demo','2026-11-23','closed',1,'x','{}','2026-11-24T06:00:00Z')")
        self.demo.work_add(["DEMO-1"], [{"start": "2026-11-23T10:00", "end": "2026-11-23T11:00"}], "x")

    def test_closed_day_of_another_project_does_not_block(self):
        self.demo.work_add(["DEMO-1"], [{"start": "2026-11-28T10:00", "end": "2026-11-28T11:00"}], "x")

    def test_work_stop_end_inside_closed_day_refused(self):
        self.clock.at("2026-11-30T07:00")
        # an open record that started on the 28th AFTER the day was closed is impossible; build one on the 29th
        self.clock.at("2026-11-29T09:00")
        w = self.svc.work_start(["SMP-1"])["work_id"]
        self.clock.at("2026-11-30T07:00")
        self.close("2026-11-29")
        with self.assertRaises(ValueError) as cm:
            self.svc.work_stop(w, None, end="2026-11-29T12:00")
        self.assertIn("2026-11-29", str(cm.exception))
        self.assertIsNone(self.st.get_work(w)["intervals"][0]["end_utc"])

    def test_work_stop_end_in_open_day_after_closed_ones_ok(self):
        self.clock.at("2026-11-29T22:00")
        w = self.svc.work_start(["SMP-1"])["work_id"]
        self.close("2026-11-29")                       # snapshot: open until midnight
        self.clock.at("2026-11-30T09:00")
        self.svc.work_stop(w, "ok", end="2026-11-30T02:00")   # ends on the 30th, not closed
        self.assertEqual(self.st.get_work(w)["intervals"][0]["end_utc"], "2026-11-30T01:00:00.000000Z")

    def test_plain_work_stop_never_refused_even_when_record_spans_closed_days(self):
        self.clock.at("2026-11-28T21:30")
        w = self.svc.work_start(["SMP-1"])["work_id"]
        self.clock.at("2026-11-30T07:00")
        self.close("2026-11-28")
        self.close("2026-11-29")
        self.svc.work_stop(w, "done")
        self.assertIsNotNone(self.st.get_work(w)["intervals"][0]["end_utc"])

    def test_seed_loading_is_not_refused_by_closed_days(self):
        d = os.path.join(self.tmp.name, "seed")
        os.mkdir(d)
        with open(os.path.join(d, "buffer.tsv"), "w", encoding="utf-8") as f:
            f.write("SMP-1\t2026-11-28T09:00\t2026-11-28T09:30\t\tSeeded.\n")
        self.assertEqual(seed.load_if_empty(self.st, d), {"buffer": 1, "logged": 0})

    def test_open_record_listed_and_continues_next_day(self):
        self.clock.at("2026-11-29T21:30")
        w = self.svc.work_start(["SMP-2"], "Довга.")["work_id"]
        self.clock.at("2026-11-30T07:00")
        self.close("2026-11-29")
        s29 = self.snap("2026-11-29")
        self.assertEqual(s29["works"][0]["open_at_midnight"], True)
        self.assertEqual(s29["calendar_sec"], 2.5 * 3600)
        text = self.st.standup_get(self.st.day_row("2026-11-29")["standup_id"])["text"]
        self.assertIn("Робиться", text)
        self.assertIn(f"запис #{w}", text)
        self.clock.at("2026-12-01T07:00")
        self.close("2026-11-30")
        s30 = self.snap("2026-11-30")
        self.assertEqual((s30["works"][0]["open_at_midnight"], s30["calendar_sec"]), (True, 86400.0))

    def test_normal_stop_of_record_open_at_midnight_is_not_drift(self):
        """A plain work_stop with a final description after the day was closed does not flag the days the record
        straddled (the hash covers neither the open flag nor the description)."""
        self.clock.at("2026-11-29T21:30")
        w = self.svc.work_start(["SMP-2"], "Довга.")["work_id"]
        self.clock.at("2026-11-30T07:00")
        self.close("2026-11-29")
        self.clock.at("2026-11-30T10:00")
        self.svc.work_stop(w, "done")
        self.assertFalse(self.svc.day_get("2026-11-29")["drift"])


# ------------------------------------------------------------------ races
class RaceTest(DayEnv):
    def test_work_add_and_close_are_serialised_either_in_snapshot_or_refused(self):
        outcomes = {"added": 0, "refused": 0}
        for n in range(20, 30):
            day = f"2026-11-{n}"
            if n > 20:
                self.add(["SMP-1"], f"{day}T08:00", f"{day}T09:00")   # a baseline so the day is never empty
            gate = threading.Barrier(2)
            res = {}

            def adder():
                gate.wait()
                try:
                    self.st.work_add(["SMP-9"], [(f"{day}T20:00", f"{day}T21:00")], "late", refuse_closed=True)
                    res["add"] = "ok"
                except ValueError:
                    res["add"] = "refused"

            def closer_():
                gate.wait()
                closer.close_day(self.st, self.project, date.fromisoformat(day), None, "auto")

            ts = [threading.Thread(target=adder), threading.Thread(target=closer_)]
            [t.start() for t in ts]
            [t.join(10) for t in ts]
            self.assertFalse(any(t.is_alive() for t in ts))
            keys = [t["key"] for t in self.snap(day)["tickets"]]
            if res["add"] == "ok":
                outcomes["added"] += 1
                self.assertIn("SMP-09", keys, day)
            else:
                outcomes["refused"] += 1
                self.assertNotIn("SMP-09", keys, day)
        self.assertEqual(sum(outcomes.values()), 10)

    def test_deterministic_close_after_add_includes_it_and_add_after_close_is_refused(self):
        day = "2026-11-25"
        self.st.work_add(["SMP-9"], [(f"{day}T20:00", f"{day}T21:00")], "x", refuse_closed=True)
        self.close(day)
        self.assertIn("SMP-09", [t["key"] for t in self.snap(day)["tickets"]])
        with self.assertRaises(ValueError):
            self.st.work_add(["SMP-9"], [(f"{day}T22:00", f"{day}T23:00")], "y", refuse_closed=True)


# ------------------------------------------------------------------ closer thread and errors
class CloserTest(DayEnv):
    def test_tick_survives_error_records_it_and_next_tick_clears_it(self):
        with mock.patch.object(closer, "catchup", side_effect=RuntimeError("boom")):
            self.assertEqual(self.svc.day_tick(), [])
        self.assertEqual(self.st.meta_get("day_close_error"), "RuntimeError: boom")
        st = self.svc.state()
        self.assertEqual(st["day_close"]["error"], "RuntimeError: boom")
        self.assertEqual(len(self.svc.day_tick()), 10)       # 20..29 caught up
        self.assertIsNone(self.svc.state()["day_close"]["error"])

    def test_loop_keeps_running_after_a_failing_tick(self):
        calls = []

        class Stop:
            def __init__(self):
                self.n = 0

            def wait(self, timeout):
                calls.append(timeout)
                self.n += 1
                return self.n >= 3

        real = closer.catchup
        side = [RuntimeError("boom"), None, None]

        def flaky(*a, **kw):
            e = side.pop(0)
            if e:
                raise e
            return real(*a, **kw)
        with mock.patch.object(closer, "catchup", flaky):
            appmod._day_closer(self.hub, 5, Stop())
        self.assertEqual(calls, [300.0, 300.0, 300.0])       # 5 minutes, three ticks
        self.assertEqual(self.st.day_row("2026-11-29")["state"], "closed")

    def test_loop_ticks_every_project_with_day_close_only_via_day_tick(self):
        ticked = []
        for pid, svc in self.hub.services.items():
            svc.day_tick = (lambda pid=pid: ticked.append(pid) or [])

        class Once:
            def wait(self, t):
                return True
        appmod._day_closer(self.hub, 5, Once())
        self.assertEqual(sorted(ticked), ["demo", "other", "sample"])

    def test_one_failing_day_does_not_stop_the_others_error_raised_at_the_end(self):
        real = closer.close_day

        def picky(store, project, d, git, via):
            if d == date(2026, 11, 22):
                raise RuntimeError("bad day")
            return real(store, project, d, git, via)
        with mock.patch.object(closer, "close_day", picky):
            with self.assertRaises(RuntimeError):
                closer.catchup(self.st, self.project, None, "auto")
        days = [r[0] for r in self.rows("SELECT day FROM day_closes ORDER BY day")]
        self.assertNotIn("2026-11-22", days)
        self.assertEqual(len(days), 9)
        self.assertEqual(self.svc.day_tick()[0], "2026-11-22")   # the next tick retries it

    def test_failed_close_leaves_no_partial_rows(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00")
        with mock.patch.object(self.st, "day_put", side_effect=RuntimeError("disk")):
            with self.assertRaises(RuntimeError):
                self.close("2026-11-28")
        self.assertEqual(self.rows("SELECT count(*) FROM standups"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM day_closes"), [(0,)])

    def test_closer_is_silent_for_demo_only_hub(self):
        self.assertEqual(self.demo.day_tick(), [])
        self.assertIsNone(self.demo.store.meta_get("day_close_error"))


# ------------------------------------------------------------------ listing, drift
class ListAndDriftTest(DayEnv):
    NOW = "2026-11-30T03:00"

    def setUp(self):
        super().setUp()
        self.add(["SMP-1"], "2026-11-27T10:00", "2026-11-27T12:00")
        self.add(["SMP-2"], "2026-11-28T10:00", "2026-11-28T11:00")
        self.add(["SMP-1", "SMP-3"], "2026-11-28T10:30", "2026-11-28T12:00")

    def test_states_pending_due_closed_reopened(self):
        self.close("2026-11-27")
        self.close("2026-11-28")
        self.svc.day_reopen("2026-11-28", "fix")
        by = {d["day"]: d for d in self.svc.day_list()["days"]}
        self.assertEqual(by["2026-11-27"]["state"], "closed")
        self.assertEqual(by["2026-11-28"]["state"], "reopened")
        self.assertEqual(by["2026-11-26"]["state"], "due")
        self.assertEqual(by["2026-11-29"]["state"], "pending")   # 03:00 < close_at 06:00 of the 30th
        self.assertEqual(by["2026-11-30"]["state"], "pending")   # today

    def test_list_is_newest_first_clamped_to_from_and_today(self):
        days = [d["day"] for d in self.svc.day_list()["days"]]
        self.assertEqual(days[0], "2026-11-30")
        self.assertEqual(days[-1], "2026-11-20")
        self.assertEqual(len(days), 11)
        part = [d["day"] for d in self.svc.day_list("2026-11-01", "2026-12-31")["days"]]
        self.assertEqual(part, days)
        self.assertEqual([d["day"] for d in self.svc.day_list("2026-11-27", "2026-11-28")["days"]],
                         ["2026-11-28", "2026-11-27"])

    def test_list_numbers_in_minutes(self):
        self.close("2026-11-28")
        d = {x["day"]: x for x in self.svc.day_list()["days"]}["2026-11-28"]
        self.assertEqual((d["calendar_min"], d["tickets_sum_min"], d["parallel_min"]), (120.0, 60 + 90 + 90, 120.0))
        self.assertEqual((d["drift"], d["standup_id"] is not None, d["closed_at"] is not None), (False, True, True))

    def test_unclosed_day_is_flagged_live(self):
        d = {x["day"]: x for x in self.svc.day_list()["days"]}["2026-11-28"]
        self.assertTrue(d["live"])
        self.assertEqual(d["calendar_min"], 120.0)

    def test_drift_after_ticket_change_shows_difference_and_leaves_snapshot(self):
        w = self.add(["SMP-4"], "2026-11-28T14:00", "2026-11-28T15:00")
        self.close("2026-11-28")
        self.assertFalse(self.svc.day_get("2026-11-28")["drift"])
        self.st.update_work(w, tickets=["SMP-5"])
        got = self.svc.day_get("2026-11-28")
        self.assertTrue(got["drift"])
        self.assertEqual(got["diff"]["works_changed"], [w])
        keys = {t["key"]: (t["snapshot_sec"], t["live_sec"]) for t in got["diff"]["tickets"]}
        self.assertEqual(keys, {"SMP-04": (3600.0, 0), "SMP-05": (0, 3600.0)})
        self.assertEqual(got["snapshot"]["works"][-1]["tickets"], ["SMP-04"])
        self.assertEqual(got["live"]["works"][-1]["tickets"], ["SMP-05"])
        self.assertTrue({x["day"]: x for x in self.svc.day_list()["days"]}["2026-11-28"]["drift"])

    def test_description_only_change_is_not_drift(self):
        w = self.add(["SMP-4"], "2026-11-28T14:00", "2026-11-28T15:00", "Стара.")
        self.close("2026-11-28")
        self.st.update_work(w, description="Нова.")
        got = self.svc.day_get("2026-11-28")
        self.assertEqual((got["drift"], got["diff"]), (False, None))
        self.assertFalse({x["day"]: x for x in self.svc.day_list()["days"]}["2026-11-28"]["drift"])
        self.assertEqual(got["snapshot"]["works"][-1]["description"], "Стара.")   # the snapshot keeps the old text

    def test_description_change_together_with_a_ticket_change_is_drift(self):
        w = self.add(["SMP-4"], "2026-11-28T14:00", "2026-11-28T15:00", "Стара.")
        self.close("2026-11-28")
        self.st.update_work(w, description="Нова.", tickets=["SMP-5"])
        self.assertTrue(self.svc.day_get("2026-11-28")["drift"])

    def test_interval_end_change_is_drift(self):
        self.add(["SMP-4"], "2026-11-28T14:00", "2026-11-28T15:00", "x")
        self.close("2026-11-28")
        self.st.db.execute("UPDATE intervals SET end_utc='2026-11-28T14:30:00.000000Z' WHERE start_utc='2026-11-28T13:00:00.000000Z'")
        self.assertTrue(self.svc.day_get("2026-11-28")["drift"])

    def test_manual_hours_alone_is_not_drift(self):
        w = self.add(["SMP-4"], "2026-11-28T14:00", "2026-11-28T15:00", "x")
        self.close("2026-11-28")
        self.st.update_work(w, minutes=30)
        got = self.svc.day_get("2026-11-28")
        self.assertEqual((got["drift"], got["diff"]), (False, None))

    def test_estimate_flag_cleared_by_manual_hours_is_drift(self):
        w = self.add(["SMP-4"], "2026-11-28T14:00", "2026-11-28T15:00", "x", estimate=True)
        self.close("2026-11-28")
        self.assertFalse(self.svc.day_get("2026-11-28")["drift"])
        self.st.update_work(w, minutes=30)     # a manual hours edit clears the estimate flag
        self.assertTrue(self.svc.day_get("2026-11-28")["drift"])

    def test_drift_after_late_interval_and_cleared_by_reopen_fix_close(self):
        self.close("2026-11-28")
        self.add(["SMP-2"], "2026-11-28T16:00", "2026-11-28T17:00")
        self.assertEqual(self.svc.day_get("2026-11-28")["diff"]["calendar_sec"], [7200.0, 10800.0])
        self.svc.day_reopen("2026-11-28", "late")
        self.svc.day_close("2026-11-28")
        self.assertFalse(self.svc.day_get("2026-11-28")["drift"])

    def test_day_get_of_unclosed_day(self):
        got = self.svc.day_get("2026-11-28")
        self.assertEqual((got["state"], got["snapshot"], got["drift"], got["standup_id"]), ("due", None, False, None))
        self.assertEqual(got["live"]["calendar_sec"], 7200.0)

    def test_day_get_before_from_refused(self):
        with self.assertRaises(ValueError):
            self.svc.day_get("2026-11-19")

    def test_seed_days_marked_as_estimate(self):
        d = os.environ.get("WORKLOG_SEED_DIR_SAMPLE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdata",
                                                             "seed-sample"))   # neutral synthetic seed
        self.assertTrue(os.path.isdir(d), d)
        self.assertEqual(seed.load_if_empty(self.st, d)["buffer"] > 0, True)
        self.clock.at("2026-11-30T08:00")
        self.close("2026-11-20")
        self.close("2026-11-21")
        for day in ("2026-11-20", "2026-11-21"):
            s = self.snap(day)
            if s["calendar_sec"]:
                self.assertTrue(any(f["kind"] == "estimate" for f in s["flags"]), day)
        self.assertTrue({x["day"]: x for x in self.svc.day_list()["days"]}["2026-11-20"]["estimate"])
        self.assertIn("оцінка з дат комітів", self.st.standup_get(self.st.day_row("2026-11-20")["standup_id"])["text"])


# ------------------------------------------------------------------ Jira standups are not mixed with day ones
class JiraStandupsIgnoreDayTest(DayEnv):
    def setUp(self):
        super().setUp()
        self.add(["SMP-1"], "2026-11-27T10:00", "2026-11-27T12:00")
        self.sid = self.close("2026-11-27")["standup_id"]

    def test_standup_for_logged_ignores_day_source(self):
        self.assertIsNone(self.st.standup_for_logged("2026-11-27"))

    def test_standup_for_logged_still_finds_auto_import_manual_next_to_a_day_one(self):
        self.st.standup_put_auto("2026-11-27", "2026-11-30", "from jira")
        self.assertEqual(self.st.standup_for_logged("2026-11-27")["source"], "auto")

    def test_standup_on_ignores_day_source(self):
        self.assertEqual(self.st.standup_on("2026-11-28"), [])
        self.assertEqual(self.st.standup_get(self.sid)["standup_date"], "2026-11-28")

    def test_day_standup_listed_in_standup_list(self):
        self.assertEqual([s["source"] for s in self.st.standup_list()], ["day"])

    def test_due_days_does_not_treat_day_standup_as_a_jira_draft(self):
        # 8 h logged on the 27th and nothing but a day standup: the Jira draft is still due
        self.db.db.execute("INSERT INTO jira_worklogs(project, id, issue_key, started_utc, seconds, synced_at)"
                           " VALUES('sample','1','SMP-01','2026-11-27T09:00:00Z',28800,'2026-11-27T20:00:00Z')")
        self.assertIn(date(2026, 11, 27), standupmod.due_days(self.st, self.project, date(2026, 11, 30)))

    def test_one_day_standup_per_project_and_day_enforced_by_index(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.db.execute(
                "INSERT INTO standups(project, standup_date, logged_date, title, source, text, created_at, updated_at)"
                " VALUES('sample','2026-11-28','2026-11-27','t','day','x','2026-11-28T00:00:00Z','2026-11-28T00:00:00Z')")
        self.db.db.execute(   # another project may have its own
            "INSERT INTO standups(project, standup_date, logged_date, title, source, text, created_at, updated_at)"
            " VALUES('demo','2026-11-28','2026-11-27','t','day','x','2026-11-28T00:00:00Z','2026-11-28T00:00:00Z')")
        self.db.db.execute(   # and Jira drafts of the same date are not limited by it
            "INSERT INTO standups(project, standup_date, logged_date, title, source, text, created_at, updated_at)"
            " VALUES('sample','2026-11-28','2026-11-27','t','auto','x','2026-11-28T00:00:00Z','2026-11-28T00:00:00Z')")



# ------------------------------------------------------------------ real-data shapes (live volume, 30.11.2026)
class LiveShapeTest(DayEnv):
    def test_midnight_touching_pairs_are_split_without_gap_or_double_count(self):
        # Warsaw midnight is 23:00Z in winter: the end of one record equals the start of the next
        # (same work and different works)
        self.st.work_add(["SMP-1"], [("2026-11-27T22:00", "2026-11-28T00:00"), ("2026-11-28T00:00", "2026-11-28T01:30")], "a")
        self.add(["SMP-2"], "2026-11-28T01:30", "2026-11-28T03:00", "b")
        self.assertEqual(self.rows("SELECT end_utc FROM intervals WHERE id=1"), [("2026-11-27T23:00:00.000000Z",)])
        self.assertEqual(self.rows("SELECT start_utc FROM intervals WHERE id=2"), [("2026-11-27T23:00:00.000000Z",)])
        self.assertEqual(self.close("2026-11-27")["snapshot"]["calendar_sec"], 2 * 3600.0)
        s = self.close("2026-11-28")["snapshot"]
        self.assertEqual((s["calendar_sec"], s["raw_sec"]), (3 * 3600.0, 3 * 3600.0))
        self.assertEqual(s["segments"], [[0, 3 * 3600 * 10**6]])
        self.assertEqual((s["first"], s["last"]), ("00:00", "03:00"))
        self.assertFalse(self.svc.day_get("2026-11-28")["drift"])

    def test_open_record_starting_exactly_at_midnight_belongs_to_the_new_day_only(self):
        self.clock.at("2026-11-29T00:00")
        self.svc.work_start(["SMP-1"])
        self.clock.at("2026-11-30T07:00")
        self.assertEqual(self.close("2026-11-28")["snapshot"]["calendar_sec"], 0.0)
        self.assertEqual(self.close("2026-11-29")["snapshot"]["calendar_sec"], 86400.0)

    def test_extra_backup_tables_do_not_disturb_the_closer(self):
        # the owner's history fix left bak_<date>_intervals / bak_<date>_works next to the real tables
        self.st.db.execute("CREATE TABLE bak_20261129_intervals AS SELECT * FROM intervals")
        self.st.db.execute("CREATE TABLE bak_20261129_works AS SELECT * FROM works")
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00")
        self.st.db.execute("INSERT INTO bak_20261129_intervals SELECT * FROM intervals")
        self.assertEqual(self.svc.day_close()["closed"][-1], "2026-11-29")
        self.assertEqual(self.snap("2026-11-28")["calendar_sec"], 7200.0)
        self.assertEqual(self.rows("SELECT count(*) FROM bak_20261129_intervals"), [(1,)])

    def test_v5_database_with_bak_tables_migrates(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "w.db")
            make_v5(path)
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE bak_20261129_intervals AS SELECT * FROM intervals")
            conn.execute("CREATE TABLE bak_20261129_works AS SELECT * FROM works")
            conn.commit()
            conn.close()
            db = Db(path, clock=self.clock)
            names = {r[0] for r in db.q("SELECT name FROM sqlite_master")}
            self.assertTrue({"bak_20261129_intervals", "bak_20261129_works", "day_closes"} <= names)
            self.assertEqual(db.q("SELECT start_utc FROM bak_20261129_intervals")[0][0], "2026-11-16T08:00:00Z")   # untouched
            self.assertEqual(db.q("SELECT start_utc FROM intervals")[0][0], "2026-11-16T08:00:00.000000Z")
            db.close()


if __name__ == "__main__":
    unittest.main()
