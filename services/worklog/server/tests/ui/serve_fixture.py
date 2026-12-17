"""UI fixture server: the real app on a temporary database with a fixed clock (2026-11-30 03:00 Warsaw).

Days: 20-21 estimates, 22 empty, 23-26 and 28 closed, 25 reopened, 27 due (missed), 29 pending, 28 has drift and an
open record straddling midnight; the closer error banner is on.  Run inside the worklog image:
    python tests/ui/serve_fixture.py   (listens on 0.0.0.0:8813, token "uitoken")
"""
import copy
import os
import sys
import tempfile
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import app as appmod  # noqa: E402
import closer  # noqa: E402
import projects as projmod  # noqa: E402
from demo_scenario import BASE_CFG  # noqa: E402
from daytest_env import SAMPLE, Clock, local, no_jira  # noqa: E402
from store import Db  # noqa: E402

TZ = ZoneInfo("Europe/Warsaw")


def build():
    tmp = tempfile.mkdtemp()
    clock = Clock(local("2026-11-30T03:00"))
    db = Db(os.path.join(tmp, "w.db"), clock=clock)
    cfg = copy.deepcopy(BASE_CFG)
    del cfg["projects"]["other"]
    cfg["projects"]["sample"] = copy.deepcopy(SAMPLE)
    ps, default = projmod.parse(cfg)
    hub = appmod.Hub(db, ps, default, no_jira, today=lambda p: clock().astimezone(p.tz).date())
    hub.get("demo").store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T11:30")], "Demo work.")
    svc, st, project = hub.get("sample"), hub.get("sample").store, ps["sample"]
    add = lambda t, a, b, d, **kw: st.work_add(t, [(a, b)], d, **kw)  # noqa: E731
    add(["SMP-1"], "2026-11-20T18:20", "2026-11-20T22:00", "Перенесення прототипу.", estimate=True)
    add(["SMP-1"], "2026-11-21T10:00", "2026-11-21T16:00", "Прототип у Vite.", estimate=True)
    add(["SMP-2"], "2026-11-23T10:00", "2026-11-23T14:30", "Контракти протоколу.")
    add(["SMP-2"], "2026-11-24T09:00", "2026-11-24T14:45", "Сервер сесій.")
    add(["SMP-3"], "2026-11-24T10:00", "2026-11-24T11:20", "Токени.")
    add(["SMP-3"], "2026-11-25T09:00", "2026-11-25T17:10", "Межі контекстів.")
    add(["SMP-4"], "2026-11-25T10:00", "2026-11-25T11:35", "Спрайти.")
    add(["SMP-4"], "2026-11-26T09:00", "2026-11-26T15:20", "Генератор образів.")
    add(["SMP-5"], "2026-11-27T09:00", "2026-11-27T18:05", "Адмінка.")
    add(["SMP-6"], "2026-11-27T10:00", "2026-11-27T12:25", "Вхід.")
    add(["SMP-38"], "2026-11-28T09:12", "2026-11-28T11:17", "Повторні спроби показати активний образ.")
    add(["SMP-40"], "2026-11-28T10:30", "2026-11-28T12:16", "Очі за камерою.")
    add(["SMP-40"], "2026-11-28T22:30", "2026-11-28T22:56", "design.md і tasks.md.")
    add(["SMP-36"], "2026-11-28T15:15", "2026-11-28T16:40", "Межі контекстів у тестах архітектури.")
    wid = add([], "2026-11-28T14:05", "2026-11-28T14:30", "Реєстр оверлею: sample індексується з dev.")
    add(["SMP-35"], "2026-11-28T14:05", "2026-11-28T15:57", "Крок підготовки до стріму.")
    add(["SMP-41"], "2026-11-28T12:30", "2026-11-28T12:40", "Години правлено руками.", minutes=180)
    clock.at("2026-11-28T21:59")
    svc.work_start(["SMP-35"], "Довгий запис, не зупинений опівночі.")
    add(["SMP-40"], "2026-11-29T09:40", "2026-11-29T11:05", "Бриф макета.")
    clock.at("2026-11-30T03:00")
    for d in (20, 21, 22, 23, 24, 25, 26, 28):
        closer.close_day(st, project, date(2026, 11, d), None, "auto")
    svc.day_reopen("2026-11-25", "пропущений запис за ніч на 25.11")
    st.update_work(wid, tickets=["SMP-36"])      # drift on the closed 28th
    st.meta_set("day_close_error", "database is locked")
    return hub


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(appmod.create_app(build(), "uitoken"), host="0.0.0.0", port=8813, log_level="warning")
