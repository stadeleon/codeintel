"""codeintel-worklog: облік робіт — MCP (Streamable HTTP /mcp), сторінка й JSON-API на одному порту.

Доступ: заголовок X-Codeintel-Token або cookie codeintel_token (вхід — /login?token=…); перевіряє
і dev-proxy, і сам сервіс. POST/PATCH з чужим Origin — 403.
"""
from __future__ import annotations

import functools
import hmac
import inspect
import math
import logging
import os
import threading
import time as _time
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any, Callable

import anyio
import yaml
from mcp import MCPError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

import closer
import commit as commitmod
import standup
import ledger
import seed as seedmod
from jira import JiraClient, JiraError, load_env_file
from projects import Project
from projects import load as load_projects
from scheduler import (Existing, RowIn, Window, default_tickets, fit_minutes, next_free_day, round_q, row_label, schedule,
                       working_days)
from store import Db, Store, from_utc_str, parse_dt, to_utc_str

log = logging.getLogger("worklog")
HERE = os.path.dirname(os.path.abspath(__file__))
COOKIE = "codeintel_token"
PROJECT_COOKIE = "worklog_project"
LOGGABLE = ("буфер", "частково")


class BadRequest(ValueError):
    """Невалідна форма запиту (HTTP 400)."""


class JiraNotConfigured(RuntimeError):
    """Проєкт без блоку jira: жодного звернення до мережі, чесна відмова (HTTP 409, помилка MCP).
    Не підклас JiraError — щоб її не сплутали зі збоєм Jira (502) і не записали в last_sync_error."""

    def __init__(self, project: Project):
        super().__init__(f"Jira для проєкту {project.id} не налаштовано (у projects.yaml немає блоку jira) — "
                         "тут лише облік робіт")


class DayCloseOff(RuntimeError):
    """Для проєкту не ввімкнено закриття днів (projects.yaml: day_close): відмова, нічого не пишеться (HTTP 409)."""

    def __init__(self, project: Project):
        super().__init__(f"закриття днів для проєкту {project.id} вимкнено (projects.yaml: day_close)")


def no_jira_factory(project: Project) -> Callable[[], JiraClient]:
    """Фабрика клієнта для проєкту без Jira: клієнта не створює ніколи, лише відмовляє."""
    def make() -> JiraClient:
        raise JiraNotConfigured(project)
    return make


def _labeler(rows: dict[int, dict]) -> Callable[[int], str]:
    """Row id -> readable label for messages (tickets, short description, #id); unknown row -> "#id"."""
    def lab(i: int) -> str:
        r = rows.get(i)
        return row_label(i, r["tickets"], r["description"]) if r else f"#{i}"
    return lab


def _h(minutes: int) -> float:
    return round(minutes / 60, 2)


def _parse_time(s: str) -> time:
    return datetime.strptime(s.strip(), "%H:%M").time()


