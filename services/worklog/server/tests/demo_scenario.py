"""Deterministic Demo scenario shared by the golden recorder and the regression test (DC-0 / DC-9).

The scenario touches only APIs that exist on the unchanged code (commit 0b5c083) and returns a dict
name -> JSON-serialisable response.  A fixed, mutable clock with non-zero microseconds is used so that the
"seconds are dropped for second-precision projects" behaviour is part of the golden data.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import date, datetime, timezone

from starlette.testclient import TestClient

import app as appmod
import projects as projmod
from fakejira import EMAIL, TOKEN, FakeJira
from jira import JiraClient
from store import Db

PROXY_TOKEN = "proxy-token-for-tests"
HOST = "http://worklog.codeintel.localhost"
WD = {"start": "09:00", "end": "18:00", "lunch_start": "13:00", "lunch_end": "14:00"}
BASE_CFG = {"default": "demo", "projects": {
    "demo": {"timezone": "Europe/Warsaw", "workday": WD, "norm_hours": 8,
                "workdays": ["mon", "tue", "wed", "thu", "fri"], "jira": {"keys": ["DEMO"], "secrets": "c.env"},
                "since": "2026-11-13", "writes_enabled": True},
    "other": {"timezone": "Europe/Kyiv", "workday": {"start": "10:00", "end": "19:00", "lunch_start": "14:00",
                                                      "lunch_end": "15:00"},
              "norm_hours": 6, "workdays": ["mon", "tue", "wed", "thu", "fri", "sat"],
              "jira": {"keys": ["OPS"], "secrets": "o.env"}, "since": "2026-11-13"}}}


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _normalise(v):
    """Replace volatile values (schedule ids) so that two runs of the scenario are comparable."""
    if isinstance(v, dict):
        return {k: _normalise(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_normalise(x) for x in v]
    if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{12,64}", v):
        return "<hex>"
    return v


def run(extra_projects: dict | None = None) -> dict:
    """Run the scenario; `extra_projects` adds projects to the hub (they must not change Demo answers)."""
    cfg = json.loads(json.dumps(BASE_CFG))
    if extra_projects:
        cfg["projects"].update(extra_projects)
    out: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        clock = Clock(datetime(2026, 11, 17, 12, 0, 0, 654321, tzinfo=timezone.utc))
        fake, fake2 = FakeJira(), FakeJira()
        db = Db(os.path.join(tmp, "w.db"), clock=clock)
        ps, default = projmod.parse(cfg)
        urls = {"demo": fake.url, "other": fake2.url}
        hub = appmod.Hub(db, ps, default,
                         lambda p: (lambda: JiraClient(urls.get(p.id, fake2.url), EMAIL, TOKEN,
                                                       allow_write=p.writes_enabled, keys=p.keys, tz=p.tz)),
                         today=lambda p: date(2026, 11, 17))
        c = TestClient(appmod.create_app(hub, PROXY_TOKEN), base_url=HOST)
        c.__enter__()
        h = {"X-Codeintel-Token": PROXY_TOKEN}
        try:
            def mcp(name, args):
                r = c.post("/mcp", headers=dict(h, Accept="application/json, text/event-stream"), json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
                assert r.status_code == 200, r.text
                res = r.json()["result"]
                assert not res.get("isError"), res
                return json.loads(res["content"][0]["text"])

            def init():
                c.post("/mcp", headers=dict(h, Accept="application/json, text/event-stream"), json={
                    "jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
                        "protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "t", "version": "1"}}})
            init()
            out["project_show"] = mcp("project_show", {"project": "demo"})
            out["project_list"] = mcp("project_list", {})
            out["http_projects"] = c.get("/api/projects", headers=h).json()

            w1 = mcp("work_add", {"tickets": ["DEMO-1"], "description": "First thing.", "project": "demo",
                                  "intervals": [{"start": "2026-11-16T09:00", "end": "2026-11-16T11:30"},
                                                {"start": "2026-11-16T15:00:30", "end": "2026-11-16T16:00"}]})
            w2 = mcp("work_add", {"tickets": ["DEMO-2", "DEMO-3"], "description": "Batch release.",
                                  "project": "demo",
                                  "intervals": [{"start": "2026-11-16T23:30", "end": "2026-11-17T00:45"}]})
            w3 = mcp("work_add", {"tickets": ["DEMO-1"], "description": "Overlaps the first one.",
                                  "project": "demo",
                                  "intervals": [{"start": "2026-11-16T10:00", "end": "2026-11-16T12:00"}]})
            out["work_add_1"], out["work_add_2"], out["work_add_3"] = w1, w2, w3
            started = mcp("work_start", {"tickets": ["demo-4"], "description": "Live.", "project": "demo"})
            clock.now = datetime(2026, 11, 17, 12, 20, 15, 111111, tzinfo=timezone.utc)
            out["work_start"] = started
            out["work_stop"] = mcp("work_stop", {"work_id": started["work_id"], "description": "Live done.",
                                                 "project": "demo"})
            out["work_add_past"] = mcp("work_add", {"tickets": ["DEMO-5"], "description": "Last week.",
                                                    "project": "demo",
                                                    "intervals": [{"start": "2026-11-13T09:00",
                                                                   "end": "2026-11-13T10:00"}]})
            sv = c.post("/mcp", headers=dict(h, Accept="application/json, text/event-stream"), json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "standup_save", "arguments": {"project": "demo", "text": "Done: x.",
                                                          "standup_date": "2026-11-17"}}})
            assert sv.status_code == 200, sv.text

            out["work_list"] = mcp("work_list", {"project": "demo"})
            out["work_list_filtered"] = mcp("work_list", {"project": "demo", "ticket": "DEMO-1",
                                                          "date_from": "2026-11-16", "date_to": "2026-11-16"})
            out["buffer_summary"] = mcp("buffer_summary", {"project": "demo"})
            ids = [w1["work_id"], w2["work_id"], w3["work_id"]]
            for mode, extra in (("add", {}), ("fit", {"x_hours": 5}),
                                ("spread", {"date_to": "2026-11-20"})):
                out[f"log_preview_{mode}"] = _normalise(mcp("log_preview", dict(
                    {"row_ids": ids, "date_from": "2026-11-18", "mode": mode, "project": "demo"}, **extra)))
            state = c.get("/api/state", headers=h).json()
            state.pop("last_sync", None)
            out["api_state"] = state
            out["standup_list"] = mcp("standup_list", {"project": "demo"})
            out["http_defaults"] = c.get("/api/defaults?project=demo", headers=h).json()
            out["http_standups"] = c.get("/api/standups", headers=h).json()
            out["http_patch_work"] = c.patch(f"/api/works/{w1['work_id']}", headers=h,
                                             json={"minutes": 200, "description": "First, edited."}).json()
            out["state_after_patch"] = {k: v for k, v in c.get("/api/state", headers=h).json().items()
                                        if k != "last_sync"}
        finally:
            c.__exit__(None, None, None)
            fake.close()
            fake2.close()
            db.close()
    return json.loads(json.dumps(out, sort_keys=True))
