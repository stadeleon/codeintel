"""Закриття днів: оркестрація (DESIGN 29.11.2026, §1, §3, §4, §6). Чисті числа — у dayclose.py, текст — у standup.py.

Закриття D — одна транзакція: читання інтервалів, обчислення, знімок у day_closes і (якщо ввімкнено) стендап `day`.
Коміти (git) читаються ДО транзакції: це повільніше за базу, а збій git не зупиняє закриття — лише `commits: null`.
Інтервалів у базі закриття не змінює й у Jira не пише.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import dayclose
import gitlog
import standup
from projects import Project
from store import Store, from_utc_str

log = logging.getLogger("worklog.closer")


@dataclass(frozen=True)
class GitSource:
    """Де читати git проєкту: каталог .git (змонтовано лише для читання) і гілка, з якої беруться назви задач."""
    git_dir: str
    branch: str | None = None


def git_source_for(project: Project, base: str | None = None, branches: str | None = None) -> GitSource | None:
    """Джерело git за налаштуванням проєкту й середовищем: WORKLOG_GIT_DIR (типово /run/worklog-git, підкаталог —
    id проєкту) і WORKLOG_GIT_BRANCHES (`id=гілка,id=гілка` — із реєстру оверлею, його пише up.sh)."""
    dc = project.day_close
    if dc is None or not dc.git:
        return None
    base = base or os.environ.get("WORKLOG_GIT_DIR", "/run/worklog-git")
    raw = branches if branches is not None else os.environ.get("WORKLOG_GIT_BRANCHES", "")
    mapping = dict(x.split("=", 1) for x in raw.split(",") if "=" in x)
    return GitSource(os.path.join(base, project.id), mapping.get(project.id))


def _ivs(rows: list[dict]) -> list[dayclose.Iv]:
    return [dayclose.Iv(r["work_id"], tuple(json.loads(r["tickets"])), from_utc_str(r["start_utc"]),
                        from_utc_str(r["end_utc"]) if r["end_utc"] else None, bool(r["estimate"]),
                        r["minutes_override"], r["description"] or "") for r in rows]


def day_input(store: Store, d: date) -> list[dayclose.Iv]:
    a, b = dayclose.day_bounds(d, store.tz)
    return _ivs(store.intervals_overlapping(a, b))


def _git_part(store: Store, project: Project, git: GitSource | None, d: date) -> tuple[list | None, str | None, dict]:
    """(коміти | None, причина збою | None, назви задач). Без налаштованого git — (None, None, {})."""
    if git is None:
        return None, None, {}
    a, b = dayclose.day_bounds(d, store.tz)
    commits, error, titles = None, None, {}
    try:
        found = gitlog.commits_in(git.git_dir, a, b, store.keys, store.norm)
        commits = [{"sha": c.sha[:8], "at": c.at_utc.astimezone(store.tz).strftime("%H:%M"),
                    "tickets": list(c.tickets), "subject": c.subject} for c in found]
    except gitlog.GitUnavailable as e:
        error = str(e)
    tpath = project.day_close.titles if project.day_close else None
    if tpath and git.branch and error is None:
        try:
            titles = gitlog.backlog_titles(git.git_dir, git.branch, tpath, store.keys, store.norm)
        except gitlog.GitUnavailable as e:
            error = str(e)
    return commits, error, titles


def _assemble(store: Store, d: date, ivs: list[dayclose.Iv], commits: list | None, error: str | None,
              titles: dict) -> dict:
    """Знімок дня: числа dayclose + коміти й назви задач (лише тих, що трапились у дні)."""
    snap = dayclose.compute(d, store.tz, ivs).to_snapshot()
    snap["commits"], snap["commits_error"] = commits, error
    wanted = {t["key"] for t in snap["tickets"] if t["key"]} | {k for c in commits or [] for k in c["tickets"]}
    snap["titles"] = {k: v for k, v in sorted(titles.items()) if k in wanted}
    return snap


def _has_content(snap: dict) -> bool:
    return snap["calendar_sec"] > 0 or bool(snap.get("commits"))


def close_day(store: Store, project: Project, d: date, git: GitSource | None, via: str) -> dict:
    """Закрити день D (ідемпотентно: закритий повертається без змін). Перевідкритий закривається лише явно
    (via != 'auto'): закривач його не чіпає, поки його правлять."""
    day = d.isoformat()
    row = store.day_row(day)
    if row and (row["state"] == "closed" or via == "auto"):
        return row
    commits, error, titles = _git_part(store, project, git, d)   # поза транзакцією
    with store.tx():
        row = store.day_row(day)
        if row and (row["state"] == "closed" or via == "auto"):   # перевідкритий за цей час — автоматика не чіпає
            return row
        ivs = day_input(store, d)
        snap = _assemble(store, d, ivs, commits, error, titles)
        sid = None
        if project.day_close and project.day_close.standup and _has_content(snap):
            sid = store.standup_put_day(day, (d + timedelta(days=1)).isoformat(), standup.day_text(snap))["id"]
        return store.day_put(day, snap, dayclose.input_hash(d, store.tz, ivs), sid, via)


def _close_moment(project: Project, d: date) -> datetime:
    dc = project.day_close
    assert dc is not None
    return datetime.combine(d + timedelta(days=1), dc.close_at, project.tz)


def due_days(store: Store, project: Project) -> list[date]:
    """Дні від `from` до вчора, для яких настав close_at наступного дня і яких немає в day_closes (ні закритих,
    ні перевідкритих). За зростанням дати."""
    dc = project.day_close
    if dc is None or not dc.enabled:
        return []
    now = store.clock().astimezone(project.tz)
    have = {r["day"] for r in store.day_rows()}
    out, d = [], dc.since
    while d < now.date():
        if d.isoformat() not in have and now >= _close_moment(project, d):
            out.append(d)
        d += timedelta(days=1)
    return out


def catchup(store: Store, project: Project, git: GitSource | None, via: str) -> list[str]:
    """Закрити всі дні, що настала пора закрити (наздоганяння після простою). Кожен день — своя транзакція;
    збій одного дня не зупиняє інших, а першу помилку піднімає наприкінці."""
    closed, first_error = [], None
    for d in due_days(store, project):
        try:
            close_day(store, project, d, git, via)
            closed.append(d.isoformat())
        except Exception as e:  # noqa: BLE001 — день не закрито, наступні пробуємо
            log.warning("day close %s %s failed: %s: %s", project.id, d, type(e).__name__, e)
            first_error = first_error or e
    if first_error is not None:
        raise first_error
    return closed


# ---- перегляд ----
def _state(store: Store, project: Project, d: date, row: dict | None) -> str:
    if row:
        return row["state"]
    return "due" if store.clock() >= _close_moment(project, d) else "pending"


def _drift(store: Store, project: Project, d: date, row: dict) -> tuple[bool, dict | None]:
    """Знімок проти живих даних: (drift, різниця). Різниця — календарний час, тікети й змінені роботи."""
    ivs = day_input(store, d)
    live = dayclose.compute(d, store.tz, ivs).to_snapshot()
    if dayclose.input_hash(d, store.tz, ivs) == row["input_hash"]:
        return False, None
    old = row["snapshot"]
    ot = {t["key"]: t["sec"] for t in old["tickets"]}
    nt = {t["key"]: t["sec"] for t in live["tickets"]}
    diff = {"calendar_sec": [old["calendar_sec"], live["calendar_sec"]],
            "tickets": [{"key": k, "snapshot_sec": ot.get(k, 0), "live_sec": nt.get(k, 0)}
                        for k in sorted(set(ot) | set(nt), key=lambda k: (k is None, k or ""))
                        if ot.get(k, 0) != nt.get(k, 0)],
            "works_changed": sorted(
                w["id"] for w in live["works"]
                if any(o["id"] == w["id"] and (o["description"], o["tickets"]) != (w["description"], w["tickets"])
                       for o in old["works"]))}
    return True, diff


def _entry(store: Store, project: Project, d: date, row: dict | None) -> dict:
    if row:
        snap = row["snapshot"]
        drift, _ = _drift(store, project, d, row)
    else:
        snap = dayclose.compute(d, store.tz, day_input(store, d), store.clock()).to_snapshot()
        drift = False
    flags = snap["flags"]
    loose = {k for c in snap.get("commits") or [] for k in (c["tickets"] or ["інше"])} - {t["key"] for t in snap["tickets"]}
    notes = (len(flags) + (1 if snap.get("commits_error") else 0) + len(loose)
             + sum(1 for w in snap["works"] if w["open_at_midnight"]))
    out = {"day": d.isoformat(), "state": _state(store, project, d, row),
           "calendar_min": round(snap["calendar_sec"] / 60, 2), "tickets_sum_min": round(snap["tickets_sum_sec"] / 60, 2),
           "calendar_sec": snap["calendar_sec"], "tickets_sum_sec": snap["tickets_sum_sec"], "parallel_sec": snap["parallel_sec"],
           "closed_at": row["closed_at"] if row else None, "standup_id": row["standup_id"] if row else None,
           "drift": drift, "parallel_min": round(snap["parallel_sec"] / 60, 2), "notes": notes,
           "estimate": any(f["kind"] == "estimate" for f in flags)}
    if row is None:
        out["live"] = True   # числа — з поточних даних, день ще не закрито
    return out


def list_days(store: Store, project: Project, date_from: date | None = None, date_to: date | None = None) -> list[dict]:
    """Дні від `from` проєкту до сьогодні (за поясом проєкту), нові — першими."""
    dc = project.day_close
    assert dc is not None
    today = store.clock().astimezone(project.tz).date()
    a, b = max(date_from or dc.since, dc.since), min(date_to or today, today)
    rows = {r["day"]: r for r in store.day_rows()}
    out, d = [], a
    while d <= b:
        out.append(_entry(store, project, d, rows.get(d.isoformat())))
        d += timedelta(days=1)
    return out[::-1]


def get_day(store: Store, project: Project, d: date) -> dict:
    dc = project.day_close
    assert dc is not None
    if d < dc.since:
        raise ValueError(f"день {d} раніше за початок закриття ({dc.since})")
    row = store.day_row(d.isoformat())
    live = dayclose.compute(d, store.tz, day_input(store, d), store.clock()).to_snapshot()
    drift, diff = _drift(store, project, d, row) if row else (False, None)
    return {"day": d.isoformat(), "state": _state(store, project, d, row),
            "snapshot": row["snapshot"] if row else None, "previous": row["previous"] if row else None,
            "live": live, "drift": drift, "diff": diff, "standup_id": row["standup_id"] if row else None,
            "closed_at": row["closed_at"] if row else None, "reopened_at": row["reopened_at"] if row else None,
            "log": store.day_log(d.isoformat())}


def manual_close_check(store: Store, project: Project, d: date) -> None:
    """Явне закриття: лише минулий день і не раніше `from` (сьогоднішній і майбутній ще не скінчились)."""
    dc = project.day_close
    assert dc is not None
    today = store.clock().astimezone(project.tz).date()
    if d >= today:
        raise ValueError(f"день {d} ще не скінчився — закрити можна лише минулий день")
    if d < dc.since:
        raise ValueError(f"день {d} раніше за початок закриття ({dc.since})")


def regenerate_day_standup(store: Store, project: Project, d: date) -> dict:
    """Текст стендапу зі знімка закритого дня (без Jira); правлений вручну перезаписується лише тут — явно."""
    row = store.day_row(d.isoformat())
    if row is None or row["state"] != "closed":
        raise ValueError(f"день {d} не закрито — стендап будується зі знімка закритого дня")
    snap = row["snapshot"]
    if not _has_content(snap):
        raise ValueError(f"день {d} порожній — стендапу немає")
    return store.standup_put_day_force(d.isoformat(), (d + timedelta(days=1)).isoformat(), standup.day_text(snap))

