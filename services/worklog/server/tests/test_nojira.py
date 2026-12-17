"""Проєкт без Jira (projects.yaml без блоку jira): облік робіт працює, а мережі немає зовсім.

Мережа заборонена двічі: фабрика клієнта Jira, передана в Hub, рахує виклики (має бути 0 для
проєкту без Jira), а socket.connect / create_connection на час кожного тесту кидають помилку —
будь-яка спроба вийти в мережу провалює тест, навіть повз JiraClient.
"""
import json
import os
import socket
import tempfile
import unittest
from datetime import date, datetime, timezone
from unittest import mock

from starlette.testclient import TestClient

import app as appmod
import projects as projmod
import seed as seedmod
from store import Db

PROXY_TOKEN = "proxy-token-for-tests"
HOST = "http://worklog.codeintel.localhost"
WD = {"start": "09:00", "end": "18:00", "lunch_start": "13:00", "lunch_end": "14:00"}
CFG = {"default": "demo", "projects": {
    "demo": {"timezone": "Europe/Warsaw", "workday": WD, "norm_hours": 8,
                "workdays": ["mon", "tue", "wed", "thu", "fri"], "jira": {"keys": ["DEMO"], "secrets": "c.env"},
                "since": "2026-11-13", "writes_enabled": True},
    "sample": {"title": "Sample", "timezone": "Europe/Warsaw", "workday": WD, "norm_hours": 8,
                 "workdays": ["mon", "tue", "wed", "thu", "fri"], "keys": ["SMP"], "ticket_digits": 2,
                 "since": "2026-11-20"}}}


class NoNetwork(AssertionError):
    pass


def _deny(*a, **kw):
    raise NoNetwork(f"спроба мережевого зʼєднання: {a!r}")


class NoJiraTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Db(os.path.join(self.tmp.name, "w.db"), clock=lambda: datetime(2026, 11, 21, 12, tzinfo=timezone.utc))
        ps, default = projmod.parse(CFG)
        self.factory_calls = []

        def factory(p):  # фабрика «з мережею»: для проєкту без Jira Hub не має її викликати взагалі
            self.factory_calls.append(p.id)
            return _deny
        self.hub = appmod.Hub(self.db, ps, default, factory, today=lambda p: date(2026, 11, 21))
        self.svc = self.hub.get("sample")
        self.c = TestClient(appmod.create_app(self.hub, PROXY_TOKEN), base_url=HOST)
        self.c.__enter__()
        self.h = {"X-Codeintel-Token": PROXY_TOKEN}
        # мережа заборонена до кінця тесту (TestClient працює в процесі, сокетів не відкриває)
        for target in ("socket.socket.connect", "socket.socket.connect_ex", "socket.create_connection"):
            p = mock.patch(target, _deny)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.c.__exit__(None, None, None)
        self.db.close()
        self.tmp.cleanup()

    def mcp(self, name, args, error=False):
        hdr = dict(self.h, Accept="application/json, text/event-stream")
        r = self.c.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                   "params": {"name": name, "arguments": args}})
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()["result"]
        self.assertEqual(bool(res.get("isError")), error, res)
        return res["content"][0]["text"] if error else json.loads(res["content"][0]["text"])

    def test_socket_guard_works(self):
        with self.assertRaises(NoNetwork):
            socket.create_connection(("example.com", 443))

    def test_factory_never_built_for_project_without_jira(self):
        self.assertEqual(self.factory_calls, ["demo"])
        self.assertFalse(self.svc.project.has_jira)
        self.assertFalse(self.svc.writes_enabled)

    def test_work_tools_and_table(self):
        r = self.mcp("work_add", {"tickets": ["SMP-1"], "intervals": [{"start": "2026-11-20T23:54",
                                                                       "end": "2026-11-21T00:13"}],
                                  "description": "Port of the prototype.", "project": "sample"})
        self.assertEqual(r["hours"], round(19 / 60, 2))
        wid = self.mcp("work_start", {"tickets": ["smp-01"], "project": "sample"})["work_id"]
        self.mcp("work_stop", {"work_id": wid, "description": "More.", "project": "sample"})
        rows = self.mcp("work_list", {"ticket": "SMP-01", "project": "sample"})["rows"]
        self.assertEqual([x["tickets"] for x in rows], [["SMP-01"], ["SMP-01"]])
        self.assertIn("buffer_hours", self.mcp("buffer_summary", {"project": "sample"}))
        # чужий ключ відхиляється, ключ demo — теж
        self.assertIn("SMP", self.mcp("work_start", {"tickets": ["DEMO-1"], "project": "sample"}, error=True))
        st = self.c.get("/api/state?project=sample", headers=self.h).json()
        self.assertEqual((st["project"]["jira"], st["project"]["keys"], st["project"]["jira_keys"],
                          st["writes_enabled"], st["last_sync"]), (False, ["SMP"], [], False, None))
        self.assertEqual(len(st["rows"]), 2)
        # правка годин і опису — як у будь-якого проєкту
        self.assertEqual(self.c.patch(f"/api/works/{wid}?project=sample", headers=self.h,
                                      json={"minutes": 30, "description": "Edited."}).status_code, 200)
        lst = self.c.get("/api/projects", headers=self.h).json()["projects"]
        self.assertEqual({p["id"]: p["jira"] for p in lst}, {"demo": True, "sample": False})

    def test_sync_preview_commit_refused_without_network(self):
        wid = self.svc.work_add(["SMP-1"], [{"start": "2026-11-20T23:54", "end": "2026-11-21T00:13"}], "Port.")["work_id"]
        r = self.c.post("/api/sync?project=sample", headers=self.h)
        self.assertEqual(r.status_code, 409)
        self.assertIn("не налаштовано", r.json()["error"])
        self.assertIsNone(self.svc.store.meta_get("last_sync_error"))  # це не збій Jira
        p = self.c.post("/api/preview?project=sample", headers=self.h,
                        json={"row_ids": [wid], "date_from": "2026-11-21", "mode": "add"}).json()
        self.assertIsNone(p["schedule_id"])
        self.assertIn("не налаштовано", p["errors"][0])
        r = self.c.post("/api/commit?project=sample", headers=self.h, json={"schedule_id": "x"})
        self.assertEqual(r.status_code, 409)
        self.assertIn("не налаштовано", r.json()["error"])
        r = self.c.post("/api/mark_logged?project=sample", headers=self.h, json={"work_id": wid, "worklog_ids": ["1"]})
        self.assertEqual(r.status_code, 409)
        # те саме через MCP
        p = self.mcp("log_preview", {"row_ids": [wid], "date_from": "2026-11-21", "project": "sample"})
        self.assertIn("не налаштовано", p["errors"][0])
        self.assertIn("не налаштовано", self.mcp("log_commit", {"schedule_id": "x", "project": "sample"})["error"])
        self.assertIn("не налаштовано", self.mcp("work_mark_logged", {"work_id": wid, "worklog_ids": ["1"],
                                                                      "project": "sample"}, error=True))
        # рядок лишився як був
        self.assertEqual(self.svc.work_list()["rows"][0]["hours"], round(19 / 60, 2))

    def test_standups_manual_only(self):
        s = self.svc.standup_save("Зроблено: SMP-01.", standup_date="2026-11-21")
        self.assertEqual(self.c.get("/api/standups?project=sample", headers=self.h).json()["standups"][0]["id"], s["id"])
        with self.assertRaises(ValueError):  # регенерувати можна лише чернетку з Jira — її тут не буває
            self.svc.standup_regenerate(s["id"], True)

    def test_periodic_sync_skips_project_without_jira(self):
        synced = []
        for svc in self.hub.services.values():
            svc.sync = (lambda pid=svc.project.id: synced.append(pid) or {"worklogs": 0, "new_rows": 0})

        class Stop(Exception):
            pass
        with mock.patch.object(appmod, "find_secret", lambda name, dirs: f"/x/{name}"), \
                mock.patch.object(appmod._time, "sleep", mock.Mock(side_effect=Stop)):
            with self.assertRaises(Stop):
                appmod._periodic(self.hub, 10, ["/x"])
        self.assertEqual(synced, ["demo"])

    def test_production_client_factory_refuses_without_files(self):
        make = appmod.client_factory_for(["/nonexistent"])(self.svc.project)
        with self.assertRaises(appmod.JiraNotConfigured):
            make()

    def test_seed_without_tickets_and_hours(self):
        d = os.path.join(self.tmp.name, "seed")
        os.mkdir(d)
        with open(os.path.join(d, "buffer.tsv"), "w", encoding="utf-8") as f:
            f.write("# tickets\tstart\tend\thours\tdescription\n"
                    "\t2026-11-20T22:18\t2026-11-20T23:05\t\tProject harness.\n"
                    "SMP-1\t2026-11-20T23:54\t2026-11-21T00:13\t\tPort.\n")
        self.assertEqual(seedmod.load_if_empty(self.svc.store, d), {"buffer": 2, "logged": 0})
        rows = {r["description"]: r for r in self.svc.work_list()["rows"]}
        self.assertEqual((rows["Project harness."]["tickets"], rows["Project harness."]["hours"]), ([], round(47 / 60, 2)))
        self.assertEqual((rows["Port."]["tickets"], rows["Port."]["done_from"][:10]), (["SMP-01"], "2026-11-20"))
        self.assertEqual(seedmod.load_if_empty(self.svc.store, d), {"buffer": 0, "logged": 0})  # один раз


if __name__ == "__main__":
    unittest.main()
