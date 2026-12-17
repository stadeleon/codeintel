"""HTTP routes and MCP tools of day closing on a real ASGI app: token, Origin, confirm, drift, state block."""
import json
import unittest

from starlette.testclient import TestClient

import app as appmod
from demo_scenario import HOST, PROXY_TOKEN
from daytest_env import DayEnv


class HttpEnv(DayEnv):
    def setUp(self):
        super().setUp()
        self.c = TestClient(appmod.create_app(self.hub, PROXY_TOKEN), base_url=HOST)
        self.c.__enter__()
        self.addCleanup(lambda: self.c.__exit__(None, None, None))
        self.h = {"X-Codeintel-Token": PROXY_TOKEN, "Origin": HOST}
        self.hdr_mcp = {"X-Codeintel-Token": PROXY_TOKEN, "Accept": "application/json, text/event-stream"}
        self.c.post("/mcp", headers=self.hdr_mcp, json={"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00", "Перше.")

    def get(self, path, **kw):
        return self.c.get(path + ("&" if "?" in path else "?") + "project=sample", headers=self.h, **kw)

    def post(self, path, body=None, headers=None):
        return self.c.post(path + "?project=sample", headers=headers or self.h, **({"json": body} if body is not None else {}))

    def mcp(self, name, args, error=False):
        r = self.c.post("/mcp", headers=self.hdr_mcp, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                            "params": {"name": name, "arguments": args}})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()["result"]
        self.assertEqual(bool(res.get("isError")), error, res)
        return res["content"][0]["text"] if error else json.loads(res["content"][0]["text"])


