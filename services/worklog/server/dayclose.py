"""Закриття дня за календарним часом: чиста логіка (DESIGN 29.11.2026, §1).

День — календарна доба в поясі проєкту: [00:00 D, 00:00 D+1); у день переходу часу вона має 23 або 25 год,
бо північ у Варшаві існує завжди. Усе рахується в цілих мікросекундах UTC, без округлення; хвилини — лише в показі.

Правила (рішення замовника 29.11.2026), жодних винятків:
- без ліміту довжини інтервалу й без обрізання: відкритий запис рахується до півночі кожного дня, доки його не
  зупинять (позначка open_at_midnight);
- без розподілу паралельного часу: кожен тікет отримує повний час своїх інтервалів; фактичний час дня — об'єднання
  всіх інтервалів (перекриття — один раз); сума тікетів може перевищувати фактичний час;
- без вікна 09–18, обіду, сітки 15 хв, норми й робочих днів;
- `minutes_override` у день не входить (правка годин не має календарного місця) — лише позначка.

Модуль нічого не читає й не пише: ні бази, ні часу, ні мережі.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

ALGO = 1
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_US = timedelta(microseconds=1)


@dataclass(frozen=True)
class Iv:
    """Інтервал роботи (UTC); end=None — запис відкритий."""
    work_id: int
    tickets: tuple[str, ...]
    start: datetime
    end: datetime | None
    estimate: bool = False
    override_min: int | None = None
    description: str = ""


@dataclass
class TicketDay:
    key: str | None          # None — робота без тікетів
    us: int
    works: list[int]
    batch: bool              # у роботі з цим тікетом їх більше одного (пачка)
    segments: list[tuple[int, int]] = field(default_factory=list)       # об'єднані інтервали тікета, мкс від початку доби
    open_segments: list[tuple[int, int]] = field(default_factory=list)  # з них — записи, відкриті на кінець дня


@dataclass
class WorkDay:
    id: int
    tickets: list[str]
    description: str
    us: int
    estimate: bool
    override_min: int | None
    open_at_midnight: bool
    open_from: str | None = None   # місцевий початок відкритого запису, ISO до хвилини (для «Робиться»)


@dataclass
class DayResult:
    day: date
    tz: str
    day_us: int
    calendar_us: int
    tickets_sum_us: int
    raw_us: int
    parallel_us: int
    first: str | None
    last: str | None
    tickets: list[TicketDay] = field(default_factory=list)
    works: list[WorkDay] = field(default_factory=list)
    flags: list[dict] = field(default_factory=list)
    segments: list[tuple[int, int]] = field(default_factory=list)   # об'єднаний фактичний час, мкс від початку доби
    parallel_segments: list[tuple[int, int]] = field(default_factory=list)   # де йшло ≥ 2 різних тікетів одночасно
    start_utc: str = ""      # початок доби, UTC ISO — для підписів шкали (доба в день переходу часу не 24 год)

    def to_snapshot(self) -> dict:
        """Знімок для day_closes.snapshot (algo 1); секунди — round(мкс / 10^6, 3). Без commits — їх додає закривач."""
        def sec(us: int) -> float:
            return round(us / 1_000_000, 3)
        return {"algo": ALGO, "day": self.day.isoformat(), "tz": self.tz, "start_utc": self.start_utc,
                "day_seconds": sec(self.day_us),
                "calendar_sec": sec(self.calendar_us), "tickets_sum_sec": sec(self.tickets_sum_us),
                "raw_sec": sec(self.raw_us), "parallel_sec": sec(self.parallel_us),
                "first": self.first, "last": self.last,
                "tickets": [{"key": t.key, "sec": sec(t.us), "works": t.works, "batch": t.batch,
                             "segments": [[a, b] for a, b in t.segments],
                             "open_segments": [[a, b] for a, b in t.open_segments]} for t in self.tickets],
                "works": [{"id": w.id, "tickets": w.tickets, "description": w.description, "sec": sec(w.us),
                           "estimate": w.estimate, "override_min": w.override_min,
                           "open_at_midnight": w.open_at_midnight, "open_from": w.open_from} for w in self.works],
                "flags": self.flags,
                "segments": [[a, b] for a, b in self.segments],
                "parallel_segments": [[a, b] for a, b in self.parallel_segments]}


def day_bounds(d: date, tz) -> tuple[datetime, datetime]:
    """Межі доби D у UTC: [00:00 D, 00:00 D+1) за поясом проєкту."""
    a = datetime.combine(d, time(0), tz).astimezone(timezone.utc)
    b = datetime.combine(d + timedelta(days=1), time(0), tz).astimezone(timezone.utc)
    return a, b


def _us(dt: datetime) -> int:
    return (dt.astimezone(timezone.utc) - _EPOCH) // _US


def _union(segs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for a, b in sorted(segs):
        if out and a <= out[-1][1]:
            if b > out[-1][1]:
                out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def _len(segs: list[tuple[int, int]]) -> int:
    return sum(b - a for a, b in segs)


def _clip(iv: Iv, lo: int, hi: int, now: int | None) -> tuple[int, int] | None:
    """Частина інтервалу в [lo, hi). Відкритий запис триває до півночі (hi) — або до `now`, якщо це перегляд
    дня, що ще не скінчився; для закритого дня now ≥ hi, тож результат не залежить від часу закриття."""
    s = _us(iv.start)
    e = hi if iv.end is None else _us(iv.end)
    if iv.end is None and now is not None:
        e = min(e, max(now, s))
    a, b = max(s, lo), min(e, hi)
    return (a, b) if b > a else None


def compute(d: date, tz, ivs: list[Iv], now: datetime | None = None) -> DayResult:
    """Числа дня D (DESIGN §1, крок 2). Чиста функція даних: порядок входу не впливає на результат."""
    ds, de = day_bounds(d, tz)
    lo, hi = _us(ds), _us(de)
    n = _us(now) if now is not None else None
    clipped: list[tuple[Iv, tuple[int, int]]] = []
    for iv in ivs:
        seg = _clip(iv, lo, hi, n)
        if seg:
            clipped.append((iv, seg))

    cal = _union([s for _, s in clipped])
    raw = sum(b - a for _, (a, b) in clipped)

    by_work: dict[int, list[tuple[Iv, tuple[int, int]]]] = {}
    for iv, s in clipped:
        by_work.setdefault(iv.work_id, []).append((iv, s))
    works: list[WorkDay] = []
    for wid in sorted(by_work):
        items = by_work[wid]
        iv0 = items[0][0]
        opened = [i.start for i, _ in items if i.end is None]
        works.append(WorkDay(
            id=wid, tickets=list(iv0.tickets), description=iv0.description,
            us=_len(_union([s for _, s in items])), estimate=iv0.estimate, override_min=iv0.override_min,
            open_at_midnight=bool(opened),
            open_from=min(opened).astimezone(tz).strftime("%Y-%m-%dT%H:%M") if opened else None))

    by_ticket: dict[str | None, list[tuple[Iv, tuple[int, int]]]] = {}
    for iv, s in clipped:
        for key in (iv.tickets or (None,)):
            by_ticket.setdefault(key, []).append((iv, s))
    tickets = []
    for k, items in sorted(by_ticket.items(), key=lambda kv: (kv[0] is None, kv[0] or "")):
        segs = _union([s for _, s in items])
        tickets.append(TicketDay(
            key=k, us=_len(segs), works=sorted({i.work_id for i, _ in items}),
            batch=any(len(i.tickets) > 1 for i, _ in items),
            segments=[(a - lo, b - lo) for a, b in segs],
            open_segments=[(a - lo, b - lo) for a, b in _union([s for i, s in items if i.end is None])]))
    tsum = sum(t.us for t in tickets)

    # «паралельно» для шкали: відрізки, де одночасно йшли >= 2 різних тікетів (розмітка подіями)
    events = sorted([(a, 1) for t in tickets for a, _ in t.segments] + [(b, -1) for t in tickets for _, b in t.segments],
                    key=lambda e: (e[0], e[1]))
    par: list[tuple[int, int]] = []
    depth, start = 0, 0
    for at, dlt in events:
        was = depth
        depth += dlt
        if was < 2 <= depth:
            start = at
        elif was >= 2 > depth and at > start:
            par.append((start, at))

    flags: list[dict] = []
    for w in works:
        if w.override_min is not None:
            flags.append({"kind": "override", "work_id": w.id, "override_min": w.override_min})
        if w.estimate:
            flags.append({"kind": "estimate", "work_id": w.id})

    def local(us: int) -> str:
        if us >= hi:
            return "24:00"
        return (_EPOCH + us * _US).astimezone(tz).strftime("%H:%M")

    return DayResult(
        day=d, tz=tz.key, day_us=hi - lo, calendar_us=_len(cal), tickets_sum_us=tsum, raw_us=raw,
        parallel_us=max(0, tsum - _len(cal)),
        first=local(cal[0][0]) if cal else None, last=local(cal[-1][1]) if cal else None,
        tickets=tickets, works=works, flags=flags, segments=[(a - lo, b - lo) for a, b in cal],
        parallel_segments=par, start_utc=ds.strftime("%Y-%m-%dT%H:%M:%SZ"))


def input_hash(d: date, tz, ivs: list[Iv]) -> str:
    """SHA-256 канонічного входу дня: обрізані інтервали з id роботи, тікети, позначка оцінки й версія
    алгоритму. Опис роботи, «відкритий» і ручні години (override) не входять — числа дня беруться з обрізаних інтервалів: звичайний work_stop (кінець, фінальний опис) не міняє числа дня
    й не є drift. Порядок входу не впливає."""
    ds, de = day_bounds(d, tz)
    lo, hi = _us(ds), _us(de)
    rows = []
    for iv in ivs:
        seg = _clip(iv, lo, hi, None)
        if seg:
            rows.append([iv.work_id, list(iv.tickets), seg[0], seg[1], iv.estimate])
    rows.sort(key=lambda r: (r[0], r[2], r[3]))
    blob = json.dumps({"algo": ALGO, "day": d.isoformat(), "tz": tz.key, "rows": rows},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()
