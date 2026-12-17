import os
import tempfile
import unittest
from datetime import date, datetime, timezone

import ledger
from store import open_store as Store


def wl(i, key, started_utc, seconds, prop=None, comment="manual"):
    return {"id": str(i), "issue_key": key, "started_utc": started_utc, "seconds": seconds,
            "comment": comment, "prop": prop}


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = Store(os.path.join(self.tmp.name, "w.db"),
                       clock=lambda: datetime(2026, 11, 17, 12, tzinfo=timezone.utc))

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def sync(self, rows):
        self.s.replace_jira_worklogs(rows, "2026-11-12T23:00:00Z")
        ledger.adopt_orphans(self.s)

    def rows(self):
        return {r["id"]: r for r in ledger.build_state(self.s)["rows"]}

    def commit(self, sid, entries, covers, status="done"):
        self.s.save_schedule(sid, {"entries": [], "covers": {}, "errors": []})
        self.s.add_expected(sid, [dict(e, covers_min=covers[e["row_id"]]) for e in entries])
        self.s.set_schedule_status(sid, status)

    def test_buffer_partial_logged(self):
        day = [("2026-11-18T07:00", "2026-11-18T08:00")]
        a = self.s.work_add(["DEMO-82"], day, "Docs.", minutes=75)
        b = self.s.work_add(["DEMO-423"], day, "Banner.", minutes=45)
        c = self.s.work_add(["DEMO-411"], day, "Invites.", minutes=60)
        self.sync([wl(1, "DEMO-82", "2026-11-18T08:00:00Z", 3600),
                   wl(2, "DEMO-411", "2026-11-18T09:00:00Z", 3600)])
        r = self.rows()
        self.assertEqual((r[a]["status"], r[a]["logged_min"], r[a]["covered_min"]), ("частково", 60, 60))
        self.assertEqual(r[b]["status"], "буфер")
        self.assertEqual(r[c]["status"], "залоговано")
        self.assertEqual(r[c]["logged"], [{"date": "2026-11-18", "minutes": 60}])
        st = ledger.build_state(self.s)["summary"]
        self.assertEqual(st, {"done_min": 180, "logged_min": 120, "buffer_min": 60})

    def test_fit_compressed_counts_as_logged(self):
        a = self.s.create_work(["DEMO-1"], "A.", "seed", minutes=600)
        b = self.s.create_work(["DEMO-2"], "B.", "seed", minutes=300)
        exp = [{"seq": 0, "row_id": a, "issue_key": "DEMO-1", "started_utc": "2026-11-18T08:00:00Z", "seconds": 4 * 3600},
               {"seq": 1, "row_id": a, "issue_key": "DEMO-1", "started_utc": "2026-11-18T13:00:00Z", "seconds": 3600},
               {"seq": 2, "row_id": b, "issue_key": "DEMO-2", "started_utc": "2026-11-18T14:00:00Z", "seconds": 3 * 3600}]
        self.commit("s1", exp, {a: 600, b: 300})
        self.sync([wl(10 + e["seq"], e["issue_key"], e["started_utc"], e["seconds"],
                      {"row_id": e["row_id"], "schedule_id": "s1", "seq": e["seq"]}) for e in exp])
        r = self.rows()
        self.assertEqual((r[a]["status"], r[a]["covered_min"], r[a]["logged_min"]), ("залоговано", 600, 300))
        self.assertEqual(r[b]["status"], "залоговано")
        self.assertEqual(ledger.build_state(self.s)["summary"]["buffer_min"], 0)

    def _one_service(self):
        a = self.s.create_work(["DEMO-1"], "A.", "seed", minutes=60)
        e = {"seq": 0, "row_id": a, "issue_key": "DEMO-1", "started_utc": "2026-11-18T08:00:00Z", "seconds": 3600}
        self.commit("s1", [e], {a: 60})
        return a

    def test_edited_in_jira_is_discrepancy(self):
        a = self._one_service()
        self.sync([wl(10, "DEMO-1", "2026-11-18T08:00:00Z", 1800, {"row_id": a, "schedule_id": "s1", "seq": 0})])
        self.assertEqual(self.rows()[a]["status"], "розбіжність")

    def test_deleted_in_jira_is_discrepancy(self):
        a = self._one_service()
        self.sync([])
        self.assertEqual(self.rows()[a]["status"], "розбіжність")

    def test_failed_commit_nothing_written_stays_buffer(self):
        a = self.s.create_work(["DEMO-1"], "A.", "seed", minutes=60)
        e = {"seq": 0, "row_id": a, "issue_key": "DEMO-1", "started_utc": "2026-11-18T08:00:00Z", "seconds": 3600}
        self.commit("s1", [e], {a: 60}, status="failed")
        self.sync([])
        self.assertEqual(self.rows()[a]["status"], "буфер")

    def test_partially_written_stays_partial_and_pending(self):
        a = self.s.create_work(["DEMO-1"], "A.", "seed", minutes=60)
        exp = [{"seq": 0, "row_id": a, "issue_key": "DEMO-1", "started_utc": "2026-11-18T08:00:00Z", "seconds": 1800},
               {"seq": 1, "row_id": a, "issue_key": "DEMO-1", "started_utc": "2026-11-18T08:30:00Z", "seconds": 1800}]
        self.commit("s1", exp, {a: 60}, status="failed")
        self.sync([wl(10, "DEMO-1", "2026-11-18T08:00:00Z", 1800, {"row_id": a, "schedule_id": "s1", "seq": 0})])
        r = self.rows()[a]
        self.assertEqual((r["status"], r["covered_min"], r["pending_schedules"]), ("частково", 30, ["s1"]))
        st = ledger.build_state(self.s)
        self.assertEqual(st["summary"]["buffer_min"], 30)
        self.assertEqual([p["id"] for p in st["pending"]], ["s1"])
        self.s.set_schedule_status("s1", "abandoned")
        r = self.rows()[a]
        self.assertEqual((r["status"], r["covered_min"], r["pending_schedules"]), ("частково", 30, []))

    def test_seed_hint_match(self):
        a = self.s.create_work(["DEMO-399"], "DB.", "seed", minutes=60, hint_key="DEMO-399",
                               hint_started="2026-11-17T09:00")
        b = self.s.create_work(["DEMO-399"], "Other.", "seed", minutes=30)
        self.sync([wl(1, "DEMO-399", "2026-11-17T08:00:00Z", 3600)])
        r = self.rows()
        self.assertEqual(r[a]["status"], "залоговано")
        self.assertEqual(r[b]["status"], "буфер")
        self.assertEqual(ledger.build_state(self.s)["unmatched"], [])

    def test_ambiguous_goes_unmatched(self):
        a = self.s.create_work(["DEMO-5"], "A.", "seed", minutes=60)
        b = self.s.create_work(["DEMO-5"], "B.", "seed", minutes=60)
        self.sync([wl(1, "DEMO-5", "2026-11-18T08:00:00Z", 900)])
        st = ledger.build_state(self.s)
        self.assertEqual(len(st["unmatched"]), 1)
        self.assertEqual(sorted(st["unmatched"][0]["candidates"]), [a, b])
        self.assertEqual(st["unmatched"][0]["started"], "2026-11-18 09:00")
        self.s.set_match("1", b)
        r = self.rows()
        self.assertEqual((r[a]["status"], r[b]["status"]), ("буфер", "частково"))

    def test_orphan_creates_jira_row(self):
        self.sync([wl(1, "DEMO-406", "2026-11-16T08:00:00Z", 5 * 3600, comment="Repeats by sender.")])
        rows = list(self.rows().values())
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["tickets"], rows[0]["minutes"], rows[0]["status"], rows[0]["source"],
                          rows[0]["description"]),
                         (["DEMO-406"], 300, "залоговано", "jira", "Repeats by sender."))
        ledger.adopt_orphans(self.s)
        self.assertEqual(len(self.rows()), 1)

    def test_batch_row_not_matched_by_single_ticket(self):
        rel = self.s.create_work(["DEMO-401", "DEMO-404", "DEMO-406"], "Release.", "seed", minutes=60)
        self.sync([wl(1, "DEMO-401", "2026-11-16T08:00:00Z", 7200)])
        r = self.rows()
        self.assertEqual(r[rel]["status"], "буфер")
        self.assertEqual(len(r), 2)

    def test_second_manual_on_covered_single_row_becomes_orphan(self):
        a = self.s.work_add(["DEMO-9"], [("2026-11-17T07:00", "2026-11-17T07:30"), ("2026-11-18T07:00", "2026-11-18T07:05")], "A.", minutes=30)
        self.sync([wl(1, "DEMO-9", "2026-11-17T08:00:00Z", 1800), wl(2, "DEMO-9", "2026-11-18T08:00:00Z", 900)])
        r = self.rows()
        self.assertEqual(r[a]["logged_min"], 30)
        self.assertEqual(len(r), 2)

    def test_busy_by_date_in_warsaw(self):
        self.sync([wl(1, "DEMO-1", "2026-11-17T23:30:00Z", 1800), wl(2, "DEMO-2", "2026-11-18T08:00:00Z", 3600)])
        busy = ledger.busy(self.s)
        self.assertEqual(sorted(busy), [date(2026, 11, 18)])
        self.assertEqual(ledger.busy_minutes(self.s), {date(2026, 11, 18): 90})

    def test_own_work(self):
        self.s.create_work(["DEMO-1"], "A.", "seed", minutes=60)
        self.s.create_work(["DEMO-1"], "B.", "seed", minutes=30)
        self.s.create_work(["DEMO-1", "DEMO-2"], "Batch.", "seed", minutes=600)
        self.assertEqual(ledger.own_work(self.s), {"DEMO-1": 90})

    def test_done_range_from_intervals(self):
        a = self.s.work_add(["DEMO-1"], [("2026-11-15T23:10", "2026-11-16T00:40"),
                                         ("2026-11-16T01:00", "2026-11-16T02:40")], "x")
        r = self.rows()[a]
        self.assertEqual((r["done_from"], r["done_to"]), ("2026-11-15 23:10", "2026-11-16 02:40"))


    def test_manual_worklog_before_work_started_not_matched(self):
        a = self.s.work_add(["DEMO-7"], [("2026-11-18T09:00", "2026-11-18T10:00")], "Later work.")
        self.sync([wl(1, "DEMO-7", "2026-11-17T08:00:00Z", 1800)])
        r = self.rows()
        self.assertEqual(r[a]["status"], "буфер")
        self.assertEqual(len(r), 2)

    def test_exclude_schedule(self):
        a = self._one_service()
        self.sync([wl(10, "DEMO-1", "2026-11-18T08:00:00Z", 3600, {"row_id": a, "schedule_id": "s1", "seq": 0})])
        self.assertEqual(self.rows()[a]["status"], "залоговано")
        st = {r["id"]: r for r in ledger.build_state(self.s, exclude_schedule="s1")["rows"]}
        self.assertEqual((st[a]["status"], st[a]["covered_min"]), ("буфер", 0))
        self.assertEqual(ledger.busy_minutes(self.s, exclude_schedule="s1"), {})


    def test_manual_other_date_goes_to_manual_matching(self):
        a = self.s.work_add(["DEMO-7"], [("2026-11-13T09:00", "2026-11-13T12:00")], "Old work.")
        self.sync([wl(1, "DEMO-7", "2026-11-17T08:00:00Z", 3600)])
        st = ledger.build_state(self.s)
        self.assertEqual(st["unmatched"][0]["candidates"], [a])
        self.assertEqual(st["summary"]["logged_min"], 60)
        self.assertEqual({r["id"]: r["status"] for r in st["rows"]}, {a: "буфер"})

    def test_rebind_jira_row_removes_it(self):
        a = self.s.work_add(["DEMO-8"], [("2026-11-18T09:00", "2026-11-18T10:00")], "Work.")
        self.sync([wl(1, "DEMO-8", "2026-11-17T08:00:00Z", 1800)])  # раніше за роботу → сирота
        jr = [r for r in self.rows().values() if r["source"] == "jira"][0]
        self.s.set_match("1", a)
        ledger.adopt_orphans(self.s)
        r = self.rows()
        self.assertNotIn(jr["id"], r)
        self.assertEqual((r[a]["status"], r[a]["logged_min"]), ("частково", 30))

    def test_deleted_jira_row_disappears(self):
        self.sync([wl(1, "DEMO-406", "2026-11-16T08:00:00Z", 3600)])
        self.assertEqual(len(self.rows()), 1)
        self.sync([])
        self.assertEqual(self.rows(), {})

    def test_overcover_is_discrepancy(self):
        a = self.s.work_add(["DEMO-1"], [("2026-11-18T09:00", "2026-11-18T10:00")], "A.")
        self.sync([wl(1, "DEMO-1", "2026-11-18T08:00:00Z", 3600)])
        self.s.set_match("1", a)
        self.s.set_match("2", a)
        self.s.replace_jira_worklogs([{"id": "1", "issue_key": "DEMO-1", "started_utc": "2026-11-18T08:00:00Z", "seconds": 3600},
                                      {"id": "2", "issue_key": "DEMO-1", "started_utc": "2026-11-18T10:00:00Z", "seconds": 3600}], None)
        self.assertEqual(self.rows()[a]["status"], "розбіжність")

    def test_accepted_discrepancy_back_to_buffer(self):
        a = self._one_service()
        self.sync([])
        self.assertEqual(self.rows()[a]["discrepant_schedules"], ["s1"])
        self.s.set_schedule_status("s1", "abandoned")
        r = self.rows()[a]
        self.assertEqual((r["status"], r["covered_min"]), ("буфер", 0))


if __name__ == "__main__":
    unittest.main()
