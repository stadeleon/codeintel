import os
import tempfile
import unittest
from datetime import date, datetime, timezone

from fakejira import EMAIL, TOKEN, FakeJira

import commit
from jira import JiraClient, JiraError, load_env_file
from store import open_store as Store


def payload(entries, covers):
    return {"entries": entries, "covers": {str(k): v for k, v in covers.items()}, "errors": []}


def entry(seq, row, ticket, start, minutes, text="Did work."):
    return {"seq": seq, "row_id": row, "ticket": ticket, "start": start, "minutes": minutes, "comment": text}


class JiraTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeJira()
        self.client = JiraClient(self.fake.url, EMAIL, TOKEN, allow_write=True)
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "w.db"),
                           clock=lambda: datetime(2026, 11, 17, 12, tzinfo=timezone.utc))

    def tearDown(self):
        self.client.close()
        self.fake.close()
        self.store.close()
        self.tmp.cleanup()

    def test_load_env_file(self):
        p = os.path.join(self.tmp.name, ".env.jira")
        with open(p, "w") as f:
            f.write('# c\nJIRA_BASE_URL="https://x.example"\nJIRA_EMAIL=a@b\n\nJIRA_API_TOKEN=\'t=1\'\n')
        self.assertEqual(load_env_file(p), {"JIRA_BASE_URL": "https://x.example", "JIRA_EMAIL": "a@b",
                                            "JIRA_API_TOKEN": "t=1"})

    def test_only_clic_and_own_worklogs(self):
        f = self.fake
        f.add("DEMO-1", "acc-me", "2026-11-16T09:00:00.000+0100", 3600)
        f.add("DEMO-1", "acc-other", "2026-11-16T10:00:00.000+0100", 3600)
        f.add("OPS-1", "acc-me", "2026-11-16T09:00:00.000+0100", 3600)
        f.add("DEMO-2", "acc-other", "2026-11-16T09:00:00.000+0100", 3600)
        rows = self.client.my_worklogs(date(2026, 11, 13))
        self.assertEqual([(r["issue_key"], r["started_utc"], r["seconds"]) for r in rows],
                         [("DEMO-1", "2026-11-16T08:00:00Z", 3600)])
        self.assertFalse(any("OPS-1" in p for _, p in f.requests))

    def test_pagination_both_levels(self):
        for i in range(1, 6):
            for h in range(9, 14):
                self.fake.add(f"DEMO-{i}", "acc-me", f"2026-11-16T{h:02d}:00:00.000+0100", 900)
        rows = self.client.my_worklogs(date(2026, 11, 13))
        self.assertEqual(len(rows), 25)
        self.assertEqual(len({r["id"] for r in rows}), 25)

    def test_started_after_filters_old(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-12T23:30:00.000+0100", 900)
        self.fake.add("DEMO-1", "acc-me", "2026-11-13T00:00:00.000+0100", 900)
        rows = self.client.my_worklogs(date(2026, 11, 13))
        self.assertEqual([r["started_utc"] for r in rows], ["2026-11-12T23:00:00Z"])

    def test_started_other_offset(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T08:00:00.000+0000", 900)
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T03:00:00.000-0500", 900)
        rows = self.client.my_worklogs(date(2026, 11, 13))
        self.assertEqual([r["started_utc"] for r in rows], ["2026-11-16T08:00:00Z"] * 2)

    def test_comment_text_and_property(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T09:00:00.000+0100", 900,
                      properties=[{"key": "codeintel-worklog", "value": {"row_id": 4, "schedule_id": "s1", "seq": 2}}])
        r = self.client.my_worklogs(date(2026, 11, 13))[0]
        self.assertEqual(r["comment"], "manual")
        self.assertEqual(r["prop"], {"row_id": 4, "schedule_id": "s1", "seq": 2})

    def test_write_refused_when_disabled(self):
        c = JiraClient(self.fake.url, EMAIL, TOKEN, allow_write=False)
        try:
            with self.assertRaises(PermissionError):
                c.add_worklog("DEMO-1", datetime(2026, 11, 18, 9, tzinfo=timezone.utc), 900, "x", {})
        finally:
            c.close()
        self.assertEqual(self.fake.posts, [])

    def test_non_clic_key_refused(self):
        for key in ("OPS-1", "DEMO-1/../../x", "demo-1x"):
            with self.assertRaises(ValueError):
                self.client.add_worklog(key, datetime(2026, 11, 18, 9, tzinfo=timezone.utc), 900, "x", {})
        self.assertEqual(self.fake.posts, [])

    def test_started_written_in_profile_tz(self):
        self.fake.tz = "America/New_York"
        c = JiraClient(self.fake.url, EMAIL, TOKEN, allow_write=True)
        try:
            c.add_worklog("DEMO-1", datetime(2026, 11, 18, 8, tzinfo=timezone.utc), 900, "Text.", {"a": 1})
        finally:
            c.close()
        body = self.fake.posts[0]["body"]
        self.assertEqual(body["started"], "2026-11-18T03:00:00.000-0500")
        self.assertEqual(body["timeSpentSeconds"], 900)
        self.assertEqual(body["properties"], [{"key": "codeintel-worklog", "value": {"a": 1}}])
        self.assertEqual(body["comment"]["content"][0]["content"][0]["text"], "Text.")
        self.assertIn("adjustEstimate=leave", self.fake.posts[0]["query"])

    def test_secret_not_in_errors(self):
        c = JiraClient(self.fake.url, EMAIL, "wrong-SECRET-zzz", allow_write=False)
        try:
            with self.assertRaises(JiraError) as cm:
                c.myself()
        finally:
            c.close()
        self.assertNotIn("SECRET", str(cm.exception))
        self.assertNotIn("SECRET", repr(cm.exception))

    # ---- commit ----
    def _schedule(self):
        w1 = self.store.create_work(["DEMO-1"], "One.", "mcp", minutes=60)
        w2 = self.store.create_work(["DEMO-2"], "Two.", "mcp", minutes=75)
        p = payload([entry(0, w1, "DEMO-1", "2026-11-18T09:00:00+01:00", 60, "One."),
                     entry(1, w2, "DEMO-2", "2026-11-18T10:00:00+01:00", 45, "Two."),
                     entry(2, w2, "DEMO-2", "2026-11-18T14:00:00+01:00", 30, "Two.")], {w1: 60, w2: 75})
        self.store.save_schedule("s1", p)
        return w1, w2

    def test_commit_writes_with_property(self):
        w1, _ = self._schedule()
        rep = commit.commit_schedule(self.store, self.client, "s1")
        self.assertEqual((rep["written"], rep["skipped"], rep["verified"], rep["mismatched"]), (3, 0, 3, 0))
        self.assertEqual(self.store.get_schedule("s1")["status"], "done")
        b = self.fake.posts[0]["body"]
        self.assertEqual(b["properties"][0]["value"], {"row_id": w1, "schedule_id": "s1", "seq": 0})
        self.assertEqual(len(self.store.jira_worklogs()), 3)

    def test_commit_retry_skips_written(self):
        self._schedule()
        self.fake.drop_after_store = {2}
        rep = commit.commit_schedule(self.store, self.client, "s1")
        self.assertTrue(rep["error"])
        self.assertEqual(self.store.get_schedule("s1")["status"], "failed")
        rep = commit.commit_schedule(self.store, self.client, "s1")
        self.assertEqual(rep["error"], None)
        self.assertEqual(sum(len(v) for v in self.fake.worklogs.values()), 3)
        self.assertEqual((rep["written"], rep["skipped"], rep["verified"]), (1, 2, 3))
        self.assertEqual(self.store.get_schedule("s1")["status"], "done")

    def test_commit_lost_before_store_then_retry(self):
        self._schedule()
        self.fake.drop_before_store = {1}
        rep = commit.commit_schedule(self.store, self.client, "s1")
        self.assertTrue(rep["error"])
        rep = commit.commit_schedule(self.store, self.client, "s1")
        self.assertEqual(sum(len(v) for v in self.fake.worklogs.values()), 3)
        self.assertEqual(rep["verified"], 3)

    def test_commit_done_schedule_is_not_rewritten(self):
        self._schedule()
        commit.commit_schedule(self.store, self.client, "s1")
        rep = commit.commit_schedule(self.store, self.client, "s1")
        self.assertEqual(rep["written"], 0)
        self.assertEqual(len(self.fake.posts), 3)

    def test_commit_skips_identical_manual_worklog(self):
        self._schedule()
        self.fake.add("DEMO-1", "acc-me", "2026-11-18T08:00:00.000+0000", 3600)
        rep = commit.commit_schedule(self.store, self.client, "s1")
        self.assertEqual((rep["written"], rep["skipped"], rep["verified"]), (2, 1, 3))

    def test_commit_refuses_payload_with_errors(self):
        self.store.save_schedule("bad", {"entries": [], "covers": {}, "errors": ["x"]})
        rep = commit.commit_schedule(self.store, self.client, "bad")
        self.assertTrue(rep["error"])
        self.assertEqual(self.fake.posts, [])

    def test_commit_disabled_writes_reports_error(self):
        self._schedule()
        c = JiraClient(self.fake.url, EMAIL, TOKEN, allow_write=False)
        try:
            rep = commit.commit_schedule(self.store, c, "s1")
        finally:
            c.close()
        self.assertIn("вимкнено", rep["error"])
        self.assertEqual(self.fake.posts, [])
        self.assertEqual(self.store.get_schedule("s1")["status"], "draft")

    def test_sync_replaces_copy(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T09:00:00.000+0100", 900)
        commit.sync(self.store, self.client, date(2026, 11, 13))
        self.assertEqual(len(self.store.jira_worklogs()), 1)
        self.fake.worklogs["DEMO-1"].clear()
        commit.sync(self.store, self.client, date(2026, 11, 13))
        self.assertEqual(self.store.jira_worklogs(), [])
        self.assertIsNotNone(self.store.meta_get("last_sync"))


    def test_foreign_key_refused_before_network(self):
        n = len(self.fake.requests)
        calls = (lambda: self.client.issue_worklogs("OPS-1", date(2026, 11, 13)),
                 lambda: self.client.my_worklogs(date(2026, 11, 13), ["OPS-1"]),
                 lambda: self.client.add_worklog("OPS-1", datetime(2026, 11, 18, 9, tzinfo=timezone.utc), 900, "x", {}))
        for call in calls:
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(len(self.fake.requests), n)

    def test_commit_foreign_key_no_network(self):
        w = self.store.create_work(["DEMO-1"], "One.", "mcp", minutes=60)
        self.store.save_schedule("x", payload([entry(0, w, "OPS-1", "2026-11-18T09:00:00+01:00", 60)], {w: 60}))
        n = len(self.fake.requests)
        rep = commit.commit_schedule(self.store, self.client, "x")
        self.assertIn("OPS-1", rep["error"])
        self.assertEqual(len(self.fake.requests), n)

    def test_jql_uses_project_keys(self):
        c = JiraClient(self.fake.url, EMAIL, TOKEN, keys=("DEMO", "INF"))
        try:
            self.fake.add("INF-2", "acc-me", "2026-11-16T09:00:00.000+0100", 900)
            self.fake.add("DEMO-1", "acc-me", "2026-11-16T09:00:00.000+0100", 900)
            c.issue_keys(date(2026, 11, 13))
        finally:
            c.close()
        q = [p for m, p in self.fake.requests if "search/jql" in p][-1]
        self.assertIn("project+in+%28DEMO%2C+INF%29", q)

    def test_started_after_in_project_tz(self):
        from zoneinfo import ZoneInfo
        c = JiraClient(self.fake.url, EMAIL, TOKEN, tz=ZoneInfo("Europe/Kyiv"))
        try:
            self.fake.add("DEMO-1", "acc-me", "2026-11-12T22:30:00.000+0000", 900)  # 00:30 Kyiv 13.11
            self.fake.add("DEMO-1", "acc-me", "2026-11-12T21:30:00.000+0000", 900)  # 23:30 Kyiv 12.11
            rows = c.issue_worklogs("DEMO-1", date(2026, 11, 13))
        finally:
            c.close()
        self.assertEqual([r["started_utc"] for r in rows], ["2026-11-12T22:30:00Z"])


    def test_started_after_includes_midnight(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-13T00:00:00.000+0100", 900)
        rows = self.client.issue_worklogs("DEMO-1", date(2026, 11, 13))
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
