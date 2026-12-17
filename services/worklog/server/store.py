"""SQLite-сховище worklog: роботи, інтервали, копія ворклогів Jira, розклади, зіставлення.
Усе — в межах проєкту: Db — зʼєднання й міграції, Store — вигляд одного проєкту (Db.project).

Час у базі — UTC, рядком (порівнюваний як рядок). Інтервали робіт — єдиний формат `YYYY-MM-DDTHH:MM:SS.ffffffZ`
(завжди 6 цифр: «…:00Z» і «…:00.5Z» інакше впорядковуються неправильно); решта таблиць (Jira, розклади,
стендапи) — `YYYY-MM-DDTHH:MM:SSZ`. Наївний час на вході —
Europe/Warsaw. Перед кожною міграцією схеми наявної бази робиться копія файлу.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable

from scheduler import TZ

MIGRATIONS: list[list[str]] = [
    [
        """CREATE TABLE IF NOT EXISTS works(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project TEXT NOT NULL,
            tickets TEXT NOT NULL DEFAULT '[]',
            description TEXT NOT NULL DEFAULT '',
            minutes_override INTEGER,
            estimate INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL,
            hint_key TEXT,
            hint_started TEXT,
            created_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS intervals(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_id INTEGER NOT NULL REFERENCES works(id),
            start_utc TEXT NOT NULL,
            end_utc TEXT)""",
        "CREATE INDEX IF NOT EXISTS works_project ON works(project)",
        "CREATE INDEX IF NOT EXISTS intervals_work ON intervals(work_id)",
        """CREATE TABLE IF NOT EXISTS jira_worklogs(
            project TEXT NOT NULL,
            id TEXT NOT NULL,
            issue_key TEXT NOT NULL,
            started_utc TEXT NOT NULL,
            seconds INTEGER NOT NULL,
            comment TEXT NOT NULL DEFAULT '',
            prop_row_id INTEGER,
            prop_schedule_id TEXT,
            prop_seq INTEGER,
            synced_at TEXT NOT NULL,
            PRIMARY KEY(project, id))""",
        "CREATE INDEX IF NOT EXISTS jira_worklogs_started ON jira_worklogs(project, started_utc)",
        """CREATE TABLE IF NOT EXISTS matches(
            project TEXT NOT NULL,
            worklog_id TEXT NOT NULL,
            work_id INTEGER NOT NULL REFERENCES works(id),
            PRIMARY KEY(project, worklog_id))""",
        """CREATE TABLE IF NOT EXISTS schedules(
            id TEXT PRIMARY KEY,
            project TEXT NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            committed_at TEXT)""",
        """CREATE TABLE IF NOT EXISTS expected(
            schedule_id TEXT NOT NULL REFERENCES schedules(id),
            seq INTEGER NOT NULL,
            row_id INTEGER NOT NULL,
            issue_key TEXT NOT NULL,
            started_utc TEXT NOT NULL,
            seconds INTEGER NOT NULL,
            covers_min INTEGER NOT NULL,
            PRIMARY KEY(schedule_id, seq))""",
        "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    ],
    [  # v2: автоматична привʼязка ворклогу до дзеркала (переоцінюється) проти ручної (людина)
        "ALTER TABLE matches ADD COLUMN auto INTEGER NOT NULL DEFAULT 0",
        # у v1 автоматичну привʼязку від ручної не відрізнити — консервативно всі наявні вважаються ручними
    ],
    [  # v3: «Прийняти як у Jira» для рядка без записів сервісу — надлишок покриття не є розбіжністю
        "ALTER TABLE works ADD COLUMN accepted INTEGER NOT NULL DEFAULT 0",
    ],
    [  # v4: зовнішні ворклоги, зараховані як «вмістити» (рядок покрито повністю)
        "ALTER TABLE matches ADD COLUMN fit INTEGER NOT NULL DEFAULT 0",
    ],
    [  # v5: стендапи (чернетки з Jira, ручна правка, імпорт)
        """CREATE TABLE IF NOT EXISTS standups(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project TEXT NOT NULL,
            standup_date TEXT NOT NULL,
            logged_date TEXT,
            title TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL,
            source_ref TEXT,
            text TEXT NOT NULL,
            generated_text TEXT,
            edited INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS standups_project_date ON standups(project, standup_date)",
        "CREATE UNIQUE INDEX IF NOT EXISTS standups_auto ON standups(project, logged_date) WHERE source = 'auto'",
        "CREATE UNIQUE INDEX IF NOT EXISTS standups_import ON standups(project, source_ref) WHERE source = 'import'",
    ],
    [  # v6: закриття днів (DESIGN 29.11.2026) і єдиний формат часу інтервалів «…SS.ffffffZ» для всіх проєктів
        """CREATE TABLE IF NOT EXISTS day_closes(
            project TEXT NOT NULL,
            day TEXT NOT NULL,
            state TEXT NOT NULL,
            algo INTEGER NOT NULL,
            input_hash TEXT NOT NULL,
            snapshot TEXT NOT NULL,
            previous TEXT,
            standup_id INTEGER,
            closed_at TEXT NOT NULL,
            reopened_at TEXT,
            PRIMARY KEY(project, day))""",
        """CREATE TABLE IF NOT EXISTS day_close_log(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project TEXT NOT NULL,
            day TEXT NOT NULL,
            action TEXT NOT NULL,
            reason TEXT,
            at TEXT NOT NULL,
            via TEXT NOT NULL)""",
        "CREATE UNIQUE INDEX IF NOT EXISTS standups_day ON standups(project, logged_date) WHERE source = 'day'",
        "CREATE INDEX IF NOT EXISTS intervals_start ON intervals(start_utc)",
        # час у базі порівнюється рядком (ORDER BY start_utc, max(end_utc)): формат мусить бути єдиним
        "UPDATE intervals SET start_utc = substr(start_utc, 1, 19) || '.000000Z' WHERE length(start_utc) = 20",
        "UPDATE intervals SET end_utc = substr(end_utc, 1, 19) || '.000000Z'"
        " WHERE end_utc IS NOT NULL AND length(end_utc) = 20",
    ],
    [  # v7: опис тікета від тімліда — текст стендапу мовою менеджера (рішення власника 11.12.2026)
        """CREATE TABLE IF NOT EXISTS ticket_briefs(
            project TEXT NOT NULL,
            key TEXT NOT NULL,
            short TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL,
            group_with TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(project, key))""",
    ],
]

