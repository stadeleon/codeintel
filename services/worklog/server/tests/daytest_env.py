"""Shared harness for day-close tests: a hub with Demo (default) and an sample-like project with day_close,
a mutable clock in the project's local time, no network, no real sleeps."""
from __future__ import annotations

import copy
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import app as appmod
import closer
import projects as projmod
from demo_scenario import BASE_CFG, WD
from store import Db

TZ = ZoneInfo("Europe/Warsaw")
UTC = timezone.utc
SAMPLE = {"title": "Sample", "timezone": "Europe/Warsaw", "workday": WD, "norm_hours": 8,
            "workdays": ["mon", "tue", "wed", "thu", "fri"], "keys": ["SMP"], "ticket_digits": 2,
            "since": "2026-11-20", "language": "uk", "time_precision": "microsecond",
            "day_close": {"enabled": True, "from": "2026-11-20", "close_at": "06:00", "standup": True}}


def local(s: str) -> datetime:
    """'2026-11-28T21:30[:SS[.ffffff]]' (Warsaw) -> aware UTC."""
    return datetime.fromisoformat(s).replace(tzinfo=TZ).astimezone(UTC)


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def at(self, s: str) -> None:
        self.now = local(s)


def no_jira(_p):
    def make():
        raise AssertionError("Jira must not be used by day-close tests")
    return make


class DayEnv(unittest.TestCase):
    """sample: day_close from 2026-11-20 at 06:00, standups on, microsecond precision. `now` = 2026-11-30 08:00."""
    NOW = "2026-11-30T08:00"
    SMP = SAMPLE
    GIT = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock(local(self.NOW))
        self.db = Db(os.path.join(self.tmp.name, "w.db"), clock=self.clock)
        self.addCleanup(self.db.close)
        cfg = copy.deepcopy(BASE_CFG)
        cfg["projects"]["sample"] = copy.deepcopy(self.SMP)
        ps, default = projmod.parse(cfg)
        self.hub = appmod.Hub(self.db, ps, default, no_jira, today=lambda p: self.clock().astimezone(p.tz).date())
        self.svc = self.hub.get("sample")
        self.svc.git = self.GIT
        self.st = self.svc.store
        self.project = ps["sample"]
        self.demo = self.hub.get("demo")

    # -- data helpers
    def add(self, tickets, start, end, desc="Робота.", **kw):
        return self.st.work_add(tickets, [(start, end)], desc, **kw)

    def rows(self, sql, *args):
        return [tuple(r) for r in self.db.q(sql, args)]

    def snap(self, day):
        return self.st.day_row(day)["snapshot"]

    def close(self, day, via="mcp"):
        return closer.close_day(self.st, self.project, date.fromisoformat(day), self.svc.git, via)
