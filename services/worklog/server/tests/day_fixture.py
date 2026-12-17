"""A closed-day snapshot close to the DESIGN §4 example, built with dayclose.compute (real shape, not hand-made)."""
from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

import dayclose
from daytest_env import local
from dayclose import Iv

TZ = ZoneInfo("Europe/Warsaw")


def iv(wid, tickets, start, end, desc="", **kw):
    return Iv(wid, tuple(tickets), local(start), local(end) if end else None, description=desc, **kw)


def snapshot(day: str, ivs: list[Iv], commits=None, titles=None, error=None) -> dict:
    s = dayclose.compute(date.fromisoformat(day), TZ, ivs).to_snapshot()
    s["commits"], s["commits_error"], s["titles"] = commits, error, titles or {}
    return s


def c(sha, at, tickets, subject):
    return {"sha": sha, "at": at, "tickets": tickets, "subject": subject}


def big_day() -> dict:
    ivs = [iv(412, ["SMP-35"], "2026-11-28T09:12", "2026-11-28T13:05",
              "Крок підготовки до стріму: тло SAM, рот і очі з колекції."),
           iv(420, ["SMP-38"], "2026-11-28T11:00", "2026-11-28T13:05", "Повторні спроби показати активний образ."),
           iv(377, ["SMP-38"], "2026-11-28T10:00", "2026-11-28T10:10", "Правлено руками.", override_min=180),
           iv(425, [], "2026-11-28T14:00", "2026-11-28T14:25", "Реєстр оверлею: sample індексується з dev."),
           iv(301, ["SMP-01"], "2026-11-28T15:00", "2026-11-28T15:30", "Оцінка з комітів.", estimate=True),
           iv(430, ["SMP-35"], "2026-11-28T21:30", None, "Довга.")]
    commits = [c("e724d0f7", "22:55", ["SMP-35"], "docs(SMP-35): design.md і tasks.md"),
               c("a1a1a1a1", "20:00", ["SMP-35"], "feat(SMP-35): крок підготовки"),
               c("b2b2b2b2", "20:10", ["SMP-35"], "fix(SMP-35): тло SAM"),
               c("c3c3c3c3", "20:20", ["SMP-35"], "test(SMP-35): тести кроку"),
               c("d4d4d4d4", "20:30", ["SMP-35"], "chore(SMP-35): lint"),
               c("aad08b9e", "18:00", ["SMP-40"], "docs(SMP-40): бриф макета"),
               c("a2a2a2a2", "18:05", ["SMP-40"], "docs(SMP-40): макет"),
               c("a3a3a3a3", "18:10", ["SMP-40"], "docs(SMP-40): ок"),
               c("f5f5f5f5", "19:00", [], "chore: оновлено залежності")]
    return snapshot("2026-11-28", ivs, commits,
                    {"SMP-35": "Генератор: крок «Підготовка до стріму»", "SMP-38": "Повторні спроби"})
