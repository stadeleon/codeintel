import json
import os
import tempfile
import unittest
from datetime import date, datetime, timezone

from fakejira import EMAIL, TOKEN, FakeJira
from starlette.testclient import TestClient

import app as appmod
import projects as projmod
from jira import JiraClient
from store import Db

PROXY_TOKEN = "proxy-token-for-tests"
HOST = "http://worklog.codeintel.localhost"
WD = {"start": "09:00", "end": "18:00", "lunch_start": "13:00", "lunch_end": "14:00"}
CFG = {"default": "demo", "projects": {
    "demo": {"timezone": "Europe/Warsaw", "workday": WD, "norm_hours": 8,
                "workdays": ["mon", "tue", "wed", "thu", "fri"], "jira": {"keys": ["DEMO"], "secrets": "c.env"},
                "since": "2026-11-13", "writes_enabled": True},
    "other": {"timezone": "Europe/Kyiv", "workday": {"start": "10:00", "end": "19:00", "lunch_start": "14:00",
                                                      "lunch_end": "15:00"},
              "norm_hours": 6, "workdays": ["mon", "tue", "wed", "thu", "fri", "sat"],
              "jira": {"keys": ["OPS"], "secrets": "o.env"}, "since": "2026-11-13"}}}


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeJira()
        self.fake2 = FakeJira()
        self.db = Db(os.path.join(self.tmp.name, "w.db"), clock=lambda: datetime(2026, 11, 17, 12, tzinfo=timezone.utc))
        ps, default = projmod.parse(CFG)
        urls = {"demo": self.fake.url, "other": self.fake2.url}
        self.hub = appmod.Hub(self.db, ps, default,
                              lambda p: (lambda: JiraClient(urls[p.id], EMAIL, TOKEN, allow_write=p.writes_enabled,
                                                            keys=p.keys, tz=p.tz)),
                              today=lambda p: date(2026, 11, 17))
        self.svc = self.hub.get("demo")
        self.store = self.svc.store
        self.app = appmod.create_app(self.hub, PROXY_TOKEN)
        self.c = TestClient(self.app, base_url=HOST)
        self.c.__enter__()
        self.h = {"X-Codeintel-Token": PROXY_TOKEN}

    def tearDown(self):
        self.c.__exit__(None, None, None)
        self.fake.close()
        self.fake2.close()
        self.db.close()
        self.tmp.cleanup()

    def test_requires_token(self):
        for path in ("/", "/api/state"):
            self.assertEqual(self.c.get(path).status_code, 403)
            self.assertEqual(self.c.get(path, headers={"X-Codeintel-Token": "nope"}).status_code, 403)
            self.assertEqual(self.c.get(path, headers=self.h).status_code, 200)
        self.assertEqual(self.c.post("/mcp", json={}).status_code, 403)

    def test_login_sets_cookie_and_redirects(self):
        r = self.c.get("/login?token=bad", follow_redirects=False)
        self.assertEqual(r.status_code, 403)
        r = self.c.get(f"/login?token={PROXY_TOKEN}", follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/")
        sc = r.headers["set-cookie"]
        for part in ("codeintel_token=", "httponly", "samesite=strict", "path=/"):
            self.assertIn(part, sc.lower())
        c2 = TestClient(self.app, base_url=HOST, cookies={"codeintel_token": PROXY_TOKEN})
        self.assertEqual(c2.get("/api/state").status_code, 200)

    def test_cross_origin_post_refused(self):
        r = self.c.post("/api/sync", headers=dict(self.h, Origin="http://evil.example"))
        self.assertEqual(r.status_code, 403)
        r = self.c.post("/api/sync", headers=dict(self.h, Origin=HOST))
        self.assertEqual(r.status_code, 200)

    def test_mcp_tools_listed(self):
        hdr = dict(self.h, Accept="application/json, text/event-stream")
        r = self.c.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.c.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        body = r.text
        data = json.loads(body[body.index("{"):].splitlines()[0]) if "data:" in body else r.json()
        names = sorted(t["name"] for t in data["result"]["tools"])
        self.assertEqual(names, sorted(["work_start", "work_stop", "work_add", "work_list", "buffer_summary",
                                        "log_preview", "log_commit", "project_list", "project_use",
                                        "project_show", "work_mark_logged", "standup_list", "standup_get",
                                        "standup_save", "day_list", "day_get", "day_close", "day_reopen",
                                        "ticket_brief_set", "ticket_brief_get"]))

    def test_state_shape(self):
        self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        j = self.c.get("/api/state", headers=self.h).json()
        self.assertEqual(j["summary"], {"done_min": 60, "logged_min": 0, "buffer_min": 60})
        self.assertEqual(j["rows"][0]["status"], "буфер")
        self.assertIn("writes_enabled", j)

    def test_preview_then_commit_uses_same_entries(self):
        a = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        b = self.store.create_work(["DEMO-2", "DEMO-3"], "Batch.", "seed", minutes=60)
        r = self.c.post("/api/preview", headers=self.h, json={
            "row_ids": [a, b], "date_from": "2026-11-18", "mode": "add",
            "split": {str(b): {"DEMO-2": 45, "DEMO-3": 15}}}).json()
        self.assertEqual(r["errors"], [])
        self.assertEqual([(e["ticket"], e["start"], e["minutes"]) for e in r["entries"]],
                         [("DEMO-1", "09:00", 60), ("DEMO-2", "10:00", 45), ("DEMO-3", "10:45", 15)])
        rep = self.c.post("/api/commit", headers=self.h, json={"schedule_id": r["schedule_id"]}).json()
        self.assertEqual((rep["written"], rep["verified"], rep["error"]), (3, 3, None))
        got = sorted((p["key"], p["body"]["started"], p["body"]["timeSpentSeconds"]) for p in self.fake.posts)
        self.assertEqual(got, [("DEMO-1", "2026-11-18T09:00:00.000+0100", 3600),
                               ("DEMO-2", "2026-11-18T10:00:00.000+0100", 2700),
                               ("DEMO-3", "2026-11-18T10:45:00.000+0100", 900)])
        st = {x["id"]: x["status"] for x in self.c.get("/api/state", headers=self.h).json()["rows"]}
        self.assertEqual(st, {a: "залоговано", b: "залоговано"})

    def test_preview_refuses_logged_row_and_missing_description(self):
        a = self.store.create_work(["DEMO-1"], "", "seed", minutes=60)
        r = self.c.post("/api/preview", headers=self.h,
                        json={"row_ids": [a], "date_from": "2026-11-18", "mode": "add"}).json()
        self.assertTrue(r["errors"])
        self.assertIsNone(r["schedule_id"])

    def test_preview_rejects_ticket_not_in_row(self):
        a = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        r = self.c.post("/api/preview", headers=self.h, json={
            "row_ids": [a], "date_from": "2026-11-18", "mode": "add", "tickets": {str(a): ["DEMO-9"]}}).json()
        self.assertTrue(r["errors"])

    def test_edit_hours_refused_below_covered(self):
        a = self.store.work_add(["DEMO-1"], [("2026-11-16T08:00", "2026-11-16T10:00")], "One.", minutes=120)
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T09:00:00.000+0100", 3600)
        self.c.post("/api/sync", headers=self.h)
        r = self.c.patch(f"/api/works/{a}", headers=self.h, json={"minutes": 45})
        self.assertEqual(r.status_code, 400)
        r = self.c.patch(f"/api/works/{a}", headers=self.h, json={"minutes": 90, "description": "New."})
        self.assertEqual(r.status_code, 200)
        row = [x for x in self.c.get("/api/state", headers=self.h).json()["rows"] if x["id"] == a][0]
        self.assertEqual((row["minutes"], row["description"]), (90, "New."))

    def test_defaults_next_free_day(self):
        for h in range(9, 13):
            self.fake.add("DEMO-1", "acc-me", f"2026-11-17T{h:02d}:00:00.000+0100", 3600)
        for h in range(14, 18):
            self.fake.add("DEMO-1", "acc-me", f"2026-11-17T{h:02d}:00:00.000+0100", 3600)
        self.c.post("/api/sync", headers=self.h)
        j = self.c.get("/api/defaults", headers=self.h).json()
        self.assertEqual(j["date"], "2026-11-18")
        self.assertEqual(j["x_hours"], 8)
        j = self.c.get("/api/defaults?date=2026-11-17", headers=self.h).json()
        self.assertEqual(j["booked_min"], 480)

    def test_match_endpoint(self):
        a = self.store.create_work(["DEMO-5"], "A.", "seed", minutes=60)
        self.store.create_work(["DEMO-5"], "B.", "seed", minutes=60)
        self.fake.add("DEMO-5", "acc-me", "2026-11-16T09:00:00.000+0100", 900)
        self.c.post("/api/sync", headers=self.h)
        st = self.c.get("/api/state", headers=self.h).json()
        wid = st["unmatched"][0]["worklog_id"]
        self.assertEqual(self.c.post("/api/match", headers=self.h, json={"worklog_id": wid, "work_id": a}).status_code, 200)
        st = self.c.get("/api/state", headers=self.h).json()
        self.assertEqual(st["unmatched"], [])

    def test_mcp_work_tools_via_service(self):
        wid = self.svc.work_start(["DEMO-7"], "Started.")["work_id"]
        self.assertTrue(self.svc.work_stop(wid, "Done the thing.")["stopped"])
        rows = self.svc.work_list(ticket="DEMO-7")["rows"]
        self.assertEqual(rows[0]["description"], "Done the thing.")
        self.assertIn("buffer_hours", self.svc.buffer_summary())
        with self.assertRaises(ValueError):
            self.svc.work_add(["OPS-1"], [{"start": "2026-11-17T09:00", "end": "2026-11-17T10:00"}], "x")


    # ---- проєкти ----
    def mcp(self, name, args):
        hdr = dict(self.h, Accept="application/json, text/event-stream")
        r = self.c.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                   "params": {"name": name, "arguments": args}})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()["result"]
        self.assertFalse(res.get("isError"), res)
        return json.loads(res["content"][0]["text"])

    def test_projects_endpoint_and_cookie(self):
        self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        j = self.c.get("/api/projects", headers=self.h).json()
        self.assertEqual([p["id"] for p in j["projects"]], ["demo", "other"])
        self.assertEqual(j["selected"], "demo")
        o = self.c.get("/api/state?project=other", headers=self.h).json()
        self.assertEqual((o["rows"], o["summary"]["done_min"], o["project"]["id"]), ([], 0, "other"))
        c2 = TestClient(self.app, base_url=HOST, cookies={"codeintel_token": PROXY_TOKEN, "worklog_project": "other"})
        self.assertEqual(c2.get("/api/state").json()["project"]["timezone"], "Europe/Kyiv")
        self.assertEqual(c2.get("/api/projects").json()["selected"], "other")
        self.assertEqual(self.c.get("/api/state?project=nope", headers=self.h).status_code, 404)

    def test_mcp_project_param_and_use(self):
        r = self.mcp("work_add", {"tickets": ["OPS-3"], "intervals": [{"start": "2026-11-17T10:00",
                                                                       "end": "2026-11-17T11:00"}],
                                  "description": "Other.", "project": "other"})
        self.assertEqual(r["hours"], 1)
        self.assertEqual(self.mcp("work_list", {})["rows"], [])
        self.assertEqual(len(self.mcp("work_list", {"project": "other"})["rows"]), 1)
        with self.assertRaises(AssertionError):
            self.mcp("work_add", {"tickets": ["DEMO-3"], "intervals": [{"start": "2026-11-17T10:00",
                                                                        "end": "2026-11-17T11:00"}],
                                  "description": "x", "project": "other"})
        self.assertEqual(self.mcp("project_use", {"project": "other"}), {"active": "other"})
        self.assertEqual(len(self.mcp("work_list", {})["rows"]), 1)
        self.assertEqual(self.mcp("project_list", {})["active"], "other")
        show = self.mcp("project_show", {"project": "demo"})
        self.assertEqual((show["norm_hours"], show["jira_keys"]), (8, ["DEMO"]))
        self.assertNotIn("secrets", json.dumps(show))
        self.assertNotIn("c.env", json.dumps(show))

    def test_other_project_uses_own_jira_and_schedule(self):
        self.fake2.add("OPS-1", "acc-me", "2026-11-16T10:00:00.000+0200", 1800)
        n1 = len(self.fake.requests)
        self.assertEqual(self.c.post("/api/sync?project=other", headers=self.h).status_code, 200)
        self.assertEqual(len(self.fake.requests), n1)
        self.assertTrue(self.fake2.requests)
        st = self.c.get("/api/state?project=other", headers=self.h).json()
        self.assertEqual(st["rows"][0]["tickets"], ["OPS-1"])
        other = self.hub.get("other").store
        w = other.create_work(["OPS-2"], "Two.", "mcp", minutes=480)
        p = self.c.post("/api/preview?project=other", headers=self.h, json={
            "row_ids": [w], "date_from": "2026-11-21", "mode": "add"}).json()
        self.assertEqual(p["errors"], [])
        self.assertEqual([(e["date"], e["start"], e["minutes"]) for e in p["entries"]],
                         [("2026-11-21", "10:00", 240), ("2026-11-21", "15:00", 240)])
        self.assertTrue(any("норми" in x for x in p["warnings"]))
        d = self.c.get("/api/defaults?project=other", headers=self.h).json()
        self.assertEqual((d["date"], d["norm_hours"], d["window"]["start"]), ("2026-11-17", 6, "10:00"))
        rep = self.c.post("/api/commit?project=other", headers=self.h, json={"schedule_id": p["schedule_id"]}).json()
        self.assertIn("вимкнено", rep["error"])
        self.assertEqual(self.fake2.posts, [])
        self.assertEqual(self.c.post("/api/commit", headers=self.h, json={"schedule_id": p["schedule_id"]}).json()
                         ["error"], f"розкладу {p['schedule_id']} немає")


    # ---- рецензія a7cb311 ----
    def test_stale_schedule_not_written_twice(self):
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        a = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        b = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertIsNone(self.svc.commit(a["schedule_id"])["error"])
        rb = self.svc.commit(b["schedule_id"])
        self.assertIn("застарів", rb["error"])
        self.assertEqual(len(self.fake.posts), 1)

    def test_manual_jira_change_makes_schedule_stale(self):
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        a = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.fake.add("DEMO-9", "acc-me", "2026-11-18T09:00:00.000+0100", 3600)
        r = self.svc.commit(a["schedule_id"])
        self.assertIn("2026-11-18", r["error"])
        self.assertEqual(self.fake.posts, [])

    def test_partial_failure_retry_and_abandon(self):
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=600)
        self.fake.drop_before_store = {2}
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        r = self.svc.commit(p["schedule_id"])
        self.assertTrue(r["error"])
        st = self.svc.state()
        row = [x for x in st["rows"] if x["id"] == w][0]
        self.assertEqual(row["status"], "частково")
        self.assertGreater(st["summary"]["buffer_min"], 0)
        self.assertEqual([s["id"] for s in st["pending"]], [p["schedule_id"]])
        again = self.svc.preview({"row_ids": [w], "date_from": "2026-11-19", "mode": "add"})
        self.assertTrue(again["errors"])
        r = self.c.post("/api/commit", headers=self.h, json={"schedule_id": p["schedule_id"]}).json()
        self.assertIsNone(r["error"])
        self.assertEqual(sum(len(v) for v in self.fake.worklogs.values()), 3)
        st = self.svc.state()
        self.assertEqual(([x["status"] for x in st["rows"] if x["id"] == w], st["pending"]), (["залоговано"], []))

    def test_abandon_leaves_rest_in_buffer(self):
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=600)
        self.fake.drop_before_store = {2}
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.svc.commit(p["schedule_id"])
        self.assertEqual(self.c.post("/api/abandon", headers=self.h, json={"schedule_id": p["schedule_id"]}).status_code, 200)
        row = [x for x in self.svc.state()["rows"] if x["id"] == w][0]
        self.assertEqual((row["status"], row["covered_min"]), ("частково", 240))
        self.assertIn("скасовано", self.svc.commit(p["schedule_id"])["error"])
        p2 = self.svc.preview({"row_ids": [w], "date_from": "2026-11-19", "mode": "add"})
        self.assertEqual(p2["errors"], [])
        self.assertEqual(p2["total_before"], 360)

    def test_manual_split_smaller_stays_partial(self):
        w = self.store.create_work(["DEMO-1", "DEMO-2"], "Batch.", "seed", minutes=240)
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add",
                              "split": {str(w): {"DEMO-1": 15}}})
        self.assertEqual(p["rows"][0]["covers_min"], 15)
        self.assertTrue(any("буфері" in x for x in p["warnings"]))
        self.svc.commit(p["schedule_id"])
        row = [x for x in self.svc.state()["rows"] if x["id"] == w][0]
        self.assertEqual((row["status"], row["covered_min"]), ("частково", 15))

    def test_fit_chosen_matches_written(self):
        w = self.store.create_work([f"DEMO-{i}" for i in range(1, 10)], "Batch.", "seed", minutes=180)
        w2 = self.store.create_work(["DEMO-20"], "Big.", "seed", minutes=1200)
        p = self.svc.preview({"row_ids": [w, w2], "date_from": "2026-11-18", "mode": "fit", "x_hours": 8})
        self.assertEqual(p["errors"], [])
        for r in p["rows"]:
            self.assertEqual(r["chosen"], [t for t, _ in r["split"]])
            self.assertTrue(all(m >= 15 for _, m in r["split"]))
        batch = [r for r in p["rows"] if r["row_id"] == w][0]
        self.assertEqual(len(batch["chosen"]), batch["after_min"] // 15)

    def test_date_range_only_for_spread(self):
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "date_to": "2026-11-20", "mode": "add"})
        self.assertTrue(p["errors"])
        self.assertIsNone(p["schedule_id"])

    def test_bad_input_is_400(self):
        for body in ({"row_ids": ["x"], "date_from": "2026-11-18"},
                     {"row_ids": [1], "date_from": "2026-11-18", "mode": "fit", "x_hours": "abc"},
                     {"row_ids": [1], "date_from": "18.11"}, {"row_ids": [1]},
                     {"row_ids": [1], "date_from": "2026-11-18", "mode": "zzz"},
                     {"row_ids": [1], "date_from": "2026-11-18", "split": {"1": {"DEMO-1": "x"}}}):
            r = self.c.post("/api/preview", headers=self.h, json=body)
            self.assertEqual(r.status_code, 400, body)
            self.assertIn("error", r.json())
        r = self.c.post("/api/preview", headers=dict(self.h, **{"Content-Type": "application/json"}), content=b"{bad")
        self.assertEqual(r.status_code, 400)
        r = self.c.patch("/api/works/1", headers=self.h, json={"minutes": "60"})
        self.assertEqual(r.status_code, 400)

    def test_work_start_without_ticket_mcp_error(self):
        with self.assertRaises(AssertionError):
            self.mcp("work_start", {"tickets": [], "project": "demo"})


    def test_deleted_in_jira_accept_and_relog(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T11:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.svc.commit(p["schedule_id"])
        self.fake.worklogs["DEMO-1"].clear()
        self.svc.sync()
        row = [x for x in self.svc.state()["rows"] if x["id"] == w][0]
        self.assertEqual(row["status"], "розбіжність")
        self.assertEqual(self.svc.state()["summary"]["buffer_min"], 120)
        self.assertEqual(self.c.post("/api/accept", headers=self.h, json={"work_id": w}).status_code, 200)
        p2 = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertEqual(p2["errors"], [])
        self.assertIsNone(self.svc.commit(p2["schedule_id"])["error"])
        self.assertEqual([x["status"] for x in self.svc.state()["rows"] if x["id"] == w], ["залоговано"])

    def test_worklogs_before_since_not_imported_and_cleaned(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-12T10:00:00.000+0100", 3600)
        w = self.store.work_add(["DEMO-1"], [("2026-11-13T09:00", "2026-11-13T10:00")], "Did X")
        self.svc.sync()
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-13", "mode": "add"})
        self.svc.commit(p["schedule_id"])
        rows = self.svc.state()["rows"]
        self.assertEqual([(x["source"], x["status"]) for x in rows], [("mcp", "залоговано")])
        self.assertTrue(all(x["started_utc"] >= "2026-11-12T23:00:00Z" for x in self.store.jira_worklogs()))

    def test_sync_unexpected_error_recorded_not_500(self):
        def boom():
            raise RuntimeError("kaput")
        self.svc.client_factory = boom
        r = self.c.post("/api/sync", headers=self.h)
        self.assertEqual(r.status_code, 502)
        self.assertIn("kaput", self.svc.state()["last_sync_error"])

    def test_commit_unexpected_error_not_stuck(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        orig = JiraClient.add_worklog
        JiraClient.add_worklog = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            r = self.svc.commit(p["schedule_id"])
        finally:
            JiraClient.add_worklog = orig
        self.assertIn("boom", r["error"])
        self.assertEqual(self.store.get_schedule(p["schedule_id"])["status"], "failed")

    def test_page_default_project_ignores_mcp_active(self):
        self.mcp("project_use", {"project": "other"})
        self.assertEqual(self.c.get("/api/state", headers=self.h).json()["project"]["id"], "demo")
        self.assertEqual(self.c.get("/api/projects", headers=self.h).json()["selected"], "demo")

    def test_old_drafts_cleaned(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "Did X")
        self.store.save_schedule("old", {"entries": []})
        self.db.db.execute("UPDATE schedules SET created_at='2026-11-10T00:00:00Z' WHERE id='old'")
        self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertIsNone(self.store.get_schedule("old"))


    # ---- рецензія a0bf3bc ----
    def _row(self, w):
        return [x for x in self.svc.state()["rows"] if x["id"] == w][0]

    def test_n1_no_pre_since_leak(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-12T10:00:00.000+0100", 7200)
        self.svc.sync()
        w = self.store.work_add(["DEMO-1"], [("2026-11-13T09:00", "2026-11-13T10:00")], "One.")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-13", "mode": "add"})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        st = self.svc.state()
        self.assertEqual([x["source"] for x in st["rows"]], ["mcp"])
        self.assertEqual(st["summary"]["logged_min"], 60)
        self.assertTrue(all(x["started_utc"] >= "2026-11-12T23:00:00Z" for x in self.store.jira_worklogs()))
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-12", "mode": "add"})
        self.assertTrue(any("раніша за початок обліку" in e for e in p["errors"]))

    def test_n2_retry_when_jira_drops_properties(self):
        orig = self.fake.add
        self.fake.add = lambda key, author, started, seconds, comment=None, properties=None: orig(
            key, author, started, seconds, comment, None)
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T19:00")], "One.")
        self.fake.drop_before_store = {2}
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertTrue(self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(self._row(w)["status"], "частково")
        r = self.svc.commit(p["schedule_id"])
        self.assertIsNone(r["error"])
        self.assertEqual(sum(len(v) for v in self.fake.worklogs.values()), 3)
        self.assertEqual(self._row(w)["status"], "залоговано")

    def test_n3_edit_hours_with_open_interval(self):
        t = [datetime(2026, 11, 17, 8, tzinfo=timezone.utc)]
        self.db.clock = lambda: t[0]
        self.store.clock = self.db.clock
        wid = self.svc.work_start(["DEMO-5"], "X.")["work_id"]
        t[0] = datetime(2026, 11, 17, 9, tzinfo=timezone.utc)
        self.assertEqual(self._row(wid)["minutes"], 60)
        self.svc.update_work(wid, minutes=90)
        t[0] = datetime(2026, 11, 17, 10, tzinfo=timezone.utc)
        self.svc.work_stop(wid)
        self.assertEqual(self._row(wid)["minutes"], 150)

    def test_n4_bad_bodies_are_400(self):
        c = TestClient(self.app, base_url=HOST, raise_server_exceptions=False)
        for path, body in (("/api/commit", [1]), ("/api/abandon", [1]), ("/api/match", [1]), ("/api/accept", [1]), ("/api/accept", {"work_id": None}),
                           ("/api/match", {"worklog_id": "1", "work_id": {"a": 1}}), ("/api/accept", {"work_id": "x"})):
            self.assertEqual(c.post(path, headers=self.h, json=body).status_code, 400, (path, body))
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        for x in ("Infinity", "NaN", "-1", "1e400", "true"):
            r = c.post("/api/preview", headers=dict(self.h, **{"Content-Type": "application/json"}),
                       content=('{"row_ids": [%d], "date_from": "2026-11-18", "mode": "fit", "x_hours": %s}' % (w, x)).encode())
            self.assertEqual(r.status_code, 400, x)

    def test_n5_written_but_changed_is_mismatch_not_pending(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "One.")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        orig = self.fake.add

        def short(key, author, started, seconds, comment=None, properties=None):
            return orig(key, author, started, seconds // 2, comment, properties)
        self.fake.add = short
        r = self.svc.commit(p["schedule_id"])
        self.assertEqual(r["mismatched"], 1)
        self.assertIn("розбіжність", r["error"])
        self.assertEqual(self.store.get_schedule(p["schedule_id"])["status"], "mismatch")
        st = self.svc.state()
        self.assertEqual(st["pending"], [])
        self.assertEqual(self._row(w)["status"], "розбіжність")
        self.assertIn("Прийняти", self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(len(self.fake.posts), 1)
        self.svc.accept(w)
        row = self._row(w)
        self.assertEqual((row["status"], row["covered_min"]), ("частково", 30))

    def test_n6_hours_change_makes_schedule_stale(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "One.")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.svc.update_work(w, minutes=120)
        r = self.svc.commit(p["schedule_id"])
        self.assertIn("години змінились", r["error"])
        self.assertEqual(self.fake.posts, [])


    # ---- рецензія aee2d90: інваріант «у Jira на тікеті не більше, ніж зроблено» ----
    def test_r1_resume_after_manual_remainder_refused(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T14:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "as_is"})
        self.fake.drop_before_store = {2}
        self.assertTrue(self.svc.commit(p["schedule_id"])["error"])
        self.fake.add("DEMO-1", "acc-me", "2026-11-19T10:00:00.000+0100", 3600)  # решту залогував руками
        self.svc.sync()
        r = self.svc.commit(p["schedule_id"])
        self.assertIn("подвійний облік", r["error"])
        self.assertEqual(sum(w_["timeSpentSeconds"] for w_ in self.fake.worklogs["DEMO-1"]), 5 * 3600)

    def test_r1b_done_deleted_and_relogged_by_hand_never_rewritten(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T11:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        self.fake.worklogs["DEMO-1"].clear()
        self.fake.add("DEMO-1", "acc-me", "2026-11-19T10:00:00.000+0100", 7200)
        self.svc.sync()
        for _ in range(2):
            r = self.svc.commit(p["schedule_id"])
            self.assertTrue(r["error"])
            self.assertNotIn(self.store.get_schedule(p["schedule_id"])["status"], ("failed", "committing"))
        self.assertEqual(self.svc.state()["pending"], [])
        self.assertEqual(len(self.fake.posts), 1)

    def test_r3_work_and_manual_log_before_since_not_relogged(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-12T09:00:00.000+0100", 7200)
        w = self.store.work_add(["DEMO-1"], [("2026-11-12T09:00", "2026-11-12T11:00")], "Did X")
        self.svc.sync()
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertTrue(p["errors"])
        self.assertIsNone(p["schedule_id"])
        self.assertEqual(self.fake.posts, [])

    def test_r5_accept_enlarged_keeps_discrepancy(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T11:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.svc.commit(p["schedule_id"])
        self.fake.worklogs["DEMO-1"][0]["timeSpentSeconds"] = 5 * 3600
        self.svc.sync()
        self.svc.accept(w)
        row = self._row(w)
        self.assertEqual((row["status"], row["covered_min"]), ("розбіжність", 300))

    def test_manual_unmatched_worklog_blocks_double(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T11:00")], "Did X")
        self.fake.add("DEMO-1", "acc-me", "2026-11-18T09:00:00.000+0100", 7200)
        self.fake.add("DEMO-1", "acc-other", "2026-11-18T09:00:00.000+0100", 36000)
        self.svc.sync()
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-19", "mode": "add"})
        self.assertIn("подвійний облік", self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(self.fake.posts, [])

    def test_other_authors_worklogs_do_not_block(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T11:00")], "Did X")
        self.fake.add("DEMO-1", "acc-other", "2026-11-18T09:00:00.000+0100", 36000)
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-19", "mode": "add"})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])

    def test_batch_three_tickets_with_separate_manual_work(self):
        # ручний ворклог на тікет пачки — окрема робота (дзеркало): зроблене тікета росте разом із ним,
        # тож пачка записується на всі 3 тікети; повторний запис тієї самої пачки — «застарів»
        w = self.store.work_add(["DEMO-1", "DEMO-2", "DEMO-3"], [("2026-11-16T09:00", "2026-11-16T10:30")], "Ship.")
        self.fake.add("DEMO-2", "acc-me", "2026-11-17T09:00:00.000+0100", 90 * 60)
        self.svc.sync()
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        p2 = self.svc.preview({"row_ids": [w], "date_from": "2026-11-19", "mode": "add"})
        self.assertEqual([e["ticket"] for e in p["entries"]], ["DEMO-1", "DEMO-2", "DEMO-3"])
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        self.assertIn("застарів", self.svc.commit(p2["schedule_id"])["error"])
        self.assertEqual(len(self.fake.posts), 3)

    def test_batch_ticket_with_unmatched_duplicate_refused(self):
        # ручний ворклог на тікет — кандидат незакритого однотікетного рядка (не дзеркало):
        # запис цього рядка ще раз зупиняє інваріант
        r = self.store.work_add(["DEMO-2"], [("2026-11-16T09:00", "2026-11-16T10:30")], "Two.")
        self.fake.add("DEMO-2", "acc-me", "2026-11-17T09:00:00.000+0100", 90 * 60)
        self.svc.sync()
        self.assertEqual(self.svc.state()["unmatched"][0]["candidates"], [r])
        p = self.svc.preview({"row_ids": [r], "date_from": "2026-11-18", "mode": "add"})
        self.assertIn("DEMO-2", self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(self.fake.posts, [])

    def test_fit_stretch_passes_invariant(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "fit", "x_hours": 8})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(self._row(w)["status"], "залоговано")

    def test_r6_missing_credentials_is_clear_409(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})

        def nocreds():
            from jira import JiraError
            raise JiraError("немає файлу облікових даних c.env для проєкту demo")
        self.svc.client_factory = nocreds
        r = self.c.post("/api/commit", headers=self.h, json={"schedule_id": p["schedule_id"]})
        self.assertEqual(r.status_code, 409)
        self.assertIn("облікових даних", r.json()["error"])
        self.assertEqual(self.store.get_schedule(p["schedule_id"])["status"], "draft")

    def test_m1_match_adopts_immediately(self):
        a = self.store.work_add(["DEMO-8"], [("2026-11-18T09:00", "2026-11-18T10:00")], "Work.")
        self.fake.add("DEMO-8", "acc-me", "2026-11-17T09:00:00.000+0100", 1800)
        self.svc.sync()
        jr = [x for x in self.svc.state()["rows"] if x["source"] == "jira"][0]
        r = self.c.post("/api/rebind", headers=self.h, json={"from_work_id": jr["id"], "to_work_id": a})
        self.assertEqual(r.status_code, 200)
        rows = {x["id"]: x for x in self.svc.state()["rows"]}
        self.assertNotIn(jr["id"], rows)
        self.assertEqual(rows[a]["logged_min"], 30)
        self.assertEqual(self.c.post("/api/rebind", headers=self.h, json={"from_work_id": a, "to_work_id": a}).status_code, 404)

    def test_m3_full_sync_reads_service_tickets_directly(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.svc.commit(p["schedule_id"])
        orig = self.fake._search
        self.fake._search = lambda q: {"issues": [], "isLast": True}  # індекс JQL відстає
        try:
            self.svc.sync()
        finally:
            self.fake._search = orig
        self.assertEqual(self._row(w)["status"], "залоговано")


    def test_m5_open_interval_row_refused(self):
        wid = self.svc.work_start(["DEMO-5"], "X.")["work_id"]
        p = self.svc.preview({"row_ids": [wid], "date_from": "2026-11-18", "mode": "add"})
        self.assertTrue(any("триває" in e for e in p["errors"]))

    def test_m1_work_before_since_not_logged(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-12T09:00", "2026-11-12T11:00")], "Old.")
        self.assertEqual((self._row(w)["status"], self._row(w)["pre_since_min"]), ("до обліку", 120))
        self.assertEqual(self.svc.state()["summary"]["buffer_min"], 0)
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertTrue(p["errors"])
        self.assertIsNone(p["schedule_id"])


    # ---- рецензія a1fc930 ----
    def test_rev4_a_accept_shortened_then_log_remainder(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T11:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-17", "mode": "add"})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        self.fake.worklogs["DEMO-1"][0]["timeSpentSeconds"] = 3600
        self.svc.sync()
        self.svc.accept(w)
        self.assertEqual(self._row(w)["covered_min"], 60)
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-17", "mode": "add"})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(sum(x["timeSpentSeconds"] for x in self.fake.worklogs["DEMO-1"]), 7200)
        self.assertEqual(self._row(w)["status"], "залоговано")

    def _refused_draft(self):
        r1 = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "Part 1")
        p = self.svc.preview({"row_ids": [r1], "date_from": "2026-11-16", "mode": "add"})
        self.svc.commit(p["schedule_id"])
        self.fake.add("DEMO-1", "acc-me", "2026-11-18T11:00:00.000+0100", 3600)  # руками: кандидат r2 → не дзеркало
        r2 = self.store.work_add(["DEMO-1"], [("2026-11-17T09:00", "2026-11-17T10:00")], "Part 2")
        self.svc.sync()
        p = self.svc.preview({"row_ids": [r2], "date_from": "2026-11-19", "mode": "add"})
        self.assertEqual(p["errors"], [])
        return p["schedule_id"]

    def test_rev4_b_refusal_leaves_clean_draft_and_cleanup_works(self):
        sid = self._refused_draft()
        r = self.svc.commit(sid)
        self.assertIn("подвійний облік", r["error"])
        self.assertEqual(self.store.get_schedule(sid)["status"], "draft")
        self.assertEqual(self.db.q("SELECT count(*) FROM expected WHERE schedule_id=?", (sid,))[0][0], 0)
        self.db.db.execute("UPDATE schedules SET created_at='2026-11-10T00:00:00Z' WHERE id=?", (sid,))
        r3 = self.store.work_add(["DEMO-2"], [("2026-11-16T09:00", "2026-11-16T10:00")], "Other")
        r = self.c.post("/api/preview", headers=self.h, json={"row_ids": [r3], "date_from": "2026-11-19", "mode": "add"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(self.store.get_schedule(sid))

    def test_rev4_b2_cleanup_old_draft_with_expected(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "X")
        self.store.save_schedule("old", {"entries": []})
        self.store.add_expected("old", [{"seq": 0, "row_id": w, "issue_key": "DEMO-1", "started_utc": "2026-11-18T08:00:00Z",
                                         "seconds": 900, "covers_min": 15}])
        self.db.db.execute("UPDATE schedules SET created_at='2026-11-10T00:00:00Z' WHERE id='old'")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-19", "mode": "add"})
        self.assertEqual(p["errors"], [])
        self.assertIsNone(self.store.get_schedule("old"))

    def test_rev4_c_separate_manual_work_is_mirror_and_does_not_block(self):
        r1 = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "Part 1")
        p = self.svc.preview({"row_ids": [r1], "date_from": "2026-11-16", "mode": "add"})
        self.svc.commit(p["schedule_id"])
        self.fake.add("DEMO-1", "acc-me", "2026-11-17T15:00:00.000+0100", 3600)  # окрема робота руками
        self.svc.sync()
        self.assertEqual(sorted(x["source"] for x in self.svc.state()["rows"]), ["jira", "mcp"])
        r2 = self.store.work_add(["DEMO-1"], [("2026-11-18T09:00", "2026-11-18T10:00")], "Part 2")
        p = self.svc.preview({"row_ids": [r2], "date_from": "2026-11-18", "mode": "add"})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(sum(x["timeSpentSeconds"] for x in self.fake.worklogs["DEMO-1"]), 3 * 3600)

    def test_rev4_c_vs_r1_duplicate_candidate_still_refused(self):
        # ручний ворклог, що є кандидатом незакритого рядка, НЕ дзеркало → дубль відмовляє
        sid = self._refused_draft()
        self.assertIn("подвійний облік", self.svc.commit(sid)["error"])
        self.assertEqual(sum(x["timeSpentSeconds"] for x in self.fake.worklogs["DEMO-1"]), 2 * 3600)


    def test_row_spanning_since_logs_only_part_after_since(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-07T09:00", "2026-11-07T09:30"),
                                             ("2026-11-17T09:00", "2026-11-17T12:00")], "Long work.")
        row = self._row(w)
        self.assertEqual((row["minutes"], row["pre_since_min"], row["status"]), (210, 30, "буфер"))
        self.assertEqual(self.svc.state()["summary"]["buffer_min"], 180)
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertEqual((p["errors"], p["total_before"]), ([], 180))
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        row = self._row(w)
        self.assertEqual((row["status"], row["covered_min"]), ("залоговано", 180))
        self.assertEqual(self.svc.state()["summary"]["buffer_min"], 0)


    # ---- рецензія a34ea2f: дзеркало переоцінюється, щойно зʼявився рядок тієї самої роботи ----
    def test_rev5_e_manual_logged_before_row_added_not_relogged(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T14:00:00.000+0100", 3600)
        self.svc.sync()
        self.assertEqual([x["source"] for x in self.svc.state()["rows"]], ["jira"])
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T14:00", "2026-11-16T15:00")], "Did X")
        self.svc.sync()
        rows = self.svc.state()["rows"]
        self.assertEqual([(x["source"], x["status"]) for x in rows], [("mcp", "залоговано")])
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-17", "mode": "add"})
        self.assertTrue(p["errors"])
        self.assertEqual(self.fake.posts, [])

    def test_rev5_e2_live_timer_after_manual_log(self):
        t = [datetime(2026, 11, 17, 8, tzinfo=timezone.utc)]
        self.db.clock = lambda: t[0]
        self.store.clock = self.db.clock
        self.fake.add("DEMO-1", "acc-me", "2026-11-17T09:00:00.000+0100", 3600)
        self.svc.sync()
        w = self.svc.work_start(["DEMO-1"], "Did Y")["work_id"]
        t[0] = datetime(2026, 11, 17, 9, tzinfo=timezone.utc)
        self.svc.work_stop(w)
        self.assertEqual([(x["source"], x["status"]) for x in self.svc.state()["rows"]], [("mcp", "залоговано")])
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertTrue(p["errors"])
        self.assertEqual(self.fake.posts, [])

    def test_rev5_human_match_is_final(self):
        w1 = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "One.")
        self.fake.add("DEMO-1", "acc-me", "2026-11-17T09:00:00.000+0100", 3600)
        self.svc.sync()
        wl_id = self.svc.state()["unmatched"][0]["worklog_id"]
        self.svc.match(wl_id, w1)
        w2 = self.store.work_add(["DEMO-1"], [("2026-11-17T09:00", "2026-11-17T10:00")], "Two.")
        self.svc.sync()
        rows = {x["id"]: x for x in self.svc.state()["rows"]}
        self.assertEqual((rows[w1]["status"], rows[w2]["status"]), ("залоговано", "буфер"))


    # ---- a34ea2f на fc93721: хвилини до since не дають інваріанту запасу й не ховають дубль ----
    def test_rev5_f1_pre_since_minutes_give_no_slack(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-07T09:00", "2026-11-07T11:00"),
                                             ("2026-11-14T09:00", "2026-11-14T11:00")], "Did X")
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T15:00:00.000+0100", 3600)  # ручний дубль-кандидат
        self.svc.sync()
        self.assertEqual(self.svc.state()["unmatched"][0]["candidates"], [w])
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertEqual(p["total_before"], 120)
        self.assertIn("подвійний облік", self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(self.fake.posts, [])

    def test_rev5_f2_duplicate_of_post_since_part_is_visible(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-07T09:00", "2026-11-07T11:00"),
                                             ("2026-11-14T09:00", "2026-11-14T10:00")], "Did X")
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(self._row(w)["status"], "залоговано")
        self.fake.add("DEMO-1", "acc-me", "2026-11-14T15:00:00.000+0100", 3600)  # руками ще раз ту саму годину
        self.svc.sync()
        self.assertEqual(self._row(w)["status"], "розбіжність")


    # ---- a3fd3d6: дзеркало — лише коли немає кандидатів; перехід — лише якщо вміщається ----
    def test_rev6_g1_mirror_first_then_earlier_row(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T10:00:00.000+0100", 3600)
        self.svc.sync()
        w = self.store.work_add(["DEMO-1"], [("2026-11-14T09:00", "2026-11-14T10:00")], "Did X")
        self.svc.sync()
        st = self.svc.state()
        self.assertEqual([x["source"] for x in st["rows"]], ["mcp"])
        self.assertEqual(st["unmatched"][0]["candidates"], [w])
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertIn("подвійний облік", self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(self.fake.posts, [])

    def test_rev6_g1_control_row_first(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-14T09:00", "2026-11-14T10:00")], "Did X")
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T10:00:00.000+0100", 3600)
        self.svc.sync()
        self.assertEqual(self.svc.state()["unmatched"][0]["candidates"], [w])
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertIn("подвійний облік", self.svc.commit(p["schedule_id"])["error"])

    def test_rev6_g3_larger_mirror_not_absorbed_by_smaller_row(self):
        self.fake.add("DEMO-1", "acc-me", "2026-11-16T15:00:00.000+0100", 7200)
        self.svc.sync()
        a = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "A")
        self.svc.sync()
        st = self.svc.state()
        self.assertEqual({x["id"]: x["status"] for x in st["rows"]}, {a: "буфер"})
        self.assertEqual(st["unmatched"][0]["candidates"], [a])
        self.assertEqual(st["summary"]["logged_min"], 120)


    def test_rev6_k2_pre_since_part_logged_by_hand_accept(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-07T09:00", "2026-11-07T12:00"),
                                             ("2026-11-14T09:00", "2026-11-14T10:00")], "X")
        self.fake.add("DEMO-1", "acc-me", "2026-11-14T13:00:00.000+0100", 3 * 3600)  # доsince-частину руками
        self.svc.sync()
        self.assertEqual(self._row(w)["status"], "розбіжність")
        self.assertEqual(self.c.post("/api/accept", headers=self.h, json={"work_id": w}).status_code, 200)
        row = self._row(w)
        self.assertEqual(row["status"], "залоговано")
        self.assertEqual(self.svc.state()["summary"]["buffer_min"], 0)
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertTrue(p["errors"])
        self.assertEqual(self.c.post("/api/accept", headers=self.h, json={"work_id": w}).status_code, 400)


    # ---- зарахувати зовнішні ворклоги як «вмістити» ----
    def _ext(self):
        w = self.store.work_add(["DEMO-1", "DEMO-2"], [("2026-11-15T09:00", "2026-11-15T12:00")], "Release.")
        a = self.fake.add("DEMO-1", "acc-me", "2026-11-17T09:00:00.000+0100", 1800)
        b = self.fake.add("DEMO-2", "acc-me", "2026-11-17T09:30:00.000+0100", 1800)
        self.svc.sync()
        return w, a["id"], b["id"]

    def test_mark_logged_fit_closes_row(self):
        w, a, b = self._ext()
        self.assertEqual(self._row(w)["status"], "буфер")
        r = self.mcp("work_mark_logged", {"work_id": w, "worklog_ids": [a, b], "project": "demo"})
        self.assertEqual(r["status"], "залоговано")
        st = self.svc.state()
        self.assertEqual([x["source"] for x in st["rows"]], ["mcp"])  # дзеркала прибрано
        self.assertEqual((st["summary"]["buffer_min"], st["summary"]["logged_min"]), (0, 60))
        row = self._row(w)
        self.assertEqual((row["covered_min"], row["logged_min"]), (180, 60))
        p = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add"})
        self.assertTrue(p["errors"])

    def test_mark_logged_invariant_treats_row_as_closed(self):
        # рядок 3 год зараховано пів годиною ворклогу «як вмістити»: інваріант рахує 3 год покритими
        w = self.store.work_add(["DEMO-1"], [("2026-11-15T09:00", "2026-11-15T12:00")], "Release.")
        a = self.fake.add("DEMO-1", "acc-me", "2026-11-17T09:00:00.000+0100", 1800)["id"]
        self.svc.sync()
        self.svc.mark_logged(w, [a])
        w2 = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "More.")
        p = self.svc.preview({"row_ids": [w2], "date_from": "2026-11-18", "mode": "add"})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])  # нова робота — законно
        w3 = self.store.work_add(["DEMO-1"], [("2026-11-16T10:00", "2026-11-16T11:00")], "Third.")
        self.fake.add("DEMO-1", "acc-me", "2026-11-19T09:00:00.000+0100", 3600)  # ручний дубль-кандидат w3
        self.svc.sync()
        p = self.svc.preview({"row_ids": [w3], "date_from": "2026-11-20", "mode": "add"})
        self.assertIn("подвійний облік", self.svc.commit(p["schedule_id"])["error"])

    def test_mark_logged_deleted_in_jira_is_discrepancy(self):
        w, a, b = self._ext()
        self.svc.mark_logged(w, [a, b])
        self.fake.worklogs["DEMO-2"].clear()
        self.svc.sync()
        self.assertEqual(self._row(w)["status"], "розбіжність")

    def test_mark_logged_validation(self):
        w, a, b = self._ext()
        other = self.store.work_add(["DEMO-9"], [("2026-11-15T09:00", "2026-11-15T10:00")], "Nine.")
        for wid, ids, mode in ((other, [a], "fit"), (w, ["999999"], "fit"), (w, [], "fit"), (w, [a], "add")):
            with self.assertRaises(ValueError):
                self.svc.mark_logged(wid, ids, mode)
        self.assertEqual(self.c.post("/api/mark_logged", headers=self.h,
                                     json={"work_id": 9999, "worklog_ids": [a]}).status_code, 404)
        self.assertEqual(self.c.post("/api/mark_logged", headers=self.h,
                                     json={"work_id": w, "worklog_ids": "x"}).status_code, 400)
        self.assertEqual(self.c.post("/api/mark_logged", headers=self.h,
                                     json={"work_id": w, "worklog_ids": [a, b]}).status_code, 200)
        self.assertEqual(self._row(w)["status"], "залоговано")


if __name__ == "__main__":
    unittest.main()