class Service:
    """Усе про один проєкт: його сховище, його Jira, його час логування."""

    def __init__(self, store: Store, client_factory: Callable[[], JiraClient], project: Project,
                 today: Callable[[], date] | None = None, git: closer.GitSource | None = None):
        self.store = store
        self.git = git
        self.client_factory = client_factory
        self.project = project
        self.since = project.since
        self.today = today or (lambda: datetime.now(project.tz).date())
        self.writes_enabled = project.writes_enabled
        self.jira_lock = threading.Lock()

    # ---- читання ----
    def state(self) -> dict:
        st = ledger.build_state(self.store)
        st.update({"last_sync": self.store.meta_get("last_sync"),
                   "last_sync_error": self.store.meta_get("last_sync_error") or None,
                   "writes_enabled": self.writes_enabled, "since": self.since.isoformat(),
                   "today": self.today().isoformat(), "project": self.project.public(),
                   "standup_error": self.store.meta_get("standup_error") or None})
        if self.project.closes_days:   # лише для проєкту з блоком: для проєкту без нього форма відповіді та сама
            rows = self.store.day_rows()
            closed = [r["day"] for r in rows if r["state"] == "closed"]
            st["day_close"] = {"enabled": True, "last_closed": closed[-1] if closed else None,
                               "reopened": [r["day"] for r in rows if r["state"] == "reopened"],
                               "due": len(closer.due_days(self.store, self.project)),
                               "error": self.store.meta_get("day_close_error") or None}
        return st

    def _rows(self) -> dict[int, dict]:
        return {r["id"]: r for r in ledger.build_state(self.store)["rows"]}

    def defaults(self, d: date | None = None) -> dict:
        bm = ledger.busy_minutes(self.store)
        p = self.project
        d = d or next_free_day(self.today(), bm, p.norm_min, p.workdays)
        booked = bm.get(d, 0)
        free = max(0, p.norm_min - booked)
        x = free if free >= 15 else p.norm_min
        return {"date": d.isoformat(), "booked_min": booked, "x_hours": x / 60, "norm_hours": p.norm_min / 60,
                "window": p.public()["workday"],
                "booked_by_date": {k.isoformat(): v for k, v in sorted(bm.items()) if k >= self.today()}}

    # ---- Jira ----
    def effective_since(self) -> date:
        """Початок вікна читання Jira — since проєкту. Раніших дат сервіс не пише (перегляд їх відхиляє),
        тож і вузьке перечитування перед записом не тягне в копію ворклоги з-поза вікна."""
        return self.since

    def _need_jira(self) -> None:
        if not self.project.has_jira:
            raise JiraNotConfigured(self.project)

    def sync(self) -> dict:
        self._need_jira()
        with self.jira_lock:
            out = self._sync_locked()
            try:
                out["standups"] = self.standups_auto()
                self.store.meta_set("standup_error", "")
            except Exception as e:  # noqa: BLE001 — чернетка стендапу не має ламати синхронізацію
                self.store.meta_set("standup_error", f"{type(e).__name__}: {e}")
                out["standups"] = []
            return out

    # ---- стендапи ----
    def standups_auto(self) -> list[str]:
        """Чернетки за дні, на які залоговано норму (лише читання Jira). Правлене вручну не чіпається."""
        days = standup.due_days(self.store, self.project, self.today())
        if not days:
            return []
        client = self.client_factory()
        try:
            made = []
            for d in days:
                sd, text = standup.generate(self.store, client, self.project, d)
                self.store.standup_put_auto(d.isoformat(), sd.isoformat(), text)
                made.append(d.isoformat())
            return made
        finally:
            client.close()

    def standup_regenerate(self, sid: int, confirm: bool) -> dict:
        s = self.store.standup_get(sid)
        if s["source"] == "day" and s["logged_date"]:   # підсумок дня — зі знімка, без Jira
            if not confirm:
                raise ValueError("перегенерування перезапише текст — потрібне підтвердження (confirm: true)")
            return closer.regenerate_day_standup(self.store, self.project, date.fromisoformat(s["logged_date"]))
        if s["source"] != "auto" or not s["logged_date"]:
            raise ValueError("перегенерувати можна лише чернетку з Jira")
        if not confirm:
            raise ValueError("перегенерування перезапише текст — потрібне підтвердження (confirm: true)")
        self._need_jira()
        with self.jira_lock:
            client = self.client_factory()
            try:
                sd, text = standup.generate(self.store, client, self.project, date.fromisoformat(s["logged_date"]))
            finally:
                client.close()
            return self.store.standup_put_auto(s["logged_date"], sd.isoformat(), text, force=True)

    def standup_save(self, text: str, standup_id: int | None = None, standup_date: str | None = None,
                     title: str = "") -> dict:
        if standup_id is not None:
            return self.store.standup_save(int(standup_id), text, title)
        if not standup_date:
            raise ValueError("потрібен standup_id (правка) або standup_date (новий стендап)")
        return self.store.standup_create(standup_date, text, title)

    def _sync_locked(self) -> dict:
        try:
            client = self.client_factory()
            try:
                n = commitmod.sync(self.store, client, self.effective_since())
            finally:
                client.close()
        except Exception as e:  # noqa: BLE001 — будь-яка помилка видна на сторінці, не 500
            msg = str(e) if isinstance(e, JiraError) else f"{type(e).__name__}: {e}"
            self.store.meta_set("last_sync_error", msg)
            raise JiraError(msg) from None
        self.store.meta_set("last_sync_error", "")
        return {"worklogs": n, "new_rows": ledger.adopt_orphans(self.store)}

    def commit(self, schedule_id: str) -> dict:
        """Запис розкладу. Під замком Jira: свіже читання Jira, перевірка, що розклад не застарів
        (покриття рядків і зайнятість дат такі самі, як у перегляді, без урахування самого розкладу),
        і лише тоді запис. Застарілий розклад не пишеться — потрібен новий перегляд."""
        rep = {"schedule_id": schedule_id, "written": 0, "updated": 0, "skipped": 0, "verified": 0, "mismatched": 0,
               "mismatches": [], "error": None}
        if not self.project.has_jira:
            rep["error"] = str(JiraNotConfigured(self.project))
            return rep
        with self.jira_lock:
            sched = self.store.get_schedule(schedule_id)
            if not sched:
                rep["error"] = f"розкладу {schedule_id} немає"
                return rep
            if sched["status"] == "abandoned":
                rep["error"] = "розклад скасовано — зробіть новий перегляд"
                return rep
            try:
                client = self.client_factory()
            except Exception as e:  # noqa: BLE001 — напр. немає облікових даних
                rep["error"] = f"немає доступу до Jira: {e}"
                return rep
            try:
                if sched["status"] == "mismatch":
                    rep["error"] = "розклад записано, але Jira відрізняється — «Прийняти як у Jira» на рядку"
                    return rep
                if sched["status"] != "done":
                    if not client.allow_write:
                        rep["error"] = "запис у Jira вимкнено для цього проєкту (writes_enabled: false у projects.yaml)"
                        return rep
                    try:
                        self._sync_locked()
                    except JiraError as e:
                        rep["error"] = f"не вдалося перечитати Jira перед записом: {e}"
                        return rep
                    stale = self._stale(schedule_id, sched["payload"])
                    if stale:
                        rep["error"] = "розклад застарів (" + "; ".join(stale) + ") — зробіть новий перегляд"
                        return rep
                rep = commitmod.commit_schedule(self.store, client, schedule_id, self.effective_since())
            except Exception as e:  # noqa: BLE001 — не сирий 500 і не завислий committing
                rep["error"] = f"неочікувана помилка: {type(e).__name__}: {e}"
                if (self.store.get_schedule(schedule_id) or {}).get("status") == "committing":
                    self.store.set_schedule_status(schedule_id, "failed")
                return rep
            finally:
                client.close()
            ledger.adopt_orphans(self.store)
            return rep

    def _stale(self, sid: str, payload: dict) -> list[str]:
        snap = payload.get("snapshot")
        if not snap:
            return ["розклад без знімка стану"]
        out = []
        rows = {r["id"]: r for r in ledger.build_state(self.store, exclude_schedule=sid)["rows"]}
        lab = _labeler(rows)
        for rid, cov in snap.get("covered", {}).items():
            r = rows.get(int(rid))
            if r is None:
                out.append(f"рядка #{rid} немає")
            elif r["covered_min"] != cov:
                out.append(f"{lab(int(rid))}: залоговано вже {_h(r['covered_min'])} год, а не {_h(cov)}")
            elif r["status"] not in LOGGABLE:
                out.append(f"{lab(int(rid))}: статус «{r['status']}»")
            elif "minutes" in snap and r["minutes"] != snap["minutes"].get(rid):
                out.append(f"{lab(int(rid))}: години змінились ({_h(snap['minutes'].get(rid) or 0)} → {_h(r['minutes'])})")
        busy = ledger.busy_minutes(self.store, exclude_schedule=sid)
        copy = {x["id"]: x for x in self.store.jira_worklogs()}
        for u in payload.get("updates", []):
            x = copy.get(u["worklog_id"])
            new = (to_utc_str(parse_dt(u["start"], self.store.tz)), int(u["minutes"]) * 60)
            cur = (x["started_utc"], x["seconds"]) if x else None
            if cur == new:  # уже змінено цим розкладом (повтор після збою): зайнятість — як до зміни
                d0 = from_utc_str(new[0]).astimezone(self.store.tz).date()
                busy[d0] = busy.get(d0, 0) + (u["old_seconds"] - new[1]) // 60
            elif cur != (u["old_started_utc"], u["old_seconds"]):
                out.append(f"ворклог {u['ticket']} #{u['worklog_id']} у Jira змінено або видалено")
        for d, m in snap.get("booked", {}).items():
            now = busy.get(date.fromisoformat(d), 0)
            if now != m:
                out.append(f"на {d} у Jira вже {_h(now)} год, а не {_h(m)}")
        return out

    def abandon(self, schedule_id: str) -> dict:
        with self.jira_lock:
            s = self.store.get_schedule(schedule_id)
            if not s:
                raise KeyError(f"розкладу {schedule_id} немає")
            if s["status"] in ("done", "mismatch"):
                raise ValueError("розклад уже записано — скасовувати нічого; розбіжність знімає «Прийняти як у Jira»")
            self.store.set_schedule_status(schedule_id, "abandoned")
            return {"ok": True, "status": "abandoned"}

    def accept(self, work_id: int) -> dict:
        """«Прийняти як у Jira»: розклади рядка, що розійшлися з Jira, вважати скасованими —
        покриває те, що фактично є в Jira, решта повертається в буфер."""
        with self.jira_lock:
            row = self._rows().get(work_id)
            if row is None:
                raise KeyError(f"роботи {work_id} немає")
            if row["status"] != "розбіжність":
                raise ValueError("у рядка немає розбіжності з Jira")
            for sid in row["discrepant_schedules"]:
                self.store.set_schedule_status(sid, "abandoned")
            # рядок без записів сервісу (напр. частину до since залоговано руками): фактичне покриття
            # вважається залогованим, надлишок — не розбіжність, лишок — у буфері
            if not row["discrepant_schedules"] and not any(w["service"] for w in row["worklogs"]):
                self.store.set_accepted(work_id)
            return {"ok": True, "accepted": row["discrepant_schedules"]}

    # ---- правка ----
    def update_work(self, work_id: int, minutes: int | None = None, description: str | None = None) -> dict:
        row = self._rows().get(work_id)
        if row is None:
            raise KeyError(f"роботи {work_id} немає")
        if minutes is not None:
            minutes = int(minutes)
            if minutes < row["covered_min"]:
                raise ValueError(f"залоговану частину ({_h(row['covered_min'])} год) змінюють лише в Jira")
        self.store.update_work(work_id, minutes=minutes, description=description)
        return {"ok": True}

    def match(self, worklog_id: str, work_id: int | None) -> dict:
        with self.store.tx():
            self.store.set_match(str(worklog_id), work_id)
            ledger.adopt_orphans(self.store)
        return {"ok": True}

    def mark_logged(self, work_id: int, worklog_ids: list, mode: str = "fit") -> dict:
        """Зарахувати ворклоги, залоговані поза сервісом, рядку як «вмістити»: рядок вважається залогованим
        повністю (covers = години рядка), привʼязка ручна й остаточна. Перед цим — свіже читання Jira."""
        if mode != "fit":
            raise ValueError("підтримується лише mode=\"fit\"")
        self._need_jira()
        ids = [str(x) for x in worklog_ids or []]
        if not ids or any(not i.isdigit() for i in ids):
            raise ValueError("worklog_ids — непорожній список номерів ворклогів Jira")
        with self.jira_lock:
            try:
                self._sync_locked()
            except JiraError:
                pass  # без Jira — за наявною копією; відсутній ворклог дасть зрозумілу відмову
            with self.store.tx():
                self.store.mark_logged(work_id, ids)
                ledger.adopt_orphans(self.store)
            row = self._rows()[work_id]
            return {"work_id": work_id, "status": row["status"], "hours": _h(row["minutes"]),
                    "logged": row["logged"], "worklog_ids": ids}

    def rebind(self, from_work_id: int, to_work_id: int) -> dict:
        """Перевʼязати всі ворклоги автоствореного рядка з Jira на інший рядок — однією транзакцією;
        порожній рядок з Jira прибирається одразу."""
        with self.store.tx():
            src = self._rows().get(from_work_id)
            if src is None or src["source"] != "jira":
                raise KeyError(f"рядка з Jira {from_work_id} немає")
            self.store.get_work(to_work_id)
            if to_work_id == from_work_id:
                raise ValueError("перевʼязати на той самий рядок не можна")
            for w in src["worklogs"]:
                self.store.set_match(w["id"], to_work_id)
            ledger.adopt_orphans(self.store)
        return {"ok": True, "moved": len(src["worklogs"])}

    # ---- розклад ----
    def _parse(self, req: dict) -> dict:
        """Форма запиту; невалідне — BadRequest (HTTP 400, помилка MCP)."""
        if not isinstance(req, dict):
            raise BadRequest("тіло запиту — обʼєкт JSON")

        def ints(v, what):
            if not isinstance(v, list) or not all(isinstance(x, int) and not isinstance(x, bool) or
                                                  (isinstance(x, str) and x.isdigit()) for x in v):
                raise BadRequest(f"{what}: список номерів рядків")
            return [int(x) for x in v]

        def keyed(v, what):
            if v is None:
                return {}
            if not isinstance(v, dict) or not all(str(k).isdigit() for k in v):
                raise BadRequest(f"{what}: словник «номер рядка → …»")
            return {int(k): x for k, x in v.items()}

        mode = req.get("mode") or "add"
        if mode not in ("add", "as_is", "fit", "spread"):
            raise BadRequest(f"mode: add | as_is | fit | spread, а не {mode!r}")
        try:
            d_from = date.fromisoformat(str(req["date_from"]))
            d_to = date.fromisoformat(str(req["date_to"])) if req.get("date_to") else None
            w = req.get("window") or {}
            if not isinstance(w, dict):
                raise ValueError("window — обʼєкт")
            dw = self.project.public()["workday"]
            window = Window(*(_parse_time(str(w.get(k) or dw[k])) for k in ("start", "end", "lunch_start", "lunch_end")))
            xv = req.get("x_hours")
            x_hours = self.project.norm_min / 60 if xv in (None, "") else float(xv)
            if isinstance(xv, bool) or not math.isfinite(x_hours) or x_hours <= 0 or x_hours > 24:
                raise ValueError("X — додатне число годин, не більше 24")
        except KeyError as e:
            raise BadRequest(f"бракує поля {e}") from None
        except (ValueError, TypeError) as e:
            raise BadRequest(f"невірні дата, час або X: {e}") from None
        tickets = keyed(req.get("tickets"), "tickets")
        split = keyed(req.get("split"), "split")
        for v in tickets.values():
            if not isinstance(v, list) or not all(isinstance(t, str) for t in v):
                raise BadRequest("tickets: для рядка — список ключів")
        for v in split.values():
            if not isinstance(v, dict) or not all(isinstance(m, (int, float)) and not isinstance(m, bool)
                                                  for m in v.values()):
                raise BadRequest("split: для рядка — «тікет → хвилини»")
        rb = req.get("rebalance", True)
        if rb is None:
            rb = True
        if not isinstance(rb, bool):
            raise BadRequest("rebalance: true | false")
        return {"ids": ints(req.get("row_ids") or [], "row_ids"), "mode": mode, "d_from": d_from, "d_to": d_to,
                "window": window, "x_hours": x_hours, "tickets": tickets, "split": split, "rebalance": rb}

    def preview(self, req: dict) -> dict:
        q = self._parse(req)
        out = {"schedule_id": None, "entries": [], "updates": [], "rows": [], "warnings": [], "notes": [], "errors": []}
        mode, d_from, d_to, p = q["mode"], q["d_from"], q["d_to"], self.project
        if not p.has_jira:
            out["errors"].append(str(JiraNotConfigured(p)) + "; логувати нікуди")
            return out
        if d_to and d_to < d_from:
            out["errors"].append("Дата «по» раніша за «з»")
            return out
        if d_from < self.since:
            out["errors"].append(f"Дата раніша за початок обліку проєкту ({self.since.isoformat()}) — так не логуємо")
            return out
        if mode != "spread" and d_to and d_to != d_from:
            out["errors"].append("Інтервал «з–по» — лише для режиму «розкласти на кілька днів»; тут — одна дата")
            return out
        with self.store.lock:
            state = ledger.build_state(self.store)
            busy = ledger.busy(self.store)
            busy_min = ledger.busy_minutes(self.store)
            mov = ledger.movable(self.store, d_from) if mode in ("add", "fit") and d_to in (None, d_from) else []
        rows = {r["id"]: r for r in state["rows"]}
        lab = _labeler(rows)
        own = ledger.own_work(self.store)
        valid = []
        for i in q["ids"]:
            r = rows.get(i)
            if r is None:
                out["errors"].append(f"Рядка #{i} немає")
            elif r["open"]:
                out["errors"].append(f"{lab(i)}: робота ще триває — спершу зупини інтервал (work_stop)")
            elif r["pending_schedules"]:
                out["errors"].append(f"{lab(i)} має недописаний запис у Jira — спершу «Дописати» або «Скасувати» його")
            elif r["status"] == "розбіжність":
                out["errors"].append(f"{lab(i)}: розбіжність із Jira — спершу «Прийняти як у Jira» або виправте години")
            elif r["status"] not in LOGGABLE:
                out["errors"].append(f"{lab(i)} має статус «{r['status']}» — логувати нічого")
            elif not r["description"].strip():
                out["errors"].append(f"{lab(i)}: немає опису англійською для worklog")
            elif not r["tickets"]:
                out["errors"].append(f"{lab(i)}: немає тікета")
            elif r["minutes"] - r["pre_since_min"] - r["covered_min"] <= 0:
                out["errors"].append(f"{lab(i)}: нуль годин до логування"
                                     + (f" (до обліку, раніше {self.since.isoformat()}: {_h(r['pre_since_min'])} год — сервіс не логує)"
                                        if r["pre_since_min"] else ""))
            else:
                valid.append(r)
        if out["errors"]:
            return out
        # хвилини, які лягають на рядок, — щоб вибрати тікети пачки (≥15 хв кожному) саме під них
        remaining = {r["id"]: r["minutes"] - r["pre_since_min"] - r["covered_min"] for r in valid}
        lay = {i: round_q(m) for i, m in remaining.items()}
        if mode == "fit":
            try:
                lay = fit_minutes(remaining, int(round(q["x_hours"] * 60)))
            except ValueError:
                pass  # помилку назве розкладник
        ins, meta = [], {}
        for r in valid:
            i = r["id"]
            try:
                chosen = [self.store.norm(t) for t in q["tickets"].get(i) or []] or None
                split = {self.store.norm(t): int(m) for t, m in (q["split"].get(i) or {}).items()} or None
            except ValueError as e:
                out["errors"].append(f"{lab(i)}: {e}")
                continue
            for t in (chosen or []) + list(split or {}):
                if t not in r["tickets"]:
                    out["errors"].append(f"{lab(i)}: тікета {t} у рядку немає")
            if not chosen:
                chosen = default_tickets(r["tickets"], lay[i], own)
            ins.append(RowIn(i, remaining[i], chosen, split, lab(i), tuple(r["tickets"])))
            meta[i] = r
        if out["errors"]:
            return out
        ins.sort(key=lambda x: (meta[x.row_id]["done_from"] or "9999", x.row_id))
        dates = working_days(d_from, d_to, p.workdays) if (mode == "spread" and d_to) else [d_from]
        mov_by_id = {m["worklog_id"]: m for m in mov}
        plan = schedule(ins, mode, dates, q["window"], busy, x_hours=q["x_hours"] if mode == "fit" else None,
                        tz=p.tz, workdays=p.workdays, day_cap=p.norm_min,
                        movable={d_from: [Existing(m["worklog_id"], m["ticket"], m["start"], m["minutes"]) for m in mov]},
                        rebalance=q["rebalance"])
        out["warnings"], out["notes"], out["errors"] = plan.warnings, plan.notes, plan.errors
        covers = {}
        for x in ins:
            b, a, t = plan.before.get(x.row_id, 0), plan.after.get(x.row_id, 0), plan.target.get(x.row_id, 0)
            if not x.split:
                covers[x.row_id] = b                      # округлення і «вмістити» покривають «було» повністю
            elif mode == "fit":
                covers[x.row_id] = min(b, b * a // t) if t else 0
            else:
                covers[x.row_id] = min(b, a)              # ручний розподіл менший — решта лишається в буфері
            mine = [e for e in plan.entries if e.row_id == x.row_id]
            out["rows"].append({
                "row_id": x.row_id, "tickets": meta[x.row_id]["tickets"],
                "chosen": [t for t, _ in _split_of(mine)] if mine else (list(x.split) if x.split else x.tickets),
                "description": meta[x.row_id]["description"], "before_min": b, "after_min": plan.after.get(x.row_id),
                "covers_min": covers[x.row_id], "split": _split_of(mine),
                "times": [f"{e.start.strftime('%d.%m %H:%M')}–{e.end.strftime('%H:%M')}" for e in mine]})
            if covers[x.row_id] < b and not plan.errors:
                out["warnings"].append(f"{lab(x.row_id)}: розподілено менше, ніж було — "
                                       f"{_h(b - covers[x.row_id])} год лишаться в буфері")
        out["entries"] = [{"seq": e.seq, "row_id": e.row_id, "ticket": e.ticket, "date": e.start.date().isoformat(),
                           "start": e.start.strftime("%H:%M"), "end": e.end.strftime("%H:%M"),
                           "minutes": e.minutes} for e in plan.entries]
        out["updates"] = [{"worklog_id": u.worklog_id, "ticket": u.ticket, "date": u.start.date().isoformat(),
                           "before": f"{u.old_start.strftime('%H:%M')}–{(u.old_start + timedelta(minutes=u.old_minutes)).strftime('%H:%M')}",
                           "before_min": u.old_minutes, "after": f"{u.start.strftime('%H:%M')}–{u.end.strftime('%H:%M')}",
                           "after_min": u.minutes} for u in plan.updates]
        out["total_before"] = sum(plan.before.values())
        out["total_after"] = sum(plan.after.values())
        if plan.day_after is not None:
            out["day_total_before"], out["day_total_after"] = plan.day_before, plan.day_after
        if plan.errors or not (plan.entries or plan.updates):
            return out
        self.store.delete_drafts_before(to_utc_str(self.store.clock() - timedelta(days=1)))
        sid = uuid.uuid4().hex
        touched = sorted({e.start.date() for e in plan.entries} | {u.start.date() for u in plan.updates})
        self.store.save_schedule(sid, {
            "mode": mode, "dates": [d.isoformat() for d in dates], "errors": [],
            "covers": {str(k): v for k, v in covers.items()},
            "snapshot": {"covered": {str(r.row_id): meta[r.row_id]["covered_min"] for r in ins},
                         "minutes": {str(r.row_id): meta[r.row_id]["minutes"] for r in ins},
                         "booked": {d.isoformat(): busy_min.get(d, 0) for d in touched}},
            "entries": [{"seq": e.seq, "row_id": e.row_id, "ticket": e.ticket, "start": e.start.isoformat(),
                         "minutes": e.minutes, "comment": meta[e.row_id]["description"].strip()}
                        for e in plan.entries],
            # перерозподіл дня: наявні записи сервісу, які commit змінить PUT-ом (було → стане)
            "updates": [{"worklog_id": u.worklog_id, "ticket": u.ticket,
                         "schedule_id": mov_by_id[u.worklog_id]["schedule_id"], "seq": mov_by_id[u.worklog_id]["seq"],
                         "old_started_utc": mov_by_id[u.worklog_id]["started_utc"],
                         "old_seconds": mov_by_id[u.worklog_id]["seconds"],
                         "start": u.start.isoformat(), "minutes": u.minutes} for u in plan.updates]})
        out["schedule_id"] = sid
        return out

    # ---- MCP-операції ----
    def work_start(self, tickets: list[str], description: str | None = None, work_id: int | None = None) -> dict:
        wid = self.store.work_start(tickets or [], description, work_id=work_id)
        return {"work_id": wid, "started": True}

    def work_stop(self, work_id: int, description: str | None = None, end: str | None = None) -> dict:
        stopped = self.store.work_stop(work_id, description, end, refuse_closed=self.project.closes_days)
        w = self.store.get_work(work_id)
        out = {"work_id": work_id, "stopped": True, "hours": _h(self.store.work_minutes(w))}
        if self.project.time_precision == "microsecond":   # повна точність — лише для проєкту, що її вмикає
            out["stopped_at"] = stopped.astimezone(self.project.tz).isoformat()
        return out

    def work_add(self, tickets: list[str], intervals: list[dict], description: str) -> dict:
        ivs = [(iv["start"], iv["end"]) for iv in intervals]
        if not ivs:
            raise ValueError("потрібен щонайменше один інтервал")
        wid = self.store.work_add(tickets, ivs, description, refuse_closed=self.project.closes_days)
        return {"work_id": wid, "hours": _h(self.store.work_minutes(self.store.get_work(wid)))}

    def work_list(self, status: str | None = None, date_from: str | None = None, date_to: str | None = None,
                  ticket: str | None = None) -> dict:
        rows = ledger.build_state(self.store)["rows"]
        if status:
            want = set(LOGGABLE) if status in ("buffer", "буфер+частково") else {status}
            rows = [r for r in rows if r["status"] in want]
        if ticket:
            t = self.store.norm(ticket)
            rows = [r for r in rows if t in r["tickets"]]
        if date_from or date_to:
            lo, hi = date_from or "0000", (date_to or "9999") + " 99"
            rows = [r for r in rows if r["done_from"] and r["done_from"] <= hi and (r["done_to"] or "") >= lo]
        return {"rows": [{"id": r["id"], "tickets": r["tickets"], "description": r["description"],
                          "hours": _h(r["minutes"]), "done_from": r["done_from"], "done_to": r["done_to"],
                          "open": r["open"], "status": r["status"], "logged": r["logged"]} for r in rows]}

    def buffer_summary(self) -> dict:
        st = ledger.build_state(self.store)
        rows = [r for r in st["rows"] if r["status"] in LOGGABLE]
        return {"buffer_hours": _h(st["summary"]["buffer_min"]), "done_hours": _h(st["summary"]["done_min"]),
                "logged_hours": _h(st["summary"]["logged_min"]),
                "rows": [{"id": r["id"], "tickets": r["tickets"], "hours_left": _h(r["minutes"] - r["pre_since_min"] - r["covered_min"]),
                          "status": r["status"], "description": r["description"]} for r in rows]}

    # ---- закриття днів (лише проєкт з day_close; інакше — відмова, нічого не пишеться) ----
    def _need_day_close(self) -> None:
        if not self.project.closes_days:
            raise DayCloseOff(self.project)

    def day_list(self, date_from: str | None = None, date_to: str | None = None) -> dict:
        self._need_day_close()
        return {"days": closer.list_days(self.store, self.project,
                                         date.fromisoformat(date_from) if date_from else None,
                                         date.fromisoformat(date_to) if date_to else None)}

    def day_get(self, day: str) -> dict:
        self._need_day_close()
        return closer.get_day(self.store, self.project, date.fromisoformat(day))

    def day_close(self, day: str | None = None, via: str = "mcp") -> dict:
        """Без day — наздогнати (закрити всі дні, що настала пора); з day — закрити цей минулий день,
        зокрема перевідкритий. Закритий день не змінюється (ідемпотентно)."""
        self._need_day_close()
        if day is None:
            return {"closed": closer.catchup(self.store, self.project, self.git, via)}
        d = date.fromisoformat(day)
        closer.manual_close_check(self.store, self.project, d)
        row = closer.close_day(self.store, self.project, d, self.git, via)
        return {"closed": [row["day"]], "state": row["state"], "standup_id": row["standup_id"]}

    def day_reopen(self, day: str, reason: str, via: str = "mcp") -> dict:
        self._need_day_close()
        day = date.fromisoformat(day).isoformat()   # канонічний ключ (не «2026-11-5»)
        row = self.store.day_reopen(day, reason, via)
        return {"day": day, "state": row["state"], "reopened_at": row["reopened_at"]}

    def day_tick(self) -> list[str]:
        """Такт закривача: наздогнати закриття. Помилка пишеться в meta (видна в /api/state), такт не падає."""
        if not self.project.closes_days:
            return []
        try:
            closed = closer.catchup(self.store, self.project, self.git, "auto")
        except Exception as e:  # noqa: BLE001 — закривач не має падати; наступний такт спробує знову
            self.store.meta_set("day_close_error", f"{type(e).__name__}: {e}")
            log.warning("day closer %s failed: %s", self.project.id, e)
            return []
        self.store.meta_set("day_close_error", "")
        return closed


def _split_of(entries) -> list[list]:
    acc: dict[str, int] = {}
    for e in entries:
        acc[e.ticket] = acc.get(e.ticket, 0) + e.minutes
    return [[t, m] for t, m in acc.items()]


# ---------------------------------------------------------------- HTTP

def _allowed_hosts() -> list[str]:
    env = os.environ.get("WORKLOG_ALLOWED_HOSTS")
    if env:
        return [h.strip() for h in env.split(",") if h.strip()]
    return ["worklog.codeintel.localhost", "worklog.codeintel.localhost:*", "codeintel-worklog:*", "worklog:*",
            "localhost:*", "127.0.0.1:*"]


def _scheme(req: Request) -> str:
    """Scheme the browser used: the dev-proxy (Caddy) sets X-Forwarded-Proto itself and overwrites any client value."""
    return "https" if req.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https" else req.url.scheme


def _https(req: Request) -> bool:
    return _scheme(req) == "https"


class _Guard:
    """ASGI-обгортка: токен (заголовок або cookie), /login, перевірка Origin для змінних запитів."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token

    def _ok(self, value: str | None) -> bool:
        return bool(value) and hmac.compare_digest(value.encode(), self.token.encode())

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        req = Request(scope)
        if req.url.path == "/healthz":
            return await self.app(scope, receive, send)
        if req.url.path == "/login":
            if self._ok(req.query_params.get("token")):
                resp = RedirectResponse("/", status_code=303)
                resp.set_cookie(COOKIE, self.token, httponly=True, samesite="strict", path="/",
                                max_age=365 * 24 * 3600, secure=_https(req))
            else:
                resp = PlainTextResponse("codeintel: forbidden", status_code=403)
            return await resp(scope, receive, send)
        if not (self._ok(req.headers.get("x-codeintel-token")) or self._ok(req.cookies.get(COOKIE))):
            return await PlainTextResponse("codeintel: forbidden", status_code=403)(scope, receive, send)
        if req.method not in ("GET", "HEAD", "OPTIONS") and not req.url.path.startswith("/mcp"):
            origin = req.headers.get("origin")
            if origin and origin != f"{_scheme(req)}://{req.headers.get('host', '')}":
                return await PlainTextResponse("codeintel: bad origin", status_code=403)(scope, receive, send)
        return await self.app(scope, receive, send)


async def _obj(req: Request) -> dict:
    """Тіло — обʼєкт JSON, інакше ValueError (→ 400)."""
    body = await req.json()
    if not isinstance(body, dict):
        raise ValueError("тіло запиту — обʼєкт JSON")
    return body


def _err(e: Exception, code: int = 400) -> JSONResponse:
    return JSONResponse({"error": str(e)}, status_code=code)


class Hub:
    """Проєкти та їхні сервіси. Активний проєкт MCP зберігається в базі (MCP тут stateless)."""

    def __init__(self, db: Db, projects: dict[str, Project], default: str,
                 client_factory: Callable[[Project], Callable[[], JiraClient]],
                 today: Callable[[Project], date] | None = None):
        self.db, self.projects, self.default = db, projects, default
        # проєкт без Jira отримує фабрику-відмову: передана фабрика (мережа) для нього не викликається навіть раз
        self.services = {
            pid: Service(db.project(pid, p.tz, p.keys, p.since, p.ticket_digits, p.time_precision),
                         client_factory(p) if p.has_jira else no_jira_factory(p), p,
                         today=(lambda p=p: today(p)) if today else None, git=closer.git_source_for(p))
            for pid, p in projects.items()}

    def get(self, pid: str | None) -> Service:
        pid = pid or self.active()
        if pid not in self.services:
            raise LookupError(f"проєкту {pid!r} немає; є: {', '.join(self.services)}")
        return self.services[pid]

    def active(self) -> str:
        a = self.db.meta_get("active_project")
        return a if a in self.services else self.default

    def use(self, pid: str) -> dict:
        self.get(pid)
        self.db.meta_set("active_project", pid)
        return {"active": pid}

    def listing(self) -> dict:
        return {"active": self.active(), "default": self.default,
                "projects": [{"id": p.id, "title": p.title, "jira": p.has_jira, "keys": list(p.keys),
                              "jira_keys": list(p.keys) if p.has_jira else [],
                              "writes_enabled": p.writes_enabled} for p in self.projects.values()]}


DEFAULT_INSTRUCTIONS = (
    "Work log with independent projects (own Jira account, keys, working day). Every tool takes an "
    "optional `project`; without it the saved active project is used (project_use). Agents working "
    "on a project's ticket ALWAYS pass its id as `project` (project_list). Record REAL work intervals per ticket: "
    "work_start when you start a ticket (before the first commit), "
    "work_stop when you wait (review, a run over 10 min, an answer) and after merge; the last "
    "work_stop carries the worklog description in the project's language (what was done, no dates or durations). "
    "work_add records past or ticketless work (shipping/release -> tickets of the batch). "
    "log_preview shows how buffer rows would be logged to Jira; log_commit writes a previewed "
    "schedule and must be called only on the owner's explicit word. A project without Jira "
    "(project_list: jira=false) is a plain work log: work_* and "
    "buffer_summary work as usual, Jira tools answer that Jira is not configured. "
    "work_stop on EVERY pause (review, a long run, waiting for an answer): in a project with day_close an "
    "open record counts in full in every day, there is no limit. The description language is the project's "
    "`language` (project_show). Day closing (day_list, day_get, day_close, day_reopen; "
    "only projects with day_close in projects.yaml): a closed day is immutable, so a late work_add must come "
    "before close_at, otherwise day_reopen -> work_add -> day_close.")


def instructions_from(path: str) -> str | None:
    """Optional top-level `mcp_instructions` of projects.yaml: the installation's own MCP instructions for agents
    (e.g. its project ids and conventions); None -> DEFAULT_INSTRUCTIONS."""
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except OSError:
        return None
    v = data.get("mcp_instructions") if isinstance(data, dict) else None
    return " ".join(v.split()) if isinstance(v, str) and v.strip() else None



class _Server(MCPServer):
    """MCPServer whose tools keep the mcp 1.x error contract: the text of the exception a tool raises reaches the
    caller («Error executing tool <name>: <text>»). SDK 2.x shows only «Error executing tool <name>» unless the tool
    raised ToolError, and our tools say why with ValueError & co. (e.g. an unknown project lists the projects).
    MCPError stays a protocol error (top-level JSON-RPC), as the SDK intends."""

    def tool(self, *args: Any, **kwargs: Any) -> Any:
        register = super().tool(*args, **kwargs)

        def decorate(fn: Any) -> Any:
            register(_reveal_errors(fn))
            return fn  # the module keeps the plain function: direct callers (tests) still see its own exceptions
        return decorate


def _reveal_errors(fn: Any) -> Any:
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(*a: Any, **kw: Any) -> Any:
            try:
                return await fn(*a, **kw)
            except (ToolError, MCPError):
                raise
            except Exception as exc:
                raise ToolError(str(exc)) from exc
    else:
        @functools.wraps(fn)
        def wrapper(*a: Any, **kw: Any) -> Any:
            try:
                return fn(*a, **kw)
            except (ToolError, MCPError):
                raise
            except Exception as exc:
                raise ToolError(str(exc)) from exc
    return wrapper


def create_app(hub: Hub, token: str, instructions: str | None = None):
    if not token:
        raise RuntimeError("немає CODEINTEL_PROXY_TOKEN")
    hosts = _allowed_hosts()
    mcp = _Server("codeintel-worklog", instructions=instructions or DEFAULT_INSTRUCTIONS)
    # transport options (SDK 2.x: on the app); one app serves both protocol eras (MCP-Protocol-Version header)
    http_options: dict[str, Any] = dict(
        streamable_http_path="/mcp", stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts,
            allowed_origins=[f"http://{h}" for h in hosts]))

    async def run(fn, *a, **kw):
        return await anyio.to_thread.run_sync(lambda: fn(*a, **kw))

    def S(project: str | None) -> Service:
        return hub.get(project)

    @mcp.tool()
    async def project_list() -> dict:
        """Projects (id, title, whether Jira is configured, task keys, whether writes are enabled) and which one is active."""
        return hub.listing()

    @mcp.tool()
    async def project_use(project: str) -> dict:
        """Make `project` the saved active project (used by tools called without `project`)."""
        return await run(hub.use, project)

    @mcp.tool()
    async def project_show(project: str | None = None) -> dict:
        """Settings of a project without secrets: timezone, working day, lunch, norm, workdays, Jira keys."""
        return S(project).project.public()

    @mcp.tool()
    async def day_list(project: str, date_from: str | None = None, date_to: str | None = None) -> dict:
        """Calendar days of a project with day_close (newest first): day, state (closed | reopened | pending - close_at
        not reached | due - should be closed), calendar_min (real time of the day: union of all intervals),
        tickets_sum_min (sum per ticket, larger when work ran in parallel), closed_at, standup_id, drift.
        Dates YYYY-MM-DD. Refused for a project without day_close."""
        return await run(S(project).day_list, date_from, date_to)

    @mcp.tool()
    async def day_get(project: str, day: str) -> dict:
        """One day: the snapshot (tickets with time, works, commits, flags), `live` recomputed from current data, drift
        and its difference, the standup id and the close/reopen log."""
        return await run(S(project).day_get, day)

    @mcp.tool()
    async def day_close(project: str, day: str | None = None) -> dict:
        """Close days (idempotent: a closed day never changes). Without `day`: catch up every day that is due. With
        `day` (YYYY-MM-DD, a past day): close that day, including a reopened one. Writes the snapshot and the Ukrainian
        «підсумок дня» standup; never writes to Jira and never changes intervals."""
        return await run(S(project).day_close, day)

    @mcp.tool()
    async def day_reopen(project: str, day: str, reason: str) -> dict:
        """Reopen a closed day to fix it (late work_add, work_stop(end=...)). `reason` is required. The automatic closer
        skips a reopened day: close it again with day_close(day)."""
        return await run(S(project).day_reopen, day, reason)

    @mcp.tool()
    async def work_start(tickets: list[str], description: str = "", work_id: int | None = None,
                         project: str | None = None) -> dict:
        """Start a work interval. New work: tickets (e.g. KEY-NN) + optional description; returns work_id.
        Resume an existing work: pass work_id (opens a new interval on it)."""
        return await run(S(project).work_start, tickets, description, work_id)

    @mcp.tool()
    async def work_stop(work_id: int, description: str = "", project: str | None = None,
                        end: str | None = None) -> dict:
        """Close the open interval of work_id. On the last stop pass the worklog description in the project's
        language (project_show). Call it on EVERY pause. `end` (local time of the project, ISO, fractional seconds
        allowed) closes the interval with a past moment: the way to fix a forgotten open record (start < end <= now;
        an end inside a closed day is refused: day_reopen first). With time_precision=microsecond the answer
        carries stopped_at."""
        return await run(S(project).work_stop, work_id, description or None, end)

    @mcp.tool()
    async def work_add(tickets: list[str], intervals: list[dict[str, str]], description: str,
                       project: str | None = None) -> dict:
        """Record work after the fact: intervals [{"start": "2026-11-17T09:00", "end": "..."}] in the
        project's timezone (or with an offset). For ticketless work (shipping, release) pass the batch tickets."""
        return await run(S(project).work_add, tickets, intervals, description)

    @mcp.tool()
    async def work_list(status: str | None = None, date_from: str | None = None, date_to: str | None = None,
                        ticket: str | None = None, project: str | None = None) -> dict:
        """List work rows. status: буфер|частково|залоговано|розбіжність|buffer (= буфер+частково);
        date_from/date_to: YYYY-MM-DD (when the work was done); ticket: KEY-NN."""
        return await run(S(project).work_list, status, date_from, date_to, ticket)

    @mcp.tool()
    async def buffer_summary(project: str | None = None) -> dict:
        """Hours done / logged in Jira / still in the buffer, and the buffer rows."""
        return await run(S(project).buffer_summary)

    @mcp.tool()
    async def log_preview(row_ids: list[int], date_from: str, date_to: str | None = None, mode: str = "add",
                          x_hours: float | None = None, window: dict[str, str] | None = None,
                          tickets: dict[str, list[str]] | None = None,
                          split: dict[str, dict[str, int]] | None = None, rebalance: bool = True,
                          project: str | None = None) -> dict:
        """Schedule rows into Jira worklogs WITHOUT writing. mode: add (after what is already logged on
        the date) | as_is (from the start of the day) | fit (fit into x_hours, default = project norm) |
        spread (date_from..date_to, norm per day, non-working days skipped). window: {start,end,
        lunch_start,lunch_end} HH:MM (default = project's). tickets/split: per row id, which tickets of a
        batch row get time / minutes per ticket. rebalance (default true): in add/fit, if the date together
        with what is already logged would exceed the project norm, EVERYTHING on the date (existing service
        worklogs + new rows) is fitted proportionally into the norm; existing worklogs to be changed are listed
        in "updates" (before -> after) and are rewritten (PUT) by log_commit; manual worklogs are kept as is.
        row_ids may be empty to only rebalance an over-norm date. rebalance=false: old behaviour (warning only).
        Returns schedule_id for log_commit."""
        return await run(S(project).preview, {"row_ids": row_ids, "date_from": date_from, "date_to": date_to,
                                              "mode": mode, "x_hours": x_hours, "window": window,
                                              "tickets": tickets, "split": split, "rebalance": rebalance})

    @mcp.tool()
    async def work_mark_logged(work_id: int, worklog_ids: list[str], mode: str = "fit",
                               project: str | None = None) -> dict:
        """Count Jira worklogs that were logged OUTSIDE the service (by hand) as logging of row work_id in
        "fit" mode: the row becomes fully logged (like log_commit with mode=fit), the binding is manual and
        final, and the double-logging invariant treats the row as closed. Worklogs must be on the row's tickets."""
        return await run(S(project).mark_logged, work_id, worklog_ids, mode)

    @mcp.tool()
    async def standup_list(project: str) -> dict:
        """Standup reports of the project (newest first): id, standup_date, logged_date, title, source
        (auto = draft from Jira, import, manual), edited (a human or agent rewrote the text)."""
        return {"standups": await run(S(project).store.standup_list)}

    @mcp.tool()
    async def standup_get(project: str, standup_id: int) -> dict:
        """One standup report with its full text (Ukrainian plain text: Зроблено / Робиться / У плані)."""
        return await run(S(project).store.standup_get, standup_id)

    @mcp.tool()
    async def standup_save(project: str, text: str, standup_id: int | None = None, standup_date: str | None = None,
                           title: str = "") -> dict:
        """Save a standup text. With standup_id: rewrite that report (marked «edited» — automatic drafts never
        overwrite it). Without it: create a new report for standup_date (YYYY-MM-DD). A non-empty title replaces the report title. Plain Ukrainian text in the
        owner's format: «Зроблено», «Робиться», «У плані». Saving never writes to Jira."""
        return await run(S(project).standup_save, text, standup_id, standup_date, title)

    @mcp.tool()
    async def ticket_brief_set(project: str, key: str, text: str, short: str = "",
                               group_with: str | None = None) -> dict:
        """Write the team lead's brief of a ticket (upsert: all fields are replaced). The standup draft prints it
        instead of the Jira title; a ticket without a brief shows the Jira title with «[потрібен опис]».
        Write it in Ukrainian, in manager language: what the work gives the business or the users, plainly — no
        file, class, function, table or column names, no jargon. `text`: 1–3 sentences for Зроблено / Робиться /
        To Do, starting with a lowercase letter («автоматичне ввімкнення країн у каналах …»). `short`: a few words
        for lists (backlog line, epic header), e.g. «метрики навантаження API». `group_with`: key of the lead
        ticket — related tickets then render as one line «- KEY-516 (разом із 517, 518): <lead's text>», placed by
        the lead's stage; no chains (a lead is not a member, a member leads no one). Never changes saved standups."""
        return await run(S(project).store.brief_set, key, text, short, group_with)

    @mcp.tool()
    async def ticket_brief_get(project: str, keys: list[str]) -> dict:
        """Team-lead briefs of the given tickets (unknown keys are skipped; an empty list returns all briefs of the
        project): key, short, text, group_with, updated_at."""
        return {"briefs": await run(S(project).store.brief_get, keys)}

    @mcp.tool()
    async def log_commit(schedule_id: str, project: str | None = None) -> dict:
        """Write a previewed schedule to Jira (only on the owner's explicit word). Idempotent: a retry
        never duplicates. The result is verified by re-reading Jira (id, started, timeSpent)."""
        return await run(S(project).commit, schedule_id)

    def svc_of(req: Request) -> Service:
        # сторінка: ?project= або cookie; без них — типовий проєкт із projects.yaml (не MCP project_use)
        return hub.get(req.query_params.get("project") or req.cookies.get(PROJECT_COOKIE) or hub.default)

    def http(handler):
        async def wrapped(req: Request) -> Response:
            try:
                return await handler(req, svc_of(req))
            except LookupError as e:
                return _err(e, 404)
            except (JiraNotConfigured, DayCloseOff) as e:
                return _err(e, 409)
        return wrapped

    @mcp.custom_route("/", methods=["GET"])
    async def index(_: Request) -> Response:
        return FileResponse(os.path.join(HERE, "static", "index.html"),
                            headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/select.js", methods=["GET"])
    async def select_js(_: Request) -> Response:
        return FileResponse(os.path.join(HERE, "static", "select.js"), media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/days.js", methods=["GET"])
    async def days_js(_: Request) -> Response:
        return FileResponse(os.path.join(HERE, "static", "days.js"), media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> Response:
        return PlainTextResponse("ok")

    @mcp.custom_route("/api/projects", methods=["GET"])
    async def api_projects(req: Request) -> Response:
        out = hub.listing()
        c = req.cookies.get(PROJECT_COOKIE)
        out["selected"] = c if c in hub.services else hub.default
        return JSONResponse(out)

    @mcp.custom_route("/api/state", methods=["GET"])
    @http
    async def api_state(_: Request, svc: Service) -> Response:
        return JSONResponse(await run(svc.state))

    @mcp.custom_route("/api/defaults", methods=["GET"])
    @http
    async def api_defaults(req: Request, svc: Service) -> Response:
        try:
            d = req.query_params.get("date")
            return JSONResponse(await run(svc.defaults, date.fromisoformat(d) if d else None))
        except ValueError as e:
            return _err(e)

    @mcp.custom_route("/api/sync", methods=["POST"])
    @http
    async def api_sync(_: Request, svc: Service) -> Response:
        try:
            return JSONResponse(await run(svc.sync))
        except JiraError as e:
            return _err(e, 502)

    @mcp.custom_route("/api/works/{work_id:int}", methods=["PATCH"])
    @http
    async def api_work(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
            if body.get("minutes") is not None and (isinstance(body["minutes"], bool) or not isinstance(body["minutes"], int)):
                raise ValueError("minutes — ціле число хвилин")
            return JSONResponse(await run(svc.update_work, req.path_params["work_id"], body.get("minutes"),
                                          body.get("description")))
        except KeyError as e:
            return _err(e, 404)
        except ValueError as e:
            return _err(e)

    @mcp.custom_route("/api/match", methods=["POST"])
    @http
    async def api_match(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
            wid = body.get("work_id")
            if wid is not None and (isinstance(wid, bool) or not isinstance(wid, int)):
                raise ValueError("work_id — номер рядка або null")
            return JSONResponse(await run(svc.match, str(body["worklog_id"]), wid))
        except KeyError as e:
            return _err(e, 404 if "роботи" in str(e) else 400)
        except (ValueError, TypeError) as e:
            return _err(e)

    @mcp.custom_route("/api/preview", methods=["POST"])
    @http
    async def api_preview(req: Request, svc: Service) -> Response:
        try:
            return JSONResponse(await run(svc.preview, await req.json()))
        except ValueError as e:  # BadRequest і невалідний JSON
            return _err(e)
        except Exception as e:  # noqa: BLE001 — не сирий 500
            log.exception("preview failed")
            return _err(RuntimeError(f"помилка перегляду: {type(e).__name__}: {e}"), 500)

    @mcp.custom_route("/api/days", methods=["GET"])
    @http
    async def api_days(req: Request, svc: Service) -> Response:
        try:
            return JSONResponse(await run(svc.day_list, req.query_params.get("from"), req.query_params.get("to")))
        except ValueError as e:
            return _err(e)

    @mcp.custom_route("/api/days/catchup", methods=["POST"])
    @http
    async def api_days_catchup(_: Request, svc: Service) -> Response:
        try:
            return JSONResponse(await run(svc.day_close, None, "http"))
        except ValueError as e:
            return _err(e)

    @mcp.custom_route("/api/days/{day}", methods=["GET"])
    @http
    async def api_day(req: Request, svc: Service) -> Response:
        try:
            return JSONResponse(await run(svc.day_get, req.path_params["day"]))
        except ValueError as e:
            return _err(e)

    @mcp.custom_route("/api/days/{day}/close", methods=["POST"])
    @http
    async def api_day_close(req: Request, svc: Service) -> Response:
        try:
            return JSONResponse(await run(svc.day_close, req.path_params["day"], "http"))
        except ValueError as e:
            return _err(e)

    @mcp.custom_route("/api/days/{day}/reopen", methods=["POST"])
    @http
    async def api_day_reopen(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
            if body.get("confirm") is not True:
                raise ValueError("перевідкриття потребує підтвердження (confirm: true)")
            return JSONResponse(await run(svc.day_reopen, req.path_params["day"], str(body.get("reason") or ""),
                                          "http"))
        except (ValueError, TypeError) as e:
            return _err(e)

    @mcp.custom_route("/api/standups", methods=["GET", "POST"])
    @http
    async def api_standups(req: Request, svc: Service) -> Response:
        if req.method == "GET":
            return JSONResponse({"standups": await run(svc.store.standup_list),
                                 "error": svc.store.meta_get("standup_error") or None})
        try:
            body = await _obj(req)
            return JSONResponse(await run(svc.standup_save, body.get("text"), None, body.get("standup_date"),
                                          str(body.get("title") or "")))
        except (ValueError, TypeError) as e:
            return _err(e)

    @mcp.custom_route("/api/standups/{sid:int}", methods=["GET", "PUT"])
    @http
    async def api_standup(req: Request, svc: Service) -> Response:
        sid = req.path_params["sid"]
        try:
            if req.method == "GET":
                return JSONResponse(await run(svc.store.standup_get, sid))
            body = await _obj(req)
            return JSONResponse(await run(svc.standup_save, body.get("text"), sid, None, str(body.get("title") or "")))
        except KeyError as e:
            return _err(e, 404)
        except (ValueError, TypeError) as e:
            return _err(e)

    @mcp.custom_route("/api/standups/{sid:int}/regenerate", methods=["POST"])
    @http
    async def api_standup_regen(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
            return JSONResponse(await run(svc.standup_regenerate, req.path_params["sid"], body.get("confirm") is True))
        except KeyError as e:
            return _err(e, 404)
        except JiraError as e:
            return _err(e, 502)
        except (ValueError, TypeError) as e:
            return _err(e)

    @mcp.custom_route("/api/briefs", methods=["GET"])
    @http
    async def api_briefs(req: Request, svc: Service) -> Response:
        keys = [k for k in (req.query_params.get("keys") or "").split(",") if k.strip()]
        try:
            return JSONResponse({"briefs": await run(svc.store.brief_get, keys)})
        except ValueError as e:
            return _err(e)

    @mcp.custom_route("/api/briefs/{key}", methods=["PUT"])
    @http
    async def api_brief(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
            return JSONResponse(await run(svc.store.brief_set, req.path_params["key"], body.get("text"),
                                          str(body.get("short") or ""), body.get("group_with")))
        except (ValueError, TypeError) as e:
            return _err(e)

    @mcp.custom_route("/api/mark_logged", methods=["POST"])
    @http
    async def api_mark_logged(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
            wid, ids = body.get("work_id"), body.get("worklog_ids")
            if isinstance(wid, bool) or not isinstance(wid, int) or not isinstance(ids, list):
                raise ValueError("work_id — номер рядка, worklog_ids — список")
            return JSONResponse(await run(svc.mark_logged, wid, ids, body.get("mode") or "fit"))
        except KeyError as e:
            return _err(e, 404)
        except (ValueError, TypeError) as e:
            return _err(e)

    @mcp.custom_route("/api/rebind", methods=["POST"])
    @http
    async def api_rebind(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
            a, b = body["from_work_id"], body["to_work_id"]
            if any(isinstance(x, bool) or not isinstance(x, int) for x in (a, b)):
                raise ValueError("from_work_id і to_work_id — номери рядків")
            return JSONResponse(await run(svc.rebind, a, b))
        except KeyError as e:
            return _err(e, 404 if "немає" in str(e) else 400)
        except (ValueError, TypeError) as e:
            return _err(e)

    @mcp.custom_route("/api/accept", methods=["POST"])
    @http
    async def api_accept(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
            wid = body.get("work_id")
            if isinstance(wid, bool) or not isinstance(wid, int):
                raise ValueError("work_id — номер рядка")
            return JSONResponse(await run(svc.accept, wid))
        except KeyError as e:
            return _err(e, 404)
        except (ValueError, TypeError) as e:
            return _err(e)

    @mcp.custom_route("/api/abandon", methods=["POST"])
    @http
    async def api_abandon(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
            return JSONResponse(await run(svc.abandon, str(body.get("schedule_id", ""))))
        except KeyError as e:
            return _err(e, 404)
        except ValueError as e:
            return _err(e)

    @mcp.custom_route("/api/commit", methods=["POST"])
    @http
    async def api_commit(req: Request, svc: Service) -> Response:
        try:
            body = await _obj(req)
        except ValueError as e:
            return _err(e)
        rep = await run(svc.commit, str(body.get("schedule_id", "")))
        return JSONResponse(rep, status_code=409 if rep.get("error") else 200)

    return _Guard(mcp.streamable_http_app(**http_options), token)


# ---------------------------------------------------------------- запуск

def find_secret(name: str, dirs: list[str]) -> str | None:
    for d in dirs:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def client_factory_for(dirs: list[str]) -> Callable[[Project], Callable[[], JiraClient]]:
    def per_project(p: Project) -> Callable[[], JiraClient]:
        if not p.has_jira:
            return no_jira_factory(p)

        def make() -> JiraClient:
            path = find_secret(p.secrets, dirs)
            if not path:
                raise JiraError(f"немає файлу облікових даних {p.secrets} для проєкту {p.id}")
            env = load_env_file(path)
            missing = [k for k in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN") if not env.get(k)]
            if missing:
                raise JiraError(f"у {p.secrets} бракує: {', '.join(missing)}")
            return JiraClient(env["JIRA_BASE_URL"], env["JIRA_EMAIL"], env["JIRA_API_TOKEN"],
                              allow_write=p.writes_enabled, keys=p.keys, tz=p.tz, prop_key=p.jira_property)
        return make
    return per_project


def _periodic(hub: Hub, minutes: float, dirs: list[str]):
    while True:
        for pid, svc in hub.services.items():
            if not svc.project.has_jira or not find_secret(svc.project.secrets, dirs):
                continue  # без Jira — читати нічого; без файлу секретів — нема чим
            try:
                r = svc.sync()
                log.info("sync %s: %s worklogs, %s new rows", pid, r["worklogs"], r["new_rows"])
            except Exception as e:  # noqa: BLE001 — фоновий цикл не має падати
                log.warning("sync %s failed: %s", pid, e)
        _time.sleep(minutes * 60)


def _day_closer(hub: Hub, minutes: float, stop: threading.Event | None = None):
    """Закривач днів: такт одразу на старті й далі кожні `minutes` хвилин; наздоганяє пропущені дні."""
    while True:
        for pid, svc in hub.services.items():
            try:
                closed = svc.day_tick()
                if closed:
                    log.info("day close %s: %s", pid, ", ".join(closed))
            except Exception:  # noqa: BLE001 — потік закривача не має вмирати (напр. заблокований meta_set)
                log.exception("day closer tick failed for %s", pid)
        if stop is not None and stop.wait(minutes * 60):
            return
        if stop is None:
            _time.sleep(minutes * 60)


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    token = os.environ.get("CODEINTEL_PROXY_TOKEN", "")
    projects, default = load_projects(os.environ.get("WORKLOG_PROJECTS", "/projects.yaml"))
    dirs = [d for d in os.environ.get("WORKLOG_SECRETS_DIRS", "/run/worklog-secrets").split(":") if d]
    db = Db(os.environ.get("WORKLOG_DB", "/data/worklog.db"))
    hub = Hub(db, projects, default, client_factory_for(dirs))
    for pid, svc in hub.services.items():
        if svc.project.seed:
            n = seedmod.load_if_empty(svc.store, svc.project.seed)
            if any(n.values()):
                log.info("seed %s: %s", pid, n)
        log.info("project %s: keys %s, jira %s, writes %s", pid, ",".join(svc.project.keys),
                 "on" if svc.project.has_jira else "none", "ON" if svc.project.writes_enabled else "off")
    threading.Thread(target=_periodic, args=(hub, float(os.environ.get("WORKLOG_SYNC_MINUTES", "10")), dirs),
                     daemon=True).start()
    if any(s.project.closes_days for s in hub.services.values()):
        threading.Thread(target=_day_closer, args=(hub, float(os.environ.get("WORKLOG_DAYCLOSE_MINUTES", "5"))),
                         daemon=True).start()
    instructions = instructions_from(os.environ.get("WORKLOG_PROJECTS", "/projects.yaml"))
    uvicorn.run(create_app(hub, token, instructions), host="0.0.0.0", port=8813, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
