"""Regression tests for the review fixes: closer race, override minutes, error-proof closer loop, canonical days,
list seconds vs standup hm."""
import json
import logging
import os
import sqlite3
import threading
import unittest
from datetime import date
from unittest import mock

import app as appmod
import closer
import standup
from daytest_env import DayEnv
from test_dayclose_http import HttpEnv

CASES = os.path.join(os.path.dirname(__file__), "testdata", "hm-cases.json")


class CloserRaceTest(DayEnv):
    def test_day_reopened_between_due_days_and_the_transaction_is_left_reopened_by_auto_close(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00", "Перше.")
        day = date(2026, 11, 28)
        self.assertIn(day, closer.due_days(self.st, self.project))      # the closer decided to close it
        real = closer._git_part

        fired = []

        def somebody_closes_and_reopens(store, project, git, d):
            if fired:
                return real(store, project, git, d)
            fired.append(1)
            # runs between the first check and the transaction (git is read outside it)
            closer.close_day(store, project, d, None, "mcp")
            store.day_reopen(d.isoformat(), "fixing", "mcp")
            return real(store, project, git, d)
        with mock.patch.object(closer, "_git_part", somebody_closes_and_reopens):
            row = closer.close_day(self.st, self.project, day, None, "auto")
        self.assertEqual(row["state"], "reopened")
        self.assertEqual(self.st.day_row("2026-11-28")["state"], "reopened")
        self.assertEqual([(x["action"], x["via"]) for x in self.st.day_log("2026-11-28")],
                         [("close", "mcp"), ("reopen", "mcp")])      # no automatic close in the log
        self.assertEqual(self.rows("SELECT count(*) FROM standups WHERE source='day'"), [(1,)])

    def test_the_same_race_with_an_explicit_close_does_close_it(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00")
        day = date(2026, 11, 28)
        real = closer._git_part

        fired = []

        def hook(store, project, git, d):
            if fired:
                return real(store, project, git, d)
            fired.append(1)
            closer.close_day(store, project, d, None, "mcp")
            store.day_reopen(d.isoformat(), "fixing", "mcp")
            return real(store, project, git, d)
        with mock.patch.object(closer, "_git_part", hook):
            row = closer.close_day(self.st, self.project, day, None, "http")
        self.assertEqual(row["state"], "closed")
        self.assertEqual([x["action"] for x in self.st.day_log("2026-11-28")], ["close", "reopen", "close"])

    def test_day_closed_by_somebody_else_in_the_window_is_not_closed_twice(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00")
        real = closer._git_part

        fired = []

        def hook(store, project, git, d):
            if fired:
                return real(store, project, git, d)
            fired.append(1)
            closer.close_day(store, project, d, None, "mcp")
            return real(store, project, git, d)
        with mock.patch.object(closer, "_git_part", hook):
            closer.close_day(self.st, self.project, date(2026, 11, 28), None, "auto")
        self.assertEqual([x["via"] for x in self.st.day_log("2026-11-28")], ["mcp"])

    def test_catchup_over_a_raced_day_neither_reports_nor_closes_it(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00")
        real = closer._git_part
        fired = []

        def hook(store, project, git, d):
            if d == date(2026, 11, 28) and not fired:
                fired.append(1)
                closer.close_day(store, project, d, None, "mcp")
                store.day_reopen(d.isoformat(), "fixing", "mcp")
            return real(store, project, git, d)
        with mock.patch.object(closer, "_git_part", hook):
            self.svc.day_tick()
        self.assertEqual(self.st.day_row("2026-11-28")["state"], "reopened")
        self.assertEqual(self.st.day_row("2026-11-29")["state"], "closed")


class OverrideDriftTest(DayEnv):
    def test_later_work_stop_of_a_work_with_override_on_another_day_is_no_drift_on_the_closed_day(self):
        w = self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "x", minutes=180)
        self.close("2026-11-28")
        self.clock.at("2026-11-30T07:00")
        self.st.work_start([], None, work_id=w)
        self.clock.at("2026-11-30T07:40")
        self.svc.work_stop(w, "done")              # adds 40 minutes to minutes_override on a different day
        self.assertEqual(self.rows("SELECT minutes_override FROM works WHERE id=?", w), [(220,)])
        got = self.svc.day_get("2026-11-28")
        self.assertEqual((got["drift"], got["diff"]), (False, None))
        self.assertFalse({x["day"]: x for x in self.svc.day_list()["days"]}["2026-11-28"]["drift"])

    def test_a_stop_that_moves_an_interval_inside_the_closed_day_is_still_drift(self):
        self.clock.at("2026-11-28T10:00")
        w = self.svc.work_start(["SMP-1"], "x")["work_id"]
        self.clock.at("2026-11-28T11:00")
        self.svc.work_stop(w, None)
        self.close("2026-11-28")
        self.st.db.execute("UPDATE intervals SET end_utc='2026-11-28T10:30:00.000000Z' WHERE work_id=?", (w,))
        self.assertTrue(self.svc.day_get("2026-11-28")["drift"])


class CloserLoopTest(DayEnv):
    def test_loop_survives_meta_set_failing_inside_a_failing_tick_and_logs_it(self):
        waits = []

        class Stop:
            def wait(self, timeout):
                waits.append(timeout)
                return len(waits) >= 3

        crashes = []
        old_hook = threading.excepthook
        threading.excepthook = lambda args: crashes.append(args)
        self.addCleanup(setattr, threading, "excepthook", old_hook)
        boom = sqlite3.OperationalError("database is locked")
        with mock.patch.object(closer, "catchup", side_effect=RuntimeError("catchup failed")), \
                mock.patch.object(self.st, "meta_set", side_effect=boom), \
                mock.patch.object(self.demo.store, "meta_set", side_effect=boom):
            t = threading.Thread(target=appmod._day_closer, args=(self.hub, 5, Stop()))
            with self.assertLogs(level=logging.ERROR) as logs:
                t.start()
                t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(crashes, [])                      # the thread ended normally, not by an exception
        self.assertEqual(waits, [300.0, 300.0, 300.0])     # three full rounds despite the failures
        text = "\n".join(logs.output)
        self.assertIn("day closer tick failed for sample", text)
        self.assertIn("database is locked", text)

    def test_other_projects_are_still_ticked_after_one_fails(self):
        ticked = []
        self.svc.day_tick = mock.Mock(side_effect=sqlite3.OperationalError("database is locked"))
        for pid in ("demo", "other"):
            self.hub.services[pid].day_tick = (lambda pid=pid: ticked.append(pid) or [])

        class Once:
            def wait(self, t):
                return True
        with self.assertLogs(level=logging.ERROR):
            appmod._day_closer(self.hub, 5, Once())
        self.assertEqual(sorted(ticked), ["demo", "other"])


class ListSecondsTest(HttpEnv):
    def setUp(self):
        super().setUp()
        with open(CASES, encoding="utf-8") as f:
            self.cases = json.load(f)

    def test_server_hm_matches_the_shared_vectors(self):
        for sec, want in self.cases:
            with self.subTest(sec=sec):
                self.assertEqual(standup.hm(sec), want)

    def test_list_rows_carry_seconds_equal_to_the_snapshot_to_the_millisecond(self):
        self.st.work_add(["SMP-9"], [("2026-11-27T10:00:00", "2026-11-27T10:01:29.999")], "boundary")
        self.post("/api/days/2026-11-27/close")
        row = {d["day"]: d for d in self.get("/api/days").json()["days"]}["2026-11-27"]
        snap = self.st.day_row("2026-11-27")["snapshot"]
        self.assertEqual((row["calendar_sec"], row["tickets_sum_sec"], row["parallel_sec"]),
                         (snap["calendar_sec"], snap["tickets_sum_sec"], snap["parallel_sec"]))
        self.assertEqual(row["calendar_sec"], 89.999)

    def test_list_row_minutes_equal_the_standup_text_at_the_boundary(self):
        self.st.work_add(["SMP-9"], [("2026-11-27T10:00:00", "2026-11-27T10:01:29.999")], "boundary")
        self.st.work_add(["SMP-8"], [("2026-11-26T10:00:00", "2026-11-26T10:01:30")], "boundary")
        for day, minutes in (("2026-11-27", "1 хв"), ("2026-11-26", "2 хв")):
            sid = self.post(f"/api/days/{day}/close").json()["standup_id"]
            row = {d["day"]: d for d in self.get("/api/days").json()["days"]}[day]
            self.assertEqual(standup.hm(row["calendar_sec"]), minutes)
            self.assertIn(f"Фактичний час дня: {minutes} (", self.st.standup_get(sid)["text"])

    def test_live_unclosed_day_rows_also_carry_seconds(self):
        row = {d["day"]: d for d in self.get("/api/days").json()["days"]}["2026-11-28"]
        self.assertEqual(row["calendar_sec"], 7200.0)
        self.assertEqual((row["tickets_sum_sec"], row["parallel_sec"]), (7200.0, 0.0))


class CanonicalDayTest(HttpEnv):
    def test_compact_date_over_mcp_acts_on_the_canonical_day(self):
        out = self.mcp("day_close", {"project": "sample", "day": "20261128"})
        self.assertEqual(out["closed"], ["2026-11-28"])
        self.assertEqual([r[0] for r in self.rows("SELECT day FROM day_closes")], ["2026-11-28"])
        got = self.mcp("day_get", {"project": "sample", "day": "20261128"})
        self.assertEqual((got["day"], got["state"]), ("2026-11-28", "closed"))
        rep = self.mcp("day_reopen", {"project": "sample", "day": "20261128", "reason": "fix"})
        self.assertEqual((rep["day"], rep["state"]), ("2026-11-28", "reopened"))
        self.assertEqual([r[0] for r in self.rows("SELECT day FROM day_closes")], ["2026-11-28"])
        self.assertEqual({x["day"] for x in self.st.day_log()}, {"2026-11-28"})
        again = self.mcp("day_close", {"project": "sample", "day": "20261128"})
        self.assertEqual((again["closed"], again["state"]), (["2026-11-28"], "closed"))

    def test_compact_date_over_http_acts_on_the_canonical_day(self):
        r = self.post("/api/days/20261128/close")
        self.assertEqual((r.status_code, r.json()["closed"]), (200, ["2026-11-28"]))
        r = self.post("/api/days/20261128/reopen", {"reason": "fix", "confirm": True})
        self.assertEqual((r.status_code, r.json()["day"], r.json()["state"]), (200, "2026-11-28", "reopened"))
        self.assertEqual(self.get("/api/days/20261128").json()["day"], "2026-11-28")
        self.assertEqual([r[0] for r in self.rows("SELECT day FROM day_closes")], ["2026-11-28"])
        self.assertEqual(self.st.day_row("2026-11-28")["state"], "reopened")

    def test_reopen_of_a_compact_date_is_found_by_the_reopened_banner_state(self):
        self.post("/api/days/20261128/close")
        self.post("/api/days/20261128/reopen", {"reason": "fix", "confirm": True})
        self.assertEqual(self.get("/api/state").json()["day_close"]["reopened"], ["2026-11-28"])

    def test_non_canonical_garbage_is_still_refused_and_writes_nothing(self):
        for bad in ("2026-11-5", "2026/11/28", "28.11.2026", "x"):
            with self.subTest(day=bad):
                self.assertIn(self.post(f"/api/days/{bad}/close").status_code, (400, 404))
                self.assertTrue(self.mcp("day_close", {"project": "sample", "day": bad}, error=True))
        self.assertEqual(self.rows("SELECT count(*) FROM day_closes"), [(0,)])


if __name__ == "__main__":
    unittest.main()
