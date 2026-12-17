"""Розкладник: які worklog-записи ляжуть у Jira і коли. Чиста логіка, без мережі й бази.

Одиниці — хвилини; сітка й мінімум запису — 15 хв. Час — Europe/Warsaw (aware datetime).
Режими:
  add    — години без змін (округлені), після вже залогованого на дату;
  as_is  — години без змін, з початку дня; понад вікно — попередження;
  fit    — пропорційно в X год; залишок округлення — по 15 хв по черзі від найбільших; після залогованого;
  spread — години без змін, по вільних відрізках робочих днів діапазону; бракує місця — помилка.
Запис, що перетинає обід або межу вікна, ділиться на кілька записів.

Перерозподіл дня (типово, rebalance=True; слово замовника 24.11.2026): якщо в add/fit разом із уже
залогованим на дату виходить понад норму дня, усе на дату (наявні записи сервісу + нові) пропорційно
вміщується в норму (fit_minutes). Наявні записи сервісу змінюються (started, тривалість — PUT), ручні
ворклоги лишаються як є й зменшують місце. Наявний запис не ділиться: він ставиться цілим, а дірку перед
обідом закриває точний добір пізніших наявних записів; нові рядки заповнюють решту й діляться як завжди.
rebalance=False — попередня поведінка (лише попередження про перебір).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Warsaw")
Q = 15
MODES = ("add", "as_is", "fit", "spread")
WEEKDAYS = frozenset(range(5))  # пн–пт


@dataclass(frozen=True)
class Window:
    start: time
    end: time
    lunch_start: time
    lunch_end: time

    @staticmethod
    def default() -> "Window":
        return Window(time(9), time(18), time(13), time(14))

    def validate(self) -> "Window":
        for t in (self.start, self.end, self.lunch_start, self.lunch_end):
            if t.minute % Q or t.second or t.microsecond:
                raise ValueError(f"час {t.strftime('%H:%M')} не на сітці 15 хв")
        if not (self.start < self.lunch_start <= self.lunch_end < self.end):
            raise ValueError("має бути початок < перерва з <= перерва до < кінець")
        return self

    def capacity(self) -> int:
        return _mins(self.lunch_start) - _mins(self.start) + _mins(self.end) - _mins(self.lunch_end)


@dataclass
class RowIn:
    row_id: int
    minutes: float
    tickets: list[str]
    split: dict[str, int] | None = None
    label: str = ""   # readable row name for messages (see row_label); empty -> "#id"
    label_tickets: tuple[str, ...] = ()  # tickets the label shows (the row's own tickets, not the chosen ones)


@dataclass(frozen=True)
class Entry:
    row_id: int
    ticket: str
    seq: int
    start: datetime
    minutes: int

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.minutes)


@dataclass(frozen=True)
class Existing:
    """Наявний ворклог дати, який сервіс може перерозподілити: записаний ним і в Jira без змін."""
    worklog_id: str
    ticket: str
    start: datetime
    minutes: int

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.minutes)


@dataclass(frozen=True)
class Update:
    """Зміна наявного ворклогу при перерозподілі дня: було → стане."""
    worklog_id: str
    ticket: str
    old_start: datetime
    old_minutes: int
    start: datetime
    minutes: int

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.minutes)


@dataclass
class Plan:
    entries: list[Entry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    before: dict[int, int] = field(default_factory=dict)
    target: dict[int, int] = field(default_factory=dict)  # години рядка після округлення або «вмістити»
    after: dict[int, int] = field(default_factory=dict)   # фактично розподілено по тікетах
    updates: list[Update] = field(default_factory=list)   # наявні записи, змінені перерозподілом дня
    day_before: int | None = None                         # перерозподіл: на дату було разом (хв)
    day_after: int | None = None                          # перерозподіл: на дату стане разом (хв)
    labels: dict[int, str] = field(default_factory=dict)  # row_id -> readable label for messages
    label_tickets: dict[int, tuple[str, ...]] = field(default_factory=dict)  # row_id -> tickets named by the label

    def lbl(self, row_id: int) -> str:
        return self.labels.get(row_id) or f"#{row_id}"


def row_label(row_id: int, tickets: list[str] | None, description: str | None, limit: int = 40) -> str:
    """Readable row name for user-facing messages: tickets, short quoted description, (#id) for support."""
    parts = []
    if tickets:
        parts.append(", ".join(tickets))
    desc = " ".join((description or "").split())
    if desc:
        parts.append("«" + (desc if len(desc) <= limit else desc[: limit - 1].rstrip() + "…") + "»")
    parts.append(f"(#{row_id})")
    return " ".join(parts)


def _mins(t: time) -> int:
    return t.hour * 60 + t.minute


def _at(d: date, t: time, tz: ZoneInfo = TZ) -> datetime:
    return datetime.combine(d, t, tz)


def _ceil_q(dt: datetime, tz: ZoneInfo = TZ) -> datetime:
    dt = dt.astimezone(tz).replace(second=0, microsecond=0) + (
        timedelta(minutes=1) if (dt.second or dt.microsecond) else timedelta(0))
    r = dt.minute % Q
    return dt + timedelta(minutes=Q - r) if r else dt


def _floor_q(dt: datetime, tz: ZoneInfo = TZ) -> datetime:
    dt = dt.astimezone(tz).replace(second=0, microsecond=0)
    return dt - timedelta(minutes=dt.minute % Q)


def round_q(minutes: float) -> int:
    """До найближчих 15 хв, половина вгору, щонайменше 15."""
    return max(Q, math.floor(minutes / Q + 0.5) * Q)


def fit_minutes(rows: dict[int, float], total: int) -> dict[int, int]:
    """Пропорційно вмістити рядки в total хв (кратне 15). Кожен >= 15. Залишок округлення —
    по одному кванту 15 хв по черзі, від найбільших (рівні — у порядку входу: started, потім id),
    колами, доки не зійдеться; мінімум 15 хв не порушується (слово замовника 24.11.2026)."""
    if total % Q:
        raise ValueError("X має бути кратним 15 хв")
    if not rows:
        return {}
    if Q * len(rows) > total:
        raise ValueError(f"{len(rows)} рядків не вміщаються в {total / 60:g} год по 15 хв")
    s = sum(rows.values())
    keys = list(rows)
    if s <= 0:
        out = {k: Q for k in keys}
    else:
        out = {k: round_q(rows[k] * total / s) for k in keys}
    diff = total - sum(out.values())
    order = sorted(keys, key=lambda k: (-rows[k], keys.index(k)))
    while diff:
        moved = False
        for k in order:
            if diff == 0:
                break
            if diff > 0:
                out[k] += Q
                diff -= Q
                moved = True
            elif out[k] > Q:
                out[k] -= Q
                diff += Q
                moved = True
        if not moved:  # недосяжно: Q * len(rows) <= total перевірено вище
            raise ValueError("залишок округлення не розподілити")
    return out


def default_tickets(row_tickets: list[str], minutes: int, own_work: dict[str, int]) -> list[str]:
    """Тікети пачки з найбільшою власною роботою — стільки, щоб кожному дісталось >= 15 хв."""
    k = max(1, min(len(row_tickets), minutes // Q))
    ranked = sorted(range(len(row_tickets)), key=lambda i: (-own_work.get(row_tickets[i], 0), i))
    chosen = sorted(ranked[:k])
    return [row_tickets[i] for i in chosen]


def split_equal(minutes: int, tickets: list[str]) -> list[tuple[str, int]]:
    """Порівну кроком 15 хв; залишкові чверті — першим; тікети з нулем випадають."""
    units = minutes // Q
    n = len(tickets)
    out = []
    for i, t in enumerate(tickets):
        u = units // n + (1 if i < units % n else 0)
        if u:
            out.append((t, u * Q))
    return out


def working_days(d_from: date, d_to: date, workdays: frozenset[int] = WEEKDAYS) -> list[date]:
    out, d = [], d_from
    while d <= d_to:
        if d.weekday() in workdays:
            out.append(d)
        d += timedelta(days=1)
    return out


def next_free_day(today: date, busy_minutes: dict[date, int], cap: int = 480,
                  workdays: frozenset[int] = WEEKDAYS) -> date:
    d = today
    for _ in range(400):
        if d.weekday() in workdays and busy_minutes.get(d, 0) < cap:
            return d
        d += timedelta(days=1)
    raise ValueError("немає вільного робочого дня")


def _subtract(segs, busy):
    for b0, b1 in busy:
        nxt = []
        for s0, s1 in segs:
            if b1 <= s0 or b0 >= s1:
                nxt.append((s0, s1))
                continue
            if b0 > s0:
                nxt.append((s0, b0))
            if b1 < s1:
                nxt.append((b1, s1))
        segs = nxt
    return segs


def _snap(segs, tz: ZoneInfo = TZ):
    out = []
    for s0, s1 in segs:
        a, b = _ceil_q(s0, tz), _floor_q(s1, tz)
        if b > a:
            out.append((a, b))
    return out


def _day_busy(busy, d, tz: ZoneInfo = TZ):
    return [(b0.astimezone(tz), b1.astimezone(tz)) for b0, b1 in busy.get(d, [])]


def _single_day_segments(d: date, w: Window, start: datetime, tz: ZoneInfo = TZ):
    """Відрізки від start: до обіду, після обіду, далі — поза вікном (без кінця)."""
    segs = []
    for a, b in ((_at(d, w.start, tz), _at(d, w.lunch_start, tz)), (_at(d, w.lunch_end, tz), _at(d, w.end, tz))):
        a = max(a, start)
        if b > a:
            segs.append((a, b))
    segs.append((max(_at(d, w.end, tz), start), None))
    return segs


def _place(items, segs, plan: Plan, seq0: int):
    """Розкласти (row_id, ticket, minutes) по відрізках; повертає нерозкладені хвилини."""
    seq, si = seq0, 0
    cur = segs[0][0] if segs else None
    left = 0
    for row_id, ticket, minutes in items:
        m = minutes
        pieces = 0
        while m > 0:
            if si >= len(segs):
                left += m
                break
            s0, s1 = segs[si]
            cur = max(cur, s0)
            room = m if s1 is None else int((s1 - cur).total_seconds() // 60)
            if room <= 0:
                si += 1
                continue
            take = min(room, m)
            plan.entries.append(Entry(row_id, ticket, seq, cur, take))
            seq += 1
            pieces += 1
            cur += timedelta(minutes=take)
            m -= take
        if pieces > 1:
            lbl = plan.lbl(row_id)
            # name the ticket unless the label already names exactly this one
            who = "" if plan.label_tickets.get(row_id) == (ticket,) else f" (запис на {ticket})"
            plan.notes.append(f"{lbl}{who} ділиться на {pieces} записи через обід або межу дня.")
    return left


def _cap_segments(segs, minutes: int):
    """Обрізати впорядковані відрізки так, щоб разом було не більше minutes."""
    out = []
    for s0, s1 in segs:
        if minutes <= 0:
            break
        room = int((s1 - s0).total_seconds() // 60)
        take = min(room, minutes)
        out.append((s0, s0 + timedelta(minutes=take)))
        minutes -= take
    return out


def _exact_fill(sizes: list[int], room: int) -> list[int] | None:
    """Найраніші (лексикографічно) індекси, сума розмірів яких рівно room; None — такого добору немає."""
    if room < 0:
        return None
    n = len(sizes)
    can = [[False] * (room + 1) for _ in range(n + 1)]
    can[n][0] = True
    for i in range(n - 1, -1, -1):
        for r in range(room + 1):
            can[i][r] = can[i + 1][r] or (sizes[i] <= r and can[i + 1][r - sizes[i]])
    if not can[0][room]:
        return None
    out, r = [], room
    for i in range(n):
        if r == 0:
            break
        if sizes[i] <= r and can[i + 1][r - sizes[i]]:
            out.append(i)
            r -= sizes[i]
    return out


def _layout_whole(sizes: list[int], segs):
    """Розставити цілі (неподільні) записи по відрізках у порядку; не влізле в поточний — точний добір
    пізніших на залишок відрізка, інакше перший, що влазить. Повертає (старти, вільні залишки, невлізлі)."""
    left = list(range(len(sizes)))
    starts, free = {}, []
    for s0, s1 in segs:
        cur = s0
        while left:
            room = int((s1 - cur).total_seconds() // 60)
            if sizes[left[0]] <= room:
                pick = [left[0]]
            else:
                rest = left[1:]
                sub = _exact_fill([sizes[j] // Q for j in rest], room // Q)
                pick = [rest[k] for k in sub] if sub else next(([j] for j in rest if sizes[j] <= room), [])
            if not pick:
                break
            for j in pick:
                starts[j] = cur
                cur += timedelta(minutes=sizes[j])
                left.remove(j)
        if cur < s1:
            free.append((cur, s1))
    return starts, free, left


def _rebalance(plan: Plan, rows: list[RowIn], target: dict[int, int], d: date, window: Window,
               day_busy, movable: list[Existing], cap: int, tz: ZoneInfo) -> bool:
    """Перерозподіл дня: наявні записи сервісу + нові рядки пропорційно в норму. False — помилка в plan."""
    if any(r.split for r in rows):
        plan.errors.append("Ручний розподіл по тікетах не поєднується з перерозподілом дня — "
                           "приберіть його або вимкніть перерозподіл (rebalance=false)")
        return False
    new_before = sum(target.values())  # що лягло б без перерозподілу (у fit — уже стиснуте в X)
    fixed = list(day_busy)
    for m in movable:
        if (m.start, m.end) in fixed:
            fixed.remove((m.start, m.end))
    fixed_min = sum(int((b1 - b0).total_seconds() // 60) for b0, b1 in fixed)
    room = (cap - fixed_min) // Q * Q
    mov = sorted(movable, key=lambda m: (m.start, m.worklog_id))
    weights = {("w", m.worklog_id): m.minutes for m in mov}
    weights.update({("r", r.row_id): target[r.row_id] for r in rows})
    try:
        if room <= 0:
            raise ValueError(f"ручні записи на дату вже займають {fixed_min / 60:g} год норми")
        fitted = fit_minutes(weights, room)
    except ValueError as e:
        plan.errors.append(f"Перерозподіл дня {d.strftime('%d.%m')} у {cap / 60:g} год неможливий: {e}")
        return False
    items = []
    for r in rows:
        target[r.row_id] = fitted[("r", r.row_id)]
        parts = split_equal(target[r.row_id], r.tickets or [])
        if not parts:
            plan.errors.append(f"{plan.lbl(r.row_id)}: не вибрано тікет")
            return False
        plan.after[r.row_id] = sum(m for _, m in parts)
        items += [(r.row_id, t, m) for t, m in parts]
    plan.target = dict(target)
    segs = _snap(_subtract([(_at(d, window.start, tz), _at(d, window.lunch_start, tz)),
                            (_at(d, window.lunch_end, tz), _at(d, window.end, tz))], fixed), tz)
    sizes = [fitted[("w", m.worklog_id)] for m in mov]
    starts, free, left = _layout_whole(sizes, segs)
    ov = max([_at(d, window.end, tz)] + [_ceil_q(b1, tz) for _, b1 in fixed])
    for j in left:
        starts[j] = ov
        ov += timedelta(minutes=sizes[j])
    _place(items, free + [(ov, None)], plan, 0)
    for j, m in enumerate(mov):
        if starts[j] != m.start or sizes[j] != m.minutes:
            plan.updates.append(Update(m.worklog_id, m.ticket, m.start, m.minutes, starts[j], sizes[j]))
    booked = sum(int((b1 - b0).total_seconds() // 60) for b0, b1 in day_busy)
    plan.day_before = booked + new_before
    plan.day_after = fixed_min + sum(sizes) + sum(plan.after.values())
    plan.notes.append(
        f"Перерозподіл дня {d.strftime('%d.%m')}: залоговано {booked / 60:g} год + нові "
        f"{new_before / 60:g} год понад норму {cap / 60:g} год — усе на дату пропорційно вміщено в "
        f"{plan.day_after / 60:g} год; наявних записів змінено: {len(plan.updates)}"
        + (f", ручних лишено як є: {len(fixed)}" if fixed else ""))
    for u in plan.updates:
        plan.warnings.append(
            f"Наявний запис {u.ticket} #{u.worklog_id}: {u.old_start.strftime('%H:%M')}–"
            f"{(u.old_start + timedelta(minutes=u.old_minutes)).strftime('%H:%M')} ({u.old_minutes / 60:g} год) → "
            f"{u.start.strftime('%H:%M')}–{u.end.strftime('%H:%M')} ({u.minutes / 60:g} год)")
    return True


def schedule(rows: list[RowIn], mode: str, dates: list[date], window: Window,
             busy: dict[date, list[tuple[datetime, datetime]]], x_hours: float | None = None,
             tz: ZoneInfo = TZ, workdays: frozenset[int] = WEEKDAYS, day_cap: int | None = None,
             movable: dict[date, list[Existing]] | None = None, rebalance: bool = True) -> Plan:
    """day_cap — норма на день у хвилинах (типово — місткість вікна без обіду).
    movable — наявні записи сервісу по датах, які перерозподіл може змінити; rebalance — перерозподіляти
    день у add/fit, коли разом із залогованим виходить понад норму (типово так)."""
    plan = Plan(labels={r.row_id: r.label for r in rows if r.label},
                label_tickets={r.row_id: tuple(r.label_tickets) for r in rows})
    try:
        window.validate()
    except ValueError as e:
        plan.errors.append(f"Робочий час: {e}")
        return plan
    cap = day_cap if day_cap is not None else window.capacity()
    if mode not in MODES:
        plan.errors.append(f"Невідомий режим: {mode}")
        return plan
    if not dates:
        plan.errors.append("Немає жодного робочого дня в діапазоні")
        return plan
    if mode != "spread" and len(dates) != 1:
        plan.errors.append("Для цього режиму потрібна одна дата; інтервал «з–по» — лише для «розкласти»")
        return plan
    if not rows:
        d0 = dates[0]
        day_busy0 = _day_busy(busy, d0, tz)
        booked0 = sum(int((b1 - b0).total_seconds() // 60) for b0, b1 in day_busy0)
        if not (rebalance and mode in ("add", "fit") and len(dates) == 1 and (movable or {}).get(d0)
                and booked0 > cap):
            plan.errors.append("Не вибрано жодного рядка")
            return plan
        if _rebalance(plan, [], {}, d0, window, day_busy0, movable[d0], cap, tz):
            _end_warning(plan, d0, window, tz)
        else:
            plan.updates = []
        return plan

    plan.before = {r.row_id: round(r.minutes) for r in rows}
    if mode == "fit":
        total = (x_hours if x_hours is not None else 8) * 60
        if abs(total - round(total)) > 1e-9 or round(total) % Q or total <= 0:
            plan.errors.append("X має бути додатним і кратним 15 хв")
            return plan
        try:
            target = fit_minutes({r.row_id: r.minutes for r in rows}, int(round(total)))
        except ValueError as e:
            plan.errors.append(str(e))
            return plan
    else:
        target = {r.row_id: round_q(r.minutes) for r in rows}
    plan.target = dict(target)

    items = []
    for r in rows:
        if r.split:
            parts = [(t, round_q(m)) for t, m in r.split.items() if m and m > 0]
        else:
            parts = split_equal(target[r.row_id], r.tickets or [])
        if not parts:
            plan.errors.append(f"{plan.lbl(r.row_id)}: не вибрано тікет")
            return plan
        plan.after[r.row_id] = sum(m for _, m in parts)
        items += [(r.row_id, t, m) for t, m in parts]
    total_after = sum(plan.after.values())
    if mode == "fit" and total_after != sum(target.values()):
        plan.warnings.append("Після ручного розподілу сума не дорівнює X")

    if mode == "spread":
        segs = []
        for d in dates:
            day_busy = _day_busy(busy, d, tz)
            day = [(_at(d, window.start, tz), _at(d, window.lunch_start, tz)),
                   (_at(d, window.lunch_end, tz), _at(d, window.end, tz))]
            booked = sum(int((b1 - b0).total_seconds() // 60) for b0, b1 in day_busy)
            segs += _cap_segments(_snap(_subtract(day, day_busy), tz), cap - booked)
        left = _place(items, segs, plan, 0)
        if left:
            plan.errors.append(f"Не вистачає вільного часу в діапазоні: лишилось {left / 60:g} год")
            plan.entries = []
        return plan

    d = dates[0]
    if d.weekday() not in workdays:
        plan.warnings.append(f"{d.strftime('%d.%m')} — неробочий день")
    day_busy = _day_busy(busy, d, tz)
    booked = sum(int((b1 - b0).total_seconds() // 60) for b0, b1 in day_busy)
    if rebalance and mode in ("add", "fit") and day_busy and booked + total_after > cap:
        plan.entries = []
        if not _rebalance(plan, rows, target, d, window, day_busy, (movable or {}).get(d, []), cap, tz):
            plan.entries, plan.updates = [], []
            return plan
        _end_warning(plan, d, window, tz)
        return plan
    start = _at(d, window.start, tz)
    if mode != "as_is" and day_busy:
        start = max(start, _ceil_q(max(b1 for _, b1 in day_busy), tz))
    _place(items, _single_day_segments(d, window, start, tz), plan, 0)

    if mode == "as_is" and total_after > cap:
        plan.warnings.append(f"Разом {total_after / 60:g} год — понад {cap / 60:g} год норми дня")
    if mode == "as_is" and any(e.start < b1 and e.end > b0 for e in plan.entries for b0, b1 in day_busy):
        plan.warnings.append("Записи перетинаються з уже залогованим на цю дату")
    if mode != "as_is" and booked + total_after > cap:
        plan.warnings.append(f"Разом із залогованим {(booked + total_after) / 60:g} год — понад {cap / 60:g} год норми дня")
    _end_warning(plan, d, window, tz)
    return plan


def _end_warning(plan: Plan, d: date, window: Window, tz: ZoneInfo) -> None:
    end_w = _at(d, window.end, tz)
    ends = [e.end for e in plan.entries] + [u.end for u in plan.updates]
    last = max(ends) if ends else end_w
    if last > end_w:
        plan.warnings.append(
            f"Записи виходять за {window.end.strftime('%H:%M')} (до {last.strftime('%H:%M')})")