_TICKET = re.compile(r"^(?:([A-Za-z][A-Za-z0-9]{1,9})-)?([0-9]{1,7})$")


def normalize_ticket(t: str, keys: tuple[str, ...] = ("DEMO",), digits: int = 0) -> str:
    """«399» → «<перший ключ>-399»; «demo-07» → «DEMO-7»; ключ поза keys — ValueError.

    digits — ширина номера з нулями попереду (проєкт без Jira, напр. SMP-01): «smp-1» → «SMP-01».
    Канонічна форма одна, тож «SMP-1» і «SMP-01» — та сама задача; номер 0 — не задача."""
    m = _TICKET.match((t or "").strip())
    key = (m.group(1) or keys[0]).upper() if m else None
    if not m or key not in keys or int(m.group(2)) == 0:
        raise ValueError(f"тікет має бути {"/".join(keys)}-<номер>: {t!r}")
    return f"{key}-{str(int(m.group(2))).zfill(digits)}"


def to_utc_str(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_dt(s: str, tz=TZ) -> datetime:
    """ISO-рядок → aware datetime; наївний час — у поясі tz (проєкту)."""
    s = s.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt


def to_utc_us(dt: datetime) -> str:
    """Формат інтервалів робіт: завжди 6 цифр дробової частини (порядок рядків = порядок моментів)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def from_utc_str(s: str) -> datetime:
    """Читає обидва формати: «…SSZ» (Jira, розклади, стендапи) і «…SS.ffffffZ» (інтервали робіт)."""
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ" if "." in s else "%Y-%m-%dT%H:%M:%SZ"
    return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)


class _Result:
    """Результат запиту, вичитаний повністю під замком: курсор не живе між потоками."""

    def __init__(self, rows: list, lastrowid, rowcount: int):
        self._rows, self.lastrowid, self.rowcount = rows, lastrowid, rowcount

    def fetchall(self) -> list:
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _Serialized:
    """Одне зʼєднання SQLite на всі потоки сервісу, кожен запит — під спільним замком.

    Без цього потоки запитів (сторінка, MCP) і фонова синхронізація ділили курсори й кеш підготовлених
    операторів одного зʼєднання без серіалізації; 19.11.2026 так отримано «database disk image is malformed»
    під час синхронізації (файл при цьому цілий — integrity_check ok)."""

    def __init__(self, conn: sqlite3.Connection, lock):
        self.conn, self.lock = conn, lock

    def execute(self, sql: str, args=()) -> _Result:
        with self.lock:
            c = self.conn.execute(sql, args)
            return _Result(c.fetchall(), c.lastrowid, c.rowcount)

    def close(self):
        with self.lock:
            self.conn.close()


class Db:
    """Зʼєднання SQLite, міграції (з копією файлу перед міграцією наявної бази), спільний замок."""

    def __init__(self, path: str, clock: Callable[[], datetime] | None = None):
        self.path = path
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = threading.RLock()
        self._depth = 0
        existed = os.path.exists(path) and os.path.getsize(path) > 0
        conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        self.db = _Serialized(conn, self.lock)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self._migrate(existed)

    def close(self):
        self.db.close()

    def project(self, pid: str, tz=TZ, keys: tuple[str, ...] = ("DEMO",), since: date | None = None,
                digits: int = 0, precision: str = "second") -> "Store":
        return Store(self, pid, tz, keys, since, digits, precision)

    def _version(self) -> int:
        try:
            r = self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        except sqlite3.OperationalError:
            return 0
        return int(r[0]) if r else 0

    def _migrate(self, existed: bool):
        cur = self._version()
        if cur >= len(MIGRATIONS):
            return
        if existed and cur > 0:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            stamp = self.clock().strftime("%Y%m%dT%H%M%SZ")
            shutil.copy2(self.path, f"{self.path}.bak-v{cur}-{stamp}")
        for v in range(cur, len(MIGRATIONS)):
            with self.tx():
                for sql in MIGRATIONS[v]:
                    self.db.execute(sql)
                self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                                (str(v + 1),))

    def tx(self):
        db = self

        class _Tx:
            """Реентерабельна: вкладена транзакція — частина зовнішньої (атомарний seed тощо)."""

            def __enter__(self):
                db.lock.acquire()
                db._depth += 1
                if db._depth == 1:
                    db.db.execute("BEGIN IMMEDIATE")

            def __exit__(self, et, ev, tb):
                try:
                    db._depth -= 1
                    if db._depth == 0:
                        db.db.execute("ROLLBACK" if et else "COMMIT")
                finally:
                    db.lock.release()
                return False

        return _Tx()

    def meta_get(self, key: str) -> str | None:
        with self.lock:
            r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def meta_set(self, key: str, value: str):
        with self.tx():
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, value))

    def q(self, sql: str, args=()) -> list:
        with self.lock:
            return self.db.execute(sql, args).fetchall()


class Store:
    """Дані одного проєкту. Кожен запит фільтрується за project; між проєктами нічого не видно."""

    def __init__(self, dbo: Db, project: str, tz=TZ, keys: tuple[str, ...] = ("DEMO",), since: date | None = None,
                 digits: int = 0, precision: str = "second"):
        self.dbo, self.project, self.tz, self.keys, self.since = dbo, project, tz, tuple(keys), since
        self.digits = digits
        self.precision = precision   # second | microsecond — точність часу work_start/work_stop (інтервали)
        self.db, self.clock, self.lock = dbo.db, dbo.clock, dbo.lock

    def close(self):
        self.dbo.close()

    def tx(self):
        return self.dbo.tx()

    def norm(self, t: str) -> str:
        return normalize_ticket(t, self.keys, self.digits)

    def meta_get(self, key: str) -> str | None:
        return self.dbo.meta_get(f"{self.project}:{key}")

    def meta_set(self, key: str, value: str):
        self.dbo.meta_set(f"{self.project}:{key}", value)

    def _now(self) -> str:
        return to_utc_str(self.clock())

    def _iv_moment(self, dt: datetime) -> datetime:
        """Момент запису інтервалу (UTC) за точністю проєкту: second — мікросекунди відкинуто (той самий момент,
        що й до єдиного формату), microsecond — як є."""
        dt = dt.astimezone(timezone.utc)
        return dt.replace(microsecond=0) if self.precision == "second" else dt

    def _now_iv(self) -> str:
        return to_utc_us(self._iv_moment(self.clock()))

    # ---- закриті дні: заборона записів у минуле ----
    def _local_days(self, s: datetime, e: datetime) -> tuple[date, date]:
        """Місцеві дати першої й останньої миті напіввідкритого інтервалу [s, e)."""
        return s.astimezone(self.tz).date(), (e - timedelta(microseconds=1)).astimezone(self.tz).date()

    def _closed_between(self, a: date, b: date) -> list[str]:
        return [r[0] for r in self.db.execute(
            "SELECT day FROM day_closes WHERE project=? AND state='closed' AND day>=? AND day<=? ORDER BY day",
            (self.project, a.isoformat(), b.isoformat())).fetchall()]

    @staticmethod
    def _closed_msg(day: str) -> str:
        return (f"день {day} закрито: спершу day_reopen(day='{day}', reason=…), потім правка, потім "
                f"day_close(day='{day}')")

    def _check_not_closed(self, ranges: list[tuple[datetime, datetime]]) -> None:
        for s, e in ranges:
            a, b = self._local_days(s, e)
            closed = self._closed_between(a, b)
            if closed:
                raise ValueError(self._closed_msg(closed[0]))

    def _check_open_stop_not_closed(self, start: datetime, stop: datetime) -> None:
        """Кінець відкритого запису минулим моментом змінює кожен закритий день від дня кінця й далі (там запис
        був у знімку як «відкритий на кінець дня»)."""
        first = max(start.astimezone(self.tz).date(), stop.astimezone(self.tz).date())
        closed = self._closed_between(first, date.max)
        if closed:
            raise ValueError(self._closed_msg(closed[0]))

    def _require(self, work_id: int):
        if not self.db.execute("SELECT 1 FROM works WHERE id=? AND project=?", (work_id, self.project)).fetchone():
            raise KeyError(f"роботи {work_id} немає")

    # ---- works ----
    def create_work(self, tickets: list[str], description: str, source: str, minutes: int | None = None,
                    estimate: bool = False, hint_key: str | None = None, hint_started: str | None = None) -> int:
        tickets = [self.norm(t) for t in tickets]
        with self.tx():
            c = self.db.execute(
                "INSERT INTO works(project, tickets, description, minutes_override, estimate, source, hint_key,"
                " hint_started, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (self.project, json.dumps(tickets), description or "", minutes, int(estimate), source, hint_key,
                 hint_started, self._now()))
            return c.lastrowid

    def work_start(self, tickets: list[str], description: str | None, work_id: int | None = None) -> int:
        tickets = [self.norm(t) for t in tickets or []]
        if work_id is None and not tickets:
            raise ValueError("потрібен щонайменше один тікет; робота без тікета — work_add з тікетами пачки")
        with self.tx():
            if work_id is None:
                work_id = self.db.execute(
                    "INSERT INTO works(project, tickets, description, source, created_at) VALUES(?,?,?,?,?)",
                    (self.project, json.dumps(tickets), description or "", "mcp", self._now())).lastrowid
            else:
                self._require(work_id)
                if self.db.execute("SELECT 1 FROM intervals WHERE work_id=? AND end_utc IS NULL",
                                   (work_id,)).fetchone():
                    raise ValueError(f"робота {work_id} вже має відкритий інтервал")
                if tickets:
                    self.db.execute("UPDATE works SET tickets=? WHERE id=?", (json.dumps(tickets), work_id))
                if description:
                    self.db.execute("UPDATE works SET description=? WHERE id=?", (description, work_id))
            self.db.execute("INSERT INTO intervals(work_id, start_utc) VALUES(?, ?)", (work_id, self._now_iv()))
        return work_id

    def work_stop(self, work_id: int, description: str | None = None, end: str | None = None,
                  refuse_closed: bool = False) -> datetime:
        """Закрити відкритий інтервал: «зараз» (з точністю проєкту) або минулим моментом `end` (місцевий час
        проєкту чи зі зсувом; start < end ≤ зараз) — спосіб виправити забутий запис, не вигадуючи годин.
        refuse_closed — кінець у закритому дні відмовляється. Повертає записаний кінець (UTC, aware)."""
        with self.tx():
            self._require(work_id)
            r = self.db.execute("SELECT id, start_utc FROM intervals WHERE work_id=? AND end_utc IS NULL",
                                (work_id,)).fetchone()
            if not r:
                raise ValueError(f"у роботи {work_id} немає відкритого інтервалу")
            now = self.clock()
            start = from_utc_str(r[1])
            if end is None:
                stop = self._iv_moment(now)
            else:
                stop = self._iv_moment(parse_dt(end, self.tz))
                if not start < stop <= now.astimezone(timezone.utc):
                    raise ValueError(f"кінець {end} має бути пізніше за початок запису "
                                     f"({start.astimezone(self.tz):%Y-%m-%d %H:%M:%S}) і не пізніше за «зараз»")
                if refuse_closed:
                    self._check_open_stop_not_closed(start, stop)
            self.db.execute("UPDATE intervals SET end_utc=? WHERE id=?", (to_utc_us(stop), r[0]))
            # години правили вручну — новий інтервал додається до них, а не губиться
            added = round(((now if end is None else stop) - start).total_seconds() / 60)
            self.db.execute("UPDATE works SET minutes_override = minutes_override + ? WHERE id=?"
                            " AND minutes_override IS NOT NULL", (max(0, added), work_id))
            if description:
                self.db.execute("UPDATE works SET description=? WHERE id=?", (description, work_id))
            return stop

    def work_add(self, tickets: list[str], intervals: list[tuple[str, str]], description: str,
                 minutes: int | None = None, estimate: bool = False, source: str = "mcp",
                 hint_key: str | None = None, hint_started: str | None = None,
                 refuse_closed: bool = False) -> int:
        parsed = []
        for a, b in intervals:
            s, e = parse_dt(a, self.tz), parse_dt(b, self.tz)
            if e <= s:
                raise ValueError(f"кінець інтервалу не пізніше початку: {a} – {b}")
            parsed.append((self._iv_moment(s), self._iv_moment(e)))
        tickets = [self.norm(t) for t in tickets]
        with self.tx():
            if refuse_closed:   # у тій самій транзакції, що й запис: гонитви із закривачем немає
                self._check_not_closed(parsed)
            wid = self.db.execute(
                "INSERT INTO works(project, tickets, description, minutes_override, estimate, source, hint_key,"
                " hint_started, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (self.project, json.dumps(tickets), description or "", minutes, int(estimate), source, hint_key,
                 hint_started, self._now())).lastrowid
            for s, e in parsed:
                self.db.execute("INSERT INTO intervals(work_id, start_utc, end_utc) VALUES(?,?,?)",
                                (wid, to_utc_us(s), to_utc_us(e)))
        return wid

    def update_work(self, work_id: int, minutes: int | None = None, description: str | None = None,
                    tickets: list[str] | None = None) -> None:
        with self.tx():
            self._require(work_id)
            if minutes is not None:
                if minutes < 0:
                    raise ValueError("години не можуть бути відʼємні")
                self.db.execute("UPDATE works SET minutes_override=?, estimate=0 WHERE id=?", (minutes, work_id))
                # відкритий інтервал уже врахований у показаних годинах: закрити його зараз і відкрити
                # новий, щоб стоп додав лише час після правки
                r = self.db.execute("SELECT id FROM intervals WHERE work_id=? AND end_utc IS NULL", (work_id,)).fetchone()
                if r:
                    now = self._now_iv()
                    self.db.execute("UPDATE intervals SET end_utc=? WHERE id=?", (now, r[0]))
                    self.db.execute("INSERT INTO intervals(work_id, start_utc) VALUES(?, ?)", (work_id, now))
            if description is not None:
                self.db.execute("UPDATE works SET description=? WHERE id=?", (description, work_id))
            if tickets is not None:
                self.db.execute("UPDATE works SET tickets=? WHERE id=?",
                                (json.dumps([self.norm(t) for t in tickets]), work_id))

    def _work_dict(self, r) -> dict:
        ivs = [dict(x) for x in self.db.execute(
            "SELECT start_utc, end_utc FROM intervals WHERE work_id=? ORDER BY start_utc", (r["id"],))]
        return {"id": r["id"], "tickets": json.loads(r["tickets"]), "description": r["description"],
                "minutes_override": r["minutes_override"], "estimate": bool(r["estimate"]),
                "source": r["source"], "hint_key": r["hint_key"], "hint_started": r["hint_started"],
                "accepted": bool(r["accepted"]),
                "intervals": ivs}

    def get_work(self, work_id: int) -> dict:
        with self.lock:
            r = self.db.execute("SELECT * FROM works WHERE id=? AND project=?", (work_id, self.project)).fetchone()
            if not r:
                raise KeyError(f"роботи {work_id} немає")
            return self._work_dict(r)

    def list_works(self) -> list[dict]:
        with self.lock:
            return [self._work_dict(r) for r in
                    self.db.execute("SELECT * FROM works WHERE project=? ORDER BY id", (self.project,)).fetchall()]

    def pre_since_minutes(self, w: dict) -> int:
        """Хвилини роботи до since проєкту (до обліку — сервіс їх не логує). Години правлено вручну —
        та сама частка від них, що й в інтервалах."""
        if not self.since or not w["intervals"]:
            return 0
        edge = datetime.combine(self.since, time(0), self.tz).astimezone(timezone.utc)
        now = self.clock()
        before = total = 0.0
        for iv in w["intervals"]:
            s = from_utc_str(iv["start_utc"])
            e = from_utc_str(iv["end_utc"]) if iv["end_utc"] else now
            total += max(0.0, (e - s).total_seconds())
            before += max(0.0, (min(e, edge) - s).total_seconds())
        if not before:
            return 0
        m = self.work_minutes(w)
        return min(m, round(m * before / total)) if total else 0

    def work_minutes(self, w: dict) -> int:
        if w["minutes_override"] is not None:
            return int(w["minutes_override"])
        now = self.clock()
        total = 0.0
        for iv in w["intervals"]:
            end = from_utc_str(iv["end_utc"]) if iv["end_utc"] else now
            total += max(0.0, (end - from_utc_str(iv["start_utc"])).total_seconds() / 60)
        return int(round(total))

    # ---- Jira copy ----
    def replace_jira_worklogs(self, rows: list[dict], since_utc: str | None, keys: list[str] | None = None) -> None:
        """Замінити копію ворклогів від since_utc (усіх або лише тікетів keys) на свіжо прочитане."""
        with self.tx():
            if keys is None and since_utc is None:
                self.db.execute("DELETE FROM jira_worklogs WHERE project=?", (self.project,))
            elif keys is None:
                self.db.execute("DELETE FROM jira_worklogs WHERE project=? AND started_utc >= ?",
                                (self.project, since_utc))
            else:
                for k in keys:
                    self.db.execute("DELETE FROM jira_worklogs WHERE project=? AND started_utc >= ? AND issue_key=?",
                                    (self.project, since_utc, k))
            now = self._now()
            for w in rows:
                p = w.get("prop") or {}
                self.db.execute(
                    "INSERT OR REPLACE INTO jira_worklogs(project, id, issue_key, started_utc, seconds, comment,"
                    " prop_row_id, prop_schedule_id, prop_seq, synced_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (self.project, str(w["id"]), w["issue_key"], w["started_utc"], int(w["seconds"]),
                     w.get("comment", ""), p.get("row_id"), p.get("schedule_id"), p.get("seq"), now))

    def jira_worklogs(self) -> list[dict]:
        return [dict(r) for r in self.dbo.q(
            "SELECT * FROM jira_worklogs WHERE project=? ORDER BY started_utc, id", (self.project,))]

    def set_match(self, worklog_id: str, work_id: int | None, auto: bool = False, fit: bool = False) -> None:
        """auto=True — привʼязка сервісу до дзеркала (переоцінюється); False — рішення людини (остаточне).
        fit=True — ворклог зараховано рядку як «вмістити» (разом зі своїми — покриває рядок повністю)."""
        with self.tx():
            if work_id is None:
                self.db.execute("DELETE FROM matches WHERE project=? AND worklog_id=?", (self.project, worklog_id))
            else:
                self._require(work_id)
                self.db.execute("INSERT OR REPLACE INTO matches(project, worklog_id, work_id, auto, fit)"
                                " VALUES(?,?,?,?,?)", (self.project, worklog_id, work_id, int(auto), int(fit)))

    def fit_matches(self) -> dict[str, int]:
        return {r[0]: r[1] for r in self.dbo.q(
            "SELECT worklog_id, work_id FROM matches WHERE project=? AND fit=1", (self.project,))}

    def mark_logged(self, work_id: int, worklog_ids: list[str]) -> None:
        """Зарахувати зовнішні ворклоги рядку як «вмістити»: ручна (остаточна) привʼязка, рядок покрито
        повністю, поки всі ці ворклоги є в Jira. Ворклоги мають бути в копії Jira проєкту і на тікетах рядка."""
        with self.tx():
            w = self.get_work(work_id)
            if not worklog_ids:
                raise ValueError("потрібен щонайменше один worklog_id")
            have = {x["id"]: x for x in self.jira_worklogs()}
            for wid in worklog_ids:
                x = have.get(str(wid))
                if x is None:
                    raise ValueError(f"ворклогу {wid} немає в копії Jira проєкту — спершу перечитайте Jira")
                if x["issue_key"] not in w["tickets"]:
                    raise ValueError(f"ворклог {wid} на {x['issue_key']}, а рядок #{work_id} — на {', '.join(w['tickets'])}")
            for wid in worklog_ids:
                self.set_match(str(wid), work_id, fit=True)

    def matches(self, auto: bool | None = False) -> dict[str, int]:
        """auto=False — лише ручні; True — лише автоматичні; None — усі."""
        q = "SELECT worklog_id, work_id FROM matches WHERE project=?" + ("" if auto is None else " AND auto=?")
        args = (self.project,) if auto is None else (self.project, int(auto))
        return {r[0]: r[1] for r in self.dbo.q(q, args)}

    def set_accepted(self, work_id: int) -> None:
        with self.tx():
            self._require(work_id)
            self.db.execute("UPDATE works SET accepted=1 WHERE id=?", (work_id,))

    def delete_jira_row(self, work_id: int) -> None:
        """Прибрати автостворений рядок source=jira (його ворклог зник або перевʼязаний)."""
        with self.tx():
            if not self.db.execute("SELECT 1 FROM works WHERE id=? AND project=? AND source='jira'",
                                   (work_id, self.project)).fetchone():
                raise KeyError(f"рядка з Jira #{work_id} немає")
            self.db.execute("DELETE FROM matches WHERE project=? AND work_id=?", (self.project, work_id))
            self.db.execute("DELETE FROM intervals WHERE work_id=?", (work_id,))
            self.db.execute("DELETE FROM works WHERE id=?", (work_id,))

    def delete_drafts_before(self, utc: str) -> None:
        with self.tx():
            old = "SELECT id FROM schedules WHERE project=? AND status='draft' AND created_at < ?"
            self.db.execute(f"DELETE FROM expected WHERE schedule_id IN ({old})", (self.project, utc))
            self.db.execute(f"DELETE FROM schedules WHERE id IN ({old})", (self.project, utc))

    def revert_to_draft(self, sid: str) -> None:
        """Розклад, з якого нічого не записано: назад у чернетку без очікуваних записів."""
        with self.tx():
            if not self.db.execute("SELECT 1 FROM schedules WHERE id=? AND project=?", (sid, self.project)).fetchone():
                raise KeyError(f"розкладу {sid} немає")
            self.db.execute("DELETE FROM expected WHERE schedule_id=?", (sid,))
            self.db.execute("UPDATE schedules SET status='draft', committed_at=NULL WHERE id=?", (sid,))

    # ---- schedules ----
    def save_schedule(self, sid: str, payload: dict) -> None:
        with self.tx():
            self.db.execute("INSERT INTO schedules(id, project, payload, status, created_at) VALUES(?,?,?,?,?)",
                            (sid, self.project, json.dumps(payload), "draft", self._now()))

    def get_schedule(self, sid: str) -> dict | None:
        rows = self.dbo.q("SELECT * FROM schedules WHERE id=? AND project=?", (sid, self.project))
        if not rows:
            return None
        r = rows[0]
        return {"id": r["id"], "payload": json.loads(r["payload"]), "status": r["status"],
                "created_at": r["created_at"], "committed_at": r["committed_at"]}

    def set_schedule_status(self, sid: str, status: str) -> None:
        with self.tx():
            self.db.execute("UPDATE schedules SET status=?, committed_at=? WHERE id=? AND project=?",
                            (status, self._now() if status in ("committing", "done", "failed", "abandoned", "mismatch") else None, sid,
                             self.project))

    def add_expected(self, sid: str, entries: list[dict]) -> None:
        if self.get_schedule(sid) is None:
            raise KeyError(f"розкладу {sid} немає")
        with self.tx():
            for e in entries:
                self.db.execute(
                    "INSERT OR IGNORE INTO expected(schedule_id, seq, row_id, issue_key, started_utc, seconds,"
                    " covers_min) VALUES(?,?,?,?,?,?,?)",
                    (sid, e["seq"], e["row_id"], e["issue_key"], e["started_utc"], e["seconds"], e["covers_min"]))

    def update_expected(self, sid: str, seq: int, started_utc: str, seconds: int) -> None:
        """Перерозподіл дня змінив записаний ворклог (PUT): очікуване — новий started і тривалість;
        covers_min групи лишається, тож рядок і далі покритий повністю (як у «вмістити»)."""
        with self.tx():
            cur = self.db.execute("UPDATE expected SET started_utc=?, seconds=? WHERE schedule_id=? AND seq=?"
                                  " AND schedule_id IN (SELECT id FROM schedules WHERE project=?)",
                                  (started_utc, int(seconds), sid, int(seq), self.project))
            if cur.rowcount != 1:
                raise KeyError(f"очікуваного запису {sid}/{seq} немає")

    def schedules(self, statuses: tuple[str, ...]) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        return [{"id": r["id"], "payload": json.loads(r["payload"]), "status": r["status"],
                 "created_at": r["created_at"], "committed_at": r["committed_at"]}
                for r in self.dbo.q(f"SELECT * FROM schedules WHERE project=? AND status IN ({marks})"
                                    " ORDER BY created_at, id", (self.project, *statuses))]

    def expected(self) -> list[dict]:
        return [dict(r) for r in self.dbo.q(
            "SELECT e.* FROM expected e JOIN schedules s ON s.id = e.schedule_id"
            " WHERE s.project=? AND s.status IN ('committing', 'done', 'failed', 'abandoned', 'mismatch') ORDER BY e.schedule_id, e.seq",
            (self.project,))]


    # ---- стендапи ----
    def _standup(self, r) -> dict:
        return {k: r[k] for k in ("id", "standup_date", "logged_date", "title", "source", "source_ref", "text",
                                  "created_at", "updated_at")} | {"edited": bool(r["edited"]),
                                                                 "has_generated": r["generated_text"] is not None}

    def standup_list(self) -> list[dict]:
        return [self._standup(r) for r in self.dbo.q(
            "SELECT * FROM standups WHERE project=? ORDER BY standup_date DESC, id DESC", (self.project,))]

    def standup_get(self, sid: int) -> dict:
        rows = self.dbo.q("SELECT * FROM standups WHERE id=? AND project=?", (sid, self.project))
        if not rows:
            raise KeyError(f"стендапу {sid} немає")
        return self._standup(rows[0])

    def standup_save(self, sid: int, text: str, title: str | None = None) -> dict:
        """Ручна правка: текст як є, позначка «правлено вручну» — автоформування його більше не чіпає.
        Непорожній title замінює назву; порожній / None — назва лишається."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("текст стендапу порожній")
        with self.tx():
            self.standup_get(sid)
            self.db.execute("UPDATE standups SET text=?, edited=1, updated_at=? WHERE id=?", (text, self._now(), sid))
            if isinstance(title, str) and title.strip():
                self.db.execute("UPDATE standups SET title=? WHERE id=?", (title.strip(), sid))
        return self.standup_get(sid)

    def standup_create(self, standup_date: str, text: str, title: str = "") -> dict:
        """Новий стендап, написаний руками (агентом чи людиною)."""
        date.fromisoformat(standup_date)
        if not isinstance(text, str) or not text.strip():
            raise ValueError("текст стендапу порожній")
        with self.tx():
            sid = self.db.execute(
                "INSERT INTO standups(project, standup_date, title, source, text, edited, created_at, updated_at)"
                " VALUES(?,?,?,?,?,1,?,?)", (self.project, standup_date, title, "manual", text, self._now(),
                                             self._now())).lastrowid
        return self.standup_get(sid)

    def standup_for_logged(self, logged_date: str) -> dict | None:
        rows = self.dbo.q("SELECT * FROM standups WHERE project=? AND logged_date=? AND source IN ('auto', 'import', 'manual')"
                          " ORDER BY id LIMIT 1",
                          (self.project, logged_date))
        return self._standup(rows[0]) if rows else None

    def standup_on(self, standup_date: str) -> list[dict]:
        return [self._standup(r) for r in self.dbo.q(
            "SELECT * FROM standups WHERE project=? AND standup_date=? AND source != 'day'",
            (self.project, standup_date))]

    def standup_put_auto(self, logged_date: str, standup_date: str, text: str, force: bool = False) -> dict:
        """Чернетка з Jira за день logged_date. Правлений вручну текст не перезаписується, хіба force=True
        (явна кнопка «перегенерувати» з підтвердженням); згенерований текст зберігається завжди."""
        now = self._now()
        with self.tx():
            cur = self.dbo.q("SELECT * FROM standups WHERE project=? AND logged_date=? AND source='auto'",
                             (self.project, logged_date))
            if not cur:
                sid = self.db.execute(
                    "INSERT INTO standups(project, standup_date, logged_date, title, source, text, generated_text,"
                    " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (self.project, standup_date, logged_date, "чернетка з Jira", "auto", text, text, now, now)).lastrowid
            else:
                sid = cur[0]["id"]
                if cur[0]["edited"] and not force:
                    self.db.execute("UPDATE standups SET generated_text=? WHERE id=?", (text, sid))
                else:
                    self.db.execute("UPDATE standups SET text=?, generated_text=?, edited=0, standup_date=?,"
                                    " updated_at=? WHERE id=?", (text, text, standup_date, now, sid))
        return self.standup_get(sid)

    def standup_import(self, standup_date: str, title: str, text: str, source_ref: str) -> tuple[dict, bool]:
        """Імпорт наявного звіту: текст без змін; повторний імпорт того самого файлу — без дубля."""
        date.fromisoformat(standup_date)
        with self.tx():
            cur = self.dbo.q("SELECT id FROM standups WHERE project=? AND source='import' AND source_ref=?",
                             (self.project, source_ref))
            if cur:
                return self.standup_get(cur[0]["id"]), False
            sid = self.db.execute(
                "INSERT INTO standups(project, standup_date, title, source, source_ref, text, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?)", (self.project, standup_date, title, "import", source_ref, text,
                                             self._now(), self._now())).lastrowid
        return self.standup_get(sid), True

    # ---- описи тікетів від тімліда (текст стендапу мовою менеджера) ----
    @staticmethod
    def _brief(r) -> dict:
        return {k: r[k] for k in ("key", "short", "text", "group_with", "updated_at")}

    def _key_order(self, k: str) -> tuple:
        p, _, n = k.partition("-")
        return p, int(n) if n.isdigit() else 0

    def brief_set(self, key: str, text: str, short: str = "", group_with: str | None = None) -> dict:
        """Записати опис тікета (upsert: усі поля замінюються). group_with — ключ ведучого тікета групи: у стендапі
        тікет іде рядком ведучого. Ланцюжків немає: ведучий сам не учасник, учасник не веде інших."""
        key = self.norm(key)
        if not isinstance(text, str) or not text.strip():
            raise ValueError("опис тікета порожній")
        lead = self.norm(group_with) if isinstance(group_with, str) and group_with.strip() else None
        with self.tx():
            if lead:
                if lead == key:
                    raise ValueError(f"{key} не може групуватись сам із собою")
                r = self.db.execute("SELECT group_with FROM ticket_briefs WHERE project=? AND key=?",
                                    (self.project, lead)).fetchone()
                if r and r[0]:
                    raise ValueError(f"{lead} сам іде в групі {r[0]}: вкажи group_with={r[0]}")
                led = self.db.execute("SELECT key FROM ticket_briefs WHERE project=? AND group_with=? ORDER BY key",
                                      (self.project, key)).fetchall()
                if led:
                    raise ValueError(f"{key} веде групу ({', '.join(x[0] for x in led)}) — учасником бути не може")
            self.db.execute(
                "INSERT INTO ticket_briefs(project, key, short, text, group_with, updated_at) VALUES(?,?,?,?,?,?)"
                " ON CONFLICT(project, key) DO UPDATE SET short=excluded.short, text=excluded.text,"
                " group_with=excluded.group_with, updated_at=excluded.updated_at",
                (self.project, key, (short or "").strip(), text.strip(), lead, self._now()))
        return self.brief_get([key])[0]

    def brief_get(self, keys: list[str]) -> list[dict]:
        """Описи названих тікетів (невідомі — пропущені), за номером. Порожній список — усі описи проєкту."""
        if not keys:
            return sorted(self.briefs().values(), key=lambda b: self._key_order(b["key"]))
        want = {self.norm(k) for k in keys}
        have = self.briefs()
        return [have[k] for k in sorted(want, key=self._key_order) if k in have]

    def briefs(self) -> dict[str, dict]:
        return {r["key"]: self._brief(r) for r in self.dbo.q("SELECT * FROM ticket_briefs WHERE project=?",
                                                             (self.project,))}


    # ---- закриття днів (DESIGN 29.11.2026) ----
    def intervals_overlapping(self, a: datetime, b: datetime) -> list[dict]:
        """Інтервали робіт проєкту, що перетинають [a, b) (UTC). Порівняння рядками коректне: формат єдиний."""
        sa, sb = to_utc_us(a), to_utc_us(b)
        return [dict(r) for r in self.db.execute(
            "SELECT w.id AS work_id, w.tickets, w.description, w.estimate, w.minutes_override,"
            " i.start_utc, i.end_utc FROM intervals i JOIN works w ON w.id = i.work_id"
            " WHERE w.project=? AND i.start_utc < ? AND (i.end_utc IS NULL OR i.end_utc > ?)"
            " ORDER BY i.start_utc, i.id", (self.project, sb, sa)).fetchall()]

    def day_row(self, day: str) -> dict | None:
        rows = self.dbo.q("SELECT * FROM day_closes WHERE project=? AND day=?", (self.project, day))
        return self._day(rows[0]) if rows else None

    def _day(self, r) -> dict:
        return {"day": r["day"], "state": r["state"], "algo": r["algo"], "input_hash": r["input_hash"],
                "snapshot": json.loads(r["snapshot"]),
                "previous": json.loads(r["previous"]) if r["previous"] else None,
                "standup_id": r["standup_id"], "closed_at": r["closed_at"], "reopened_at": r["reopened_at"]}

    def day_rows(self, date_from: str | None = None, date_to: str | None = None) -> list[dict]:
        return [self._day(r) for r in self.dbo.q(
            "SELECT * FROM day_closes WHERE project=? AND day>=? AND day<=? ORDER BY day",
            (self.project, date_from or "0000-01-01", date_to or "9999-12-31"))]

    def day_put(self, day: str, snapshot: dict, input_hash: str, standup_id: int | None, via: str) -> dict:
        """Закрити день (новий рядок) або закрити перевідкритий (знімок оновлюється, previous лишається).
        Закритий день не змінюється: повторне закриття повертає наявний рядок без запису в журнал."""
        with self.tx():
            cur = self.day_row(day)
            if cur and cur["state"] == "closed":
                return cur
            now, snap = self._now(), json.dumps(snapshot, ensure_ascii=False)
            if cur is None:
                self.db.execute(
                    "INSERT INTO day_closes(project, day, state, algo, input_hash, snapshot, standup_id, closed_at)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (self.project, day, "closed", snapshot["algo"], input_hash, snap, standup_id, now))
            else:
                self.db.execute(
                    "UPDATE day_closes SET state='closed', algo=?, input_hash=?, snapshot=?, standup_id=?,"
                    " closed_at=? WHERE project=? AND day=?",
                    (snapshot["algo"], input_hash, snap, standup_id, now, self.project, day))
            self.db.execute("INSERT INTO day_close_log(project, day, action, reason, at, via) VALUES(?,?,?,?,?,?)",
                            (self.project, day, "close", None, now, via))
            return self.day_row(day)

    def day_reopen(self, day: str, reason: str, via: str) -> dict:
        """Закритий день → «перевідкритий»: знімок лишається як previous, причина й час — у журнал.
        Автоматичний закривач перевідкритий день не чіпає — лише явний day_close."""
        if not (reason or "").strip():
            raise ValueError("потрібна причина перевідкриття (reason)")
        with self.tx():
            cur = self.day_row(day)
            if cur is None:
                raise ValueError(f"день {day} не закрито — перевідкривати нічого")
            if cur["state"] == "reopened":
                return cur
            now = self._now()
            self.db.execute("UPDATE day_closes SET state='reopened', previous=snapshot, reopened_at=?"
                            " WHERE project=? AND day=?", (now, self.project, day))
            self.db.execute("INSERT INTO day_close_log(project, day, action, reason, at, via) VALUES(?,?,?,?,?,?)",
                            (self.project, day, "reopen", reason.strip(), now, via))
            return self.day_row(day)

    def day_log(self, day: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM day_close_log WHERE project=?", [self.project]
        if day:
            q, args = q + " AND day=?", [*args, day]
        return [dict(r) for r in self.dbo.q(q + " ORDER BY id", tuple(args))]

    def standup_put_day(self, logged_date: str, standup_date: str, text: str) -> dict:
        """Підсумок дня за logged_date (source='day'): один на день. Правлений вручну текст не перезаписується —
        свіжий лягає в generated_text (як у чернеток з Jira)."""
        now = self._now()
        with self.tx():
            cur = self.dbo.q("SELECT * FROM standups WHERE project=? AND logged_date=? AND source='day'",
                             (self.project, logged_date))
            if not cur:
                sid = self.db.execute(
                    "INSERT INTO standups(project, standup_date, logged_date, title, source, text, generated_text,"
                    " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (self.project, standup_date, logged_date, "підсумок дня", "day", text, text, now, now)).lastrowid
            else:
                sid = cur[0]["id"]
                if cur[0]["edited"]:
                    self.db.execute("UPDATE standups SET generated_text=? WHERE id=?", (text, sid))
                else:
                    self.db.execute("UPDATE standups SET text=?, generated_text=?, standup_date=?, updated_at=?"
                                    " WHERE id=?", (text, text, standup_date, now, sid))
        return self.standup_get(sid)

    def standup_put_day_force(self, logged_date: str, standup_date: str, text: str) -> dict:
        """Явне перегенерування з підтвердженням: перезаписує й правлений текст."""
        sid = self.standup_put_day(logged_date, standup_date, text)["id"]
        with self.tx():
            self.db.execute("UPDATE standups SET text=?, generated_text=?, edited=0, updated_at=? WHERE id=?",
                            (text, text, self._now(), sid))
        return self.standup_get(sid)


def open_store(path: str, project: str = "demo", clock: Callable[[], datetime] | None = None, tz=TZ,
               keys: tuple[str, ...] = ("DEMO",)) -> Store:
    """Зручність для тестів: нова Db і вигляд одного проєкту (close() закриває Db)."""
    return Db(path, clock).project(project, tz, keys)
