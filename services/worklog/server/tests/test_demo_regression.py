"""DC-9: Demo answers are identical to the golden responses recorded on the unchanged code (0b5c083), and
the day-close tools and routes refuse for Demo (HTTP 409 / MCP isError) without writing anything.

Golden file: testdata/demo-golden/demo-golden.json, produced by record_demo_golden.py on 0b5c083.
"""
import json
import os
import unittest
from datetime import date, datetime, timezone

from starlette.testclient import TestClient

import app as appmod
import demo_scenario as sc
import projects as projmod
from fakejira import EMAIL, TOKEN, FakeJira
from jira import JiraClient
from store import Db

GOLDEN = os.path.join(os.path.dirname(__file__), "testdata", "demo-golden", "demo-golden.json")
SAMPLE = {"title": "Sample", "timezone": "Europe/Warsaw", "workday": sc.WD, "norm_hours": 8,
            "workdays": ["mon", "tue", "wed", "thu", "fri"], "keys": ["SMP"], "ticket_digits": 2,
            "since": "2026-11-20", "language": "uk", "time_precision": "microsecond",
            "day_close": {"enabled": True, "from": "2026-11-20", "close_at": "06:00", "standup": True}}
GROUPS_DEPENDING_ON_PROJECT_LIST = ("project_list", "http_projects")


def golden() -> dict:
    with open(GOLDEN, encoding="utf-8") as f:
        return json.load(f)


class DemoGoldenTest(unittest.TestCase):
    def test_all_responses_identical_to_golden(self):
        got, want = sc.run(), golden()
        self.assertEqual(sorted(got), sorted(want))
        for name in want:
            with self.subTest(response=name):
                self.assertEqual(got[name], want[name])

    def test_demo_unchanged_when_another_project_closes_days(self):
        got, want = sc.run({"sample": SAMPLE}), golden()
        for name in want:
            if name in GROUPS_DEPENDING_ON_PROJECT_LIST:
                continue
            with self.subTest(response=name):
                self.assertEqual(got[name], want[name])

    def test_golden_covers_the_required_answers(self):
        names = set(golden())
        for need in ("project_show", "project_list", "api_state", "work_list", "buffer_summary",
                     "log_preview_add", "log_preview_fit", "log_preview_spread", "work_add_past", "work_start",
                     "work_stop", "standup_list"):
            self.assertIn(need, names)

    def test_demo_public_has_no_new_keys(self):
        pub = golden()["project_show"]
        for k in ("language", "time_precision", "day_close"):
            self.assertNotIn(k, pub)


class DemoRefusesDaysTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeJira()
        self.now = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
        self.db = Db(os.path.join(self.tmp.name, "w.db"), clock=lambda: self.now)
        cfg = json.loads(json.dumps(sc.BASE_CFG))
        cfg["projects"]["sample"] = SAMPLE
        ps, default = projmod.parse(cfg)
        self.hub = appmod.Hub(self.db, ps, default,
                              lambda p: (lambda: JiraClient(self.fake.url, EMAIL, TOKEN, allow_write=p.writes_enabled,
                                                            keys=p.keys, tz=p.tz)),
                              today=lambda p: date(2026, 11, 29))
        self.svc = self.hub.get("demo")
        self.svc.work_add(["DEMO-1"], [{"start": "2026-11-22T10:00", "end": "2026-11-22T12:00"}], "Past work.")
        self.c = TestClient(appmod.create_app(self.hub, sc.PROXY_TOKEN), base_url=sc.HOST)
        self.c.__enter__()
        self.h = {"X-Codeintel-Token": sc.PROXY_TOKEN, "Origin": sc.HOST}

    def tearDown(self):
        self.c.__exit__(None, None, None)
        self.fake.close()
        self.db.close()
        self.tmp.cleanup()

    def tables(self):
        return {t: [tuple(r) for r in self.db.q(f"SELECT * FROM {t} ORDER BY 1")]
                for t in ("day_closes", "day_close_log", "standups", "intervals", "works")} | {"meta_error": self.db.meta_get("day_close_error")}

    def mcp(self, name, args):
        hdr = dict(self.h, Accept="application/json, text/event-stream")
        r = self.c.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                   "params": {"name": name, "arguments": args}})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["result"]

    def test_mcp_day_tools_refuse_and_write_nothing(self):
        before = self.tables()
        for name, args in (("day_list", {}), ("day_get", {"day": "2026-11-22"}), ("day_close", {}),
                           ("day_close", {"day": "2026-11-22"}),
                           ("day_reopen", {"day": "2026-11-22", "reason": "x"})):
            with self.subTest(tool=name, args=args):
                res = self.mcp(name, dict(args, project="demo"))
                self.assertTrue(res.get("isError"), res)
                text = res["content"][0]["text"]
                self.assertIn("demo", text)
                self.assertIn("day_close", text)
        self.assertEqual(self.tables(), before)

    def test_http_day_routes_answer_409_and_write_nothing(self):
        before = self.tables()
        calls = [("get", "/api/days?project=demo", None), ("get", "/api/days/2026-11-22?project=demo", None),
                 ("post", "/api/days/2026-11-22/close?project=demo", None),
                 ("post", "/api/days/catchup?project=demo", None),
                 ("post", "/api/days/2026-11-22/reopen?project=demo", {"reason": "x", "confirm": True})]
        for method, path, body in calls:
            with self.subTest(path=path):
                r = getattr(self.c, method)(path, headers=self.h, **({"json": body} if body is not None else {}))
                self.assertEqual(r.status_code, 409, r.text)
                self.assertIn("day_close", r.json()["error"])
        self.assertEqual(self.tables(), before)

    def test_ten_closer_ticks_write_nothing_for_demo(self):
        before = self.tables()
        for _ in range(10):
            self.assertEqual(self.svc.day_tick(), [])
        self.assertEqual(self.tables(), before)
        self.assertEqual(self.db.q("SELECT count(*) FROM day_closes")[0][0], 0)

    def test_demo_state_has_no_day_close_block(self):
        st = self.c.get("/api/state?project=demo", headers=self.h).json()
        self.assertNotIn("day_close", st)

    def test_work_add_into_any_past_day_accepted_for_demo(self):
        # the closed-day refusal is switched on by day_close only
        self.db.db.execute("INSERT INTO day_closes(project, day, state, algo, input_hash, snapshot, closed_at)"
                        " VALUES('demo','2026-11-23','closed',1,'x','{}','2026-11-24T06:00:00Z')")
        r = self.svc.work_add(["DEMO-1"], [{"start": "2026-11-23T10:00", "end": "2026-11-23T11:00"}], "Later.")
        self.assertIn("work_id", r)


if __name__ == "__main__":
    unittest.main()