class RouteSecurityTest(HttpEnv):
    CALLS = [("get", "/api/days"), ("get", "/api/days/2026-11-28"), ("post", "/api/days/2026-11-28/close"),
             ("post", "/api/days/catchup"), ("post", "/api/days/2026-11-28/reopen")]

    def test_every_day_route_requires_the_token(self):
        for method, path in self.CALLS:
            for headers in ({}, {"X-Codeintel-Token": "nope"}):
                with self.subTest(path=path, headers=headers):
                    r = getattr(self.c, method)(path + "?project=sample", headers=headers)
                    self.assertEqual(r.status_code, 403)
        self.assertEqual(self.rows("SELECT count(*) FROM day_closes"), [(0,)])

    def test_cookie_token_also_works_for_reading(self):
        c2 = TestClient(appmod.create_app(self.hub, PROXY_TOKEN), base_url=HOST, cookies={"codeintel_token": PROXY_TOKEN})
        self.assertEqual(c2.get("/api/days?project=sample").status_code, 200)

    def test_cross_origin_post_refused_and_writes_nothing(self):
        evil = {"X-Codeintel-Token": PROXY_TOKEN, "Origin": "http://evil.example"}
        for path, body in (("/api/days/2026-11-28/close", None), ("/api/days/catchup", None),
                           ("/api/days/2026-11-28/reopen", {"reason": "x", "confirm": True})):
            with self.subTest(path=path):
                r = self.post(path, body, headers=evil)
                self.assertEqual(r.status_code, 403)
        self.assertEqual(self.rows("SELECT count(*) FROM day_closes"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM day_close_log"), [(0,)])

    def test_same_origin_post_accepted(self):
        self.assertEqual(self.post("/api/days/2026-11-28/close").status_code, 200)

    def test_post_without_origin_header_is_accepted_like_other_routes(self):
        r = self.post("/api/days/2026-11-28/close", headers={"X-Codeintel-Token": PROXY_TOKEN})
        self.assertEqual(r.status_code, 200)


class RouteBehaviourTest(HttpEnv):
    def test_close_returns_state_and_standup_id_and_is_idempotent(self):
        a = self.post("/api/days/2026-11-28/close").json()
        b = self.post("/api/days/2026-11-28/close").json()
        self.assertEqual(a, b)
        self.assertEqual((a["closed"], a["state"]), (["2026-11-28"], "closed"))
        self.assertIsNotNone(a["standup_id"])

    def test_close_of_today_or_garbage_is_400(self):
        for day in ("2026-11-30", "2026-12-24", "2026-11-19", "garbage", "2026-02-30"):
            with self.subTest(day=day):
                r = self.post(f"/api/days/{day}/close")
                self.assertEqual(r.status_code, 400, r.text)
                self.assertIn("error", r.json())

    def test_catchup_closes_everything_due(self):
        r = self.post("/api/days/catchup").json()
        self.assertEqual(r["closed"], [f"2026-11-{d}" for d in range(20, 30)])
        self.assertEqual(self.post("/api/days/catchup").json(), {"closed": []})

    def test_list_filters_and_bad_dates(self):
        days = self.get("/api/days").json()["days"]
        self.assertEqual((days[0]["day"], days[-1]["day"]), ("2026-11-30", "2026-11-20"))
        part = self.get("/api/days?from=2026-11-27&to=2026-11-28").json()["days"]
        self.assertEqual([d["day"] for d in part], ["2026-11-28", "2026-11-27"])
        self.assertEqual(self.get("/api/days?from=bad").status_code, 400)

    def test_reopen_needs_confirm_and_reason(self):
        self.post("/api/days/2026-11-28/close")
        path = "/api/days/2026-11-28/reopen"
        for body in ({"reason": "x"}, {"reason": "x", "confirm": False}, {"reason": "x", "confirm": "true"},
                     {"reason": "x", "confirm": 1}, {"confirm": True}, {"reason": "  ", "confirm": True}):
            with self.subTest(body=body):
                r = self.post(path, body)
                self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self.st.day_row("2026-11-28")["state"], "closed")
        self.assertEqual(len(self.st.day_log("2026-11-28")), 1)
        r = self.post(path, {"reason": "забув", "confirm": True})
        self.assertEqual((r.status_code, r.json()["state"]), (200, "reopened"))
        self.assertEqual(self.st.day_log("2026-11-28")[-1]["via"], "http")

    def test_reopen_body_must_be_an_object(self):
        self.post("/api/days/2026-11-28/close")
        self.assertEqual(self.post("/api/days/2026-11-28/reopen", [1, 2]).status_code, 400)

    def test_reopen_of_a_day_that_is_not_closed_is_400(self):
        self.assertEqual(self.post("/api/days/2026-11-27/reopen", {"reason": "x", "confirm": True}).status_code, 400)

    def test_day_get_drift_over_http(self):
        self.post("/api/days/2026-11-28/close")
        self.assertFalse(self.get("/api/days/2026-11-28").json()["drift"])
        self.add(["SMP-2"], "2026-11-28T16:00", "2026-11-28T17:00", "Пізня.")
        j = self.get("/api/days/2026-11-28").json()
        self.assertTrue(j["drift"])
        self.assertEqual(j["diff"]["calendar_sec"], [7200.0, 10800.0])
        self.assertEqual(j["snapshot"]["calendar_sec"], 7200.0)
        self.assertEqual(j["live"]["calendar_sec"], 10800.0)
        self.assertEqual([x["action"] for x in j["log"]], ["close"])

    def test_patch_description_after_close_is_not_drift_and_snapshot_keeps_the_old_text(self):
        wid = self.add(["SMP-3"], "2026-11-28T14:00", "2026-11-28T15:00", "Стара.")
        self.post("/api/days/2026-11-28/close")
        r = self.c.patch(f"/api/works/{wid}?project=sample", headers=self.h, json={"description": "Нова."})
        self.assertEqual(r.status_code, 200)
        j = self.get("/api/days/2026-11-28").json()
        self.assertEqual((j["drift"], j["diff"]), (False, None))
        self.assertEqual([w["description"] for w in j["snapshot"]["works"] if w["id"] == wid], ["Стара."])
        listed = {d["day"]: d for d in self.get("/api/days").json()["days"]}
        self.assertFalse(listed["2026-11-28"]["drift"])

    def test_ticket_reassignment_after_close_shows_drift_with_the_changed_work(self):
        wid = self.add(["SMP-3"], "2026-11-28T14:00", "2026-11-28T15:00", "x")
        self.post("/api/days/2026-11-28/close")
        self.st.update_work(wid, tickets=["SMP-7"])
        j = self.get("/api/days/2026-11-28").json()
        self.assertTrue(j["drift"])
        self.assertEqual(j["diff"]["works_changed"], [wid])
        self.assertEqual(j["snapshot"]["works"][-1]["tickets"], ["SMP-03"])

    def test_manual_hours_patch_alone_after_close_is_not_drift(self):
        wid = self.add(["SMP-3"], "2026-11-28T14:00", "2026-11-28T15:00", "x")
        self.post("/api/days/2026-11-28/close")
        self.assertEqual(self.c.patch(f"/api/works/{wid}?project=sample", headers=self.h, json={"minutes": 30}).status_code, 200)
        j = self.get("/api/days/2026-11-28").json()
        self.assertEqual((j["drift"], j["diff"]), (False, None))

    def test_regenerate_day_standup_needs_confirm_and_needs_no_jira(self):
        sid = self.post("/api/days/2026-11-28/close").json()["standup_id"]
        self.assertEqual(self.post(f"/api/standups/{sid}/regenerate", {}).status_code, 400)
        r = self.post(f"/api/standups/{sid}/regenerate", {"confirm": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("Підсумок дня", r.json()["text"])
        self.assertEqual(self.post("/api/standups/9999/regenerate", {"confirm": True}).status_code, 404)

    def test_regenerate_of_manual_standup_in_project_without_jira_still_refused(self):
        sid = self.st.standup_create("2026-11-30", "ручний")["id"]
        self.assertEqual(self.post(f"/api/standups/{sid}/regenerate", {"confirm": True}).status_code, 400)

    def test_standup_list_marks_the_source_day(self):
        self.post("/api/days/2026-11-28/close")
        rows = self.get("/api/standups").json()["standups"]
        self.assertEqual([(s["source"], s["title"]) for s in rows], [("day", "підсумок дня")])

    def test_days_js_is_served_with_the_token_only(self):
        self.assertEqual(self.c.get("/days.js", headers={}).status_code, 403)
        r = self.c.get("/days.js", headers=self.h)
        self.assertEqual((r.status_code, r.headers["content-type"].split(";")[0]), (200, "text/javascript"))
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_unknown_project_is_404(self):
        self.assertEqual(self.c.get("/api/days?project=nope", headers=self.h).status_code, 404)


class StateBlockTest(HttpEnv):
    def test_block_present_only_with_day_close_and_describes_the_situation(self):
        st = self.get("/api/state").json()
        self.assertEqual(st["day_close"], {"enabled": True, "last_closed": None, "reopened": [], "due": 10, "error": None})
        self.post("/api/days/catchup")
        self.post("/api/days/2026-11-27/reopen", {"reason": "x", "confirm": True})
        st = self.get("/api/state").json()["day_close"]
        self.assertEqual((st["last_closed"], st["reopened"], st["due"]), ("2026-11-29", ["2026-11-27"], 0))
        self.assertNotIn("day_close", self.c.get("/api/state?project=demo", headers=self.h).json())
        self.assertNotIn("day_close", self.c.get("/api/state?project=other", headers=self.h).json())

    def test_error_of_the_closer_is_visible(self):
        self.st.meta_set("day_close_error", "RuntimeError: boom")
        self.assertEqual(self.get("/api/state").json()["day_close"]["error"], "RuntimeError: boom")

    def test_project_in_state_carries_language_precision_and_day_close(self):
        p = self.get("/api/state").json()["project"]
        self.assertEqual((p["language"], p["time_precision"]), ("uk", "microsecond"))
        self.assertEqual(p["day_close"]["from"], "2026-11-20")


class McpTest(HttpEnv):
    def test_project_show_language_sample(self):
        p = self.mcp("project_show", {"project": "sample"})
        self.assertEqual((p["language"], p["time_precision"]), ("uk", "microsecond"))
        self.assertEqual(p["day_close"], {"enabled": True, "from": "2026-11-20", "close_at": "06:00", "standup": True})
        for k in ("language", "time_precision", "day_close"):
            self.assertNotIn(k, self.mcp("project_show", {"project": "demo"}))

    def test_instructions_state_the_new_rules(self):
        r = self.c.post("/mcp", headers=self.hdr_mcp, json={"jsonrpc": "2.0", "id": 5, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
        text = r.text
        for phrase in ("work_stop on EVERY pause", "language", "day_reopen -> work_add -> day_close"):
            self.assertIn(phrase, text)

    def test_day_tools_round_trip(self):
        listing = self.mcp("day_list", {"project": "sample", "date_from": "2026-11-28", "date_to": "2026-11-28"})
        self.assertEqual([(d["day"], d["state"]) for d in listing["days"]], [("2026-11-28", "due")])
        closed = self.mcp("day_close", {"project": "sample", "day": "2026-11-28"})
        self.assertEqual((closed["closed"], closed["state"]), (["2026-11-28"], "closed"))
        got = self.mcp("day_get", {"project": "sample", "day": "2026-11-28"})
        self.assertEqual((got["state"], got["drift"], got["snapshot"]["calendar_sec"]), ("closed", False, 7200.0))
        self.assertEqual(self.mcp("day_reopen", {"project": "sample", "day": "2026-11-28", "reason": "x"})["state"], "reopened")
        self.assertEqual(self.st.day_log("2026-11-28")[-1]["via"], "mcp")

    def test_day_reopen_without_reason_is_an_error(self):
        self.mcp("day_close", {"project": "sample", "day": "2026-11-28"})
        self.assertIn("reason", self.mcp("day_reopen", {"project": "sample", "day": "2026-11-28", "reason": ""}, error=True))

    def test_day_close_without_day_catches_up(self):
        self.assertEqual(len(self.mcp("day_close", {"project": "sample"})["closed"]), 10)

    def test_work_add_into_closed_day_is_an_error_naming_the_steps(self):
        self.mcp("day_close", {"project": "sample", "day": "2026-11-28"})
        msg = self.mcp("work_add", {"project": "sample", "tickets": ["SMP-1"], "description": "x",
                                    "intervals": [{"start": "2026-11-28T18:00", "end": "2026-11-28T19:00"}]}, error=True)
        self.assertIn("day_reopen", msg)
        self.assertIn("2026-11-28", msg)

    def test_work_stop_end_over_mcp(self):
        self.clock.at("2026-11-30T07:00")
        w = self.mcp("work_start", {"project": "sample", "tickets": ["SMP-1"]})["work_id"]
        self.clock.at("2026-11-30T09:00")
        out = self.mcp("work_stop", {"project": "sample", "work_id": w, "description": "Готово.", "end": "2026-11-30T07:45"})
        self.assertEqual(out["stopped_at"], "2026-11-30T07:45:00+01:00")
        self.assertEqual(out["hours"], 0.75)
        bad = self.mcp("work_stop", {"project": "sample", "work_id": w, "end": "2026-11-30T08:00"}, error=True)
        self.assertTrue(bad)


if __name__ == "__main__":
    unittest.main()
