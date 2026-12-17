"""Чернетка стендапу (формат замовника: «Зроблено / Робиться / У плані», українською, простий текст).

Формується, коли на день D у Jira залоговано норму проєкту. Стендап — наступного робочого дня після D.
Мова — менеджерська (рішення власника 11.12.2026): текст рядка тікета —
опис від тімліда (`ticket_briefs`: `text` для рядка, `short` для переліків, `group_with` — ведучий тікет групи).
Без опису — назва з Jira й позначка «[потрібен опис]»: тімлід бачить, що дописати до надсилання. Генератор
детермінований: без LLM, нічого не перекладає й не вигадує.
  Зроблено  — тікети з ворклогами за D, групами за поточним статусом ведучого тікета («Закрито:» → «Уже на
              дев-сервері, на тестуванні:» → «Готово й перевірено, чекає вашого слова на дев-шипінг:» →
              «Робота триває:» → «Інше:»), а всередині — за батьківським епіком, якщо з нього ≥ 2 рядки;
              учасники групи йдуть рядком ведучого «- KEY-516 (разом із 517, 518): …». Описи ворклогів не беруться;
  Робиться  — тікети In Progress на поточного користувача по одному;
  У плані   — «Дев-шипінг KEY-516–519, 515 — за вашим словом.» (Ready to Review), To Do по одному, Backlog одним
              рядком «Далі з беклогу: <short> (KEY-NN), … і ще N задач.». Епіки — контейнери, у «Робиться» й
              «У плані» не потрапляють.
Групування діє лише коли ведучий є серед тікетів того самого розділу (Зроблено — ворклоги дня; Робиться й У плані —
спільний пул пошуку); тоді рядок стоїть за етапом ведучого. Без ведучого учасник іде власним рядком.
Це лише чернетка: агент або людина доповнює її (standup_save / сторінка «Стендапи»).
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta

import ledger
from jira import BRIEF_FIELDS
from store import Store, from_utc_str

WEEKDAYS = ["понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя"]
WEEKDAYS_ACC = ["понеділок", "вівторок", "середу", "четвер", "пʼятницю", "суботу", "неділю"]  # «за пʼятницю»
REVIEW = "Ready to Review"
IN_PROGRESS = "In Progress"
TODO = "To Do"
BACKLOG = "Backlog"
DOING = (IN_PROGRESS, REVIEW)
PLANNED = (TODO, BACKLOG)
EPIC = "Epic"
DOING_LIMIT = 100
PLANNED_LIMIT = 100
TODO_SHOWN = 5
BACKLOG_SHOWN = 4
NEEDS_BRIEF = "[потрібен опис]"
# Етапи «Зроблено» за поточним статусом тікета (колонки дошки Jira) словами менеджера; порядок — у звіті.
STAGES = (
    ("Закрито", ("Done",)),
    ("Уже на дев-сервері, на тестуванні", ("Ready to deploy on stage", "Ready to test on stage",
                                           "In testing on stage")),
    ("Готово й перевірено, чекає вашого слова на дев-шипінг", (REVIEW, "Review", "QA review")),
    ("Робота триває", (IN_PROGRESS,)),
)
OTHER = "Інше"
_PREFIX = re.compile(r"^([^:]{1,40}): (.+)$")


def hours(minutes: int) -> str:
    h = round(minutes / 60, 2)
    return (f"{h:g}").replace(".", ",")


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def tickets_word(n: int) -> str:
    return _plural(n, "тікет", "тікети", "тікетів")


def tasks_word(n: int) -> str:
    return _plural(n, "задача", "задачі", "задач")


def accusative(d: date) -> str:
    return WEEKDAYS_ACC[d.weekday()]


def sentence(text: str) -> str:
    """Простий текст одним реченням: без бектиків і решіток markdown, з крапкою в кінці."""
    t = re.sub(r"\s+", " ", text.replace("`", "")).strip().lstrip("#").strip()
    return t if not t or t[-1] in ".!?…" else t + "."


def _plain(text: str) -> str:
    """Як sentence, але без кінцевої крапки (назва з Jira перед позначкою, short у переліку)."""
    return re.sub(r"\s+", " ", (text or "").replace("`", "")).strip().lstrip("#").strip().rstrip(".!?…; ")


def _num(k: str) -> tuple[str, int]:
    p, _, n = k.partition("-")
    return p, int(n) if n.isdigit() else 0


def compress_keys(keys: list[str], sort: bool = True) -> str:
    """KEY-411, KEY-412 → «KEY-411, 412» (як у ручних стендапах); інший префікс — повним ключем."""
    out, prev = [], None
    for k in (sorted(keys, key=_num) if sort else keys):
        p, _, n = k.partition("-")
        out.append(n if p == prev else k)
        prev = p
    return ", ".join(out)


def _runs(keys: list[str]) -> list[list[str]]:
    """Відсортовані ключі → послідовні відрізки (той самий префікс, номери підряд)."""
    out: list[list[str]] = []
    for k in sorted(keys, key=_num):
        p, n = _num(k)
        if out and _num(out[-1][-1]) == (p, n - 1):
            out[-1].append(k)
        else:
            out.append([k])
    return out


def ship_keys(units: list[list[str]]) -> str:
    """Перелік ключів дев-шипінгу: група — разом, відрізок ≥ 3 номерів підряд — через «–», порядок — від новіших:
    [[516, 517, 518, 519], [515], [499]] → «KEY-516–519, 515, 499»."""
    singles = [u[0] for u in units if len(u) == 1]
    chunks = [sorted(u, key=_num) for u in units if len(u) > 1] + _runs(singles)
    chunks.sort(key=lambda c: (_num(c[0])[0], -_num(c[-1])[1]))
    out, prev = [], None
    for c in chunks:
        for run in (_runs(c) if len(c) > 1 else [c]):
            p, n = _num(run[0])
            head = str(n) if p == prev else run[0]
            if len(run) >= 3:
                out.append(f"{head}–{_num(run[-1])[1]}")
            else:
                out.append(head)
                out += [str(_num(k)[1]) for k in run[1:]]
            prev = p
    return ", ".join(out)


def next_workday(d: date, workdays: frozenset[int]) -> date:
    n = d + timedelta(days=1)
    for _ in range(14):
        if n.weekday() in workdays:
            return n
        n += timedelta(days=1)
    return d + timedelta(days=1)


def done_items(store: Store, logged: date) -> tuple[list[dict], int]:
    """Ворклоги за день logged (пояс проєкту), згруповані за тікетом у порядку першого запису."""
    by_key: dict[str, dict] = {}
    total = 0
    for x in store.jira_worklogs():
        if from_utc_str(x["started_utc"]).astimezone(store.tz).date() != logged:
            continue
        it = by_key.setdefault(x["issue_key"], {"key": x["issue_key"], "minutes": 0})
        it["minutes"] += x["seconds"] // 60
        total += x["seconds"] // 60
    return list(by_key.values()), total


def _stage(status: str) -> str:
    for label, statuses in STAGES:
        if status in statuses:
            return label
    return OTHER


def _units(keys: list[str], briefs: dict[str, dict]) -> list[tuple[str, list[str]]]:
    """Ключі розділу → [(ведучий, [учасники])] у порядку ведучих. Учасник іде до ведучого лише коли той у розділі."""
    present = set(keys)
    members: dict[str, list[str]] = {}
    leads = []
    for k in keys:
        g = (briefs.get(k) or {}).get("group_with")
        if g and g != k and g in present:
            members.setdefault(g, []).append(k)
        else:
            leads.append(k)
    return [(k, sorted(members.get(k, []), key=_num)) for k in leads]


def _text(key: str, title: str, briefs: dict[str, dict]) -> str:
    """Опис тімліда або назва з Jira з позначкою «[потрібен опис]»."""
    b = (briefs.get(key) or {}).get("text") or ""
    if b.strip():
        return sentence(b)
    t = _plain(title)
    return f"{t} {NEEDS_BRIEF}" if t else NEEDS_BRIEF


def _line(lead: str, members: list[str], text: str) -> str:
    p = _num(lead)[0]
    if members:
        lead += " (разом із " + ", ".join(str(_num(m)[1]) if _num(m)[0] == p else m for m in members) + ")"
    return f"- {lead}: {text}"


def _strip_common_prefix(summaries: list[str]) -> list[str]:
    """«Reports: …» у групі епіка, де всі назви з тим самим префіксом, — префікс прибирається."""
    ms = [_PREFIX.match(s) for s in summaries]
    if len(ms) >= 2 and all(ms) and len({m.group(1) for m in ms}) == 1:
        return [m.group(2) for m in ms]
    return summaries


def _group_lines(header: str, units: list[tuple[str, list[str], int]], info: dict[str, dict],
                 briefs: dict[str, dict], strip: bool) -> list[str]:
    units = sorted(units, key=lambda u: -u[2])  # стабільно: рівні — у порядку першого запису
    titles = {u[0]: info[u[0]]["summary"] for u in units}
    bare = [u[0] for u in units if not ((briefs.get(u[0]) or {}).get("text") or "").strip()]
    if strip:   # спільний префікс назв Jira — лише серед рядків без опису
        titles.update(zip(bare, _strip_common_prefix([titles[k] for k in bare])))
    return [header] + [_line(lead, ms, _text(lead, titles[lead], briefs)) for lead, ms, _ in units]


def _epic_title(parent: str, parent_summary: str) -> str:
    if not parent_summary:
        return parent
    return f"{parent_summary}, {parent}" if "(" in parent_summary else f"{parent_summary} ({parent})"


def done_blocks(done: list[dict], info: dict[str, dict], briefs: dict[str, dict] | None = None) -> list[list[str]]:
    """Блоки «Зроблено»: етап за поточним статусом ведучого, усередині — епік (≥ 2 рядки) окремим заголовком."""
    briefs = briefs or {}
    minutes = {it["key"]: it["minutes"] for it in done}
    units = [(lead, ms, minutes[lead] + sum(minutes[m] for m in ms))
             for lead, ms in _units([it["key"] for it in done], briefs)]
    blocks = []
    for label in [s[0] for s in STAGES] + [OTHER]:
        stage = [u for u in units if _stage(info[u[0]]["status"]) == label]
        if not stage:
            continue
        by_parent: dict[str, list] = {}
        for u in stage:
            by_parent.setdefault(info[u[0]]["parent"], []).append(u)
        epics = [(p, us) for p, us in by_parent.items() if p and len(us) >= 2]
        epics.sort(key=lambda x: -sum(u[2] for u in x[1]))
        grouped = {u[0] for _, us in epics for u in us}
        for p, us in epics:
            short = _plain((briefs.get(p) or {}).get("short") or "")
            title = _epic_title(p, short or info[us[0][0]]["parent_summary"])
            blocks.append(_group_lines(f"{title} — {label[0].lower()}{label[1:]}:", us, info, briefs, strip=True))
        rest = [u for u in stage if u[0] not in grouped]
        if rest:
            blocks.append(_group_lines(f"{label}:", rest, info, briefs, strip=False))
    return blocks


def _pool(doing: list[dict], planned: list[dict], briefs: dict[str, dict]) -> dict[str, list]:
    """Тікети пошуку (Робиться + У плані) без епіків → {статус ведучого: [(ведучий, учасники, тікет ведучого)]}.
    Учасник групи стоїть там, де ведучий, хоч сам і в іншому статусі."""
    items = {}
    for i in list(doing) + list(planned):
        if i.get("type") != EPIC and i["key"] not in items:
            items[i["key"]] = i
    out: dict[str, list] = {}
    for lead, ms in _units(list(items), briefs):
        out.setdefault(items[lead]["status"], []).append((lead, ms, items[lead]))
    return out


def _backlog_line(units: list, briefs: dict[str, dict]) -> str:
    """«Далі з беклогу: <short> (KEY-NN), … і ще N задач.» Перші BACKLOG_SHOWN — з short, решту місць добирають
    тікети без short (голим ключем); порядок — пріоритет."""
    has_short = [n for n, u in enumerate(units) if _plain((briefs.get(u[0]) or {}).get("short") or "")]
    shown = set(has_short[:BACKLOG_SHOWN])
    for n in range(len(units)):
        if len(shown) >= BACKLOG_SHOWN:
            break
        shown.add(n)
    parts = []
    for n in sorted(shown):
        lead, ms, _ = units[n]
        keys = ship_keys([[lead] + ms])
        short = _plain((briefs.get(lead) or {}).get("short") or "")
        parts.append(f"{short} ({keys})" if short else keys)
    rest = sum(1 + len(units[n][1]) for n in range(len(units)) if n not in shown)
    return "- Далі з беклогу: " + ", ".join(parts) + (f" і ще {rest} {tasks_word(rest)}" if rest else "") + "."


def doing_lines(doing: list[dict], planned: list[dict], briefs: dict[str, dict] | None = None) -> list[str]:
    briefs = briefs or {}
    return [_line(lead, ms, _text(lead, i["summary"], briefs))
            for lead, ms, i in _pool(doing, planned, briefs).get(IN_PROGRESS, [])]


def plan_lines(doing: list[dict], planned: list[dict], briefs: dict[str, dict] | None = None) -> list[str]:
    briefs = briefs or {}
    pool = _pool(doing, planned, briefs)
    lines = []
    review = pool.get(REVIEW, [])
    if review:
        lines.append(f"- Дев-шипінг {ship_keys([[lead] + ms for lead, ms, _ in review])} — за вашим словом.")
    lines += [_line(lead, ms, _text(lead, i["summary"], briefs)) for lead, ms, i in pool.get(TODO, [])][:TODO_SHOWN]
    if pool.get(BACKLOG):
        lines.append(_backlog_line(pool[BACKLOG], briefs))
    return lines or ["- Тікетів To Do / Backlog немає."]


def build_text(standup_date: date, logged: date, logged_min: int, done: list[dict], info: dict[str, dict],
               doing: list[dict], planned: list[dict], briefs: dict[str, dict] | None = None) -> str:
    briefs = briefs or {}
    lines = [f"Стендап — {WEEKDAYS[standup_date.weekday()]} {standup_date:%d.%m.%Y} "
             f"(залоговано за {accusative(logged)} {logged:%d.%m}: {hours(logged_min)} год)", "", "Зроблено", ""]
    blocks = done_blocks(done, info, briefs)
    for n, b in enumerate(blocks):
        lines += ([""] if n else []) + b
    if not blocks:
        lines.append("- Ворклогів за день немає.")
    lines += ["", "Робиться"]
    lines += doing_lines(doing, planned, briefs) or ["- Тікетів In Progress немає."]
    lines += ["", "У плані"] + plan_lines(doing, planned, briefs)
    return "\n".join(lines) + "\n"


def _quoted(names) -> str:
    return ", ".join(f'"{n}"' for n in names)


def generate(store: Store, client, project, logged: date) -> tuple[date, str]:
    """Текст чернетки за день logged (лише читання Jira). Повертає (дата стендапу, текст)."""
    done, total = done_items(store, logged)
    info = client.issues([it["key"] for it in done])
    keys = ", ".join(project.keys)
    doing = client.search(f"project in ({keys}) AND status in ({_quoted(DOING)}) AND assignee = currentUser()"
                          " ORDER BY updated DESC", fields=BRIEF_FIELDS, limit=DOING_LIMIT)
    planned = client.search(f"project in ({keys}) AND status in ({_quoted(PLANNED)}) AND assignee = currentUser()"
                            " ORDER BY priority DESC, updated DESC", fields=BRIEF_FIELDS, limit=PLANNED_LIMIT)
    sd = next_workday(logged, project.workdays)
    return sd, build_text(sd, logged, total, done, info, doing, planned, store.briefs())


def due_days(store: Store, project, today: date, lookback_days: int = 14) -> list[date]:
    """Дні, на які залоговано норму й стендапу ще немає (ні чернетки за цей день, ні будь-якого звіту на
    день стендапу — напр. імпортованого)."""
    out = []
    for d, m in sorted(ledger.busy_minutes(store).items()):
        if m < project.norm_min or d > today or d < project.since or d < today - timedelta(days=lookback_days):
            continue
        if d.weekday() not in project.workdays:
            continue
        if store.standup_for_logged(d.isoformat()) or store.standup_on(next_workday(d, project.workdays).isoformat()):
            continue
        out.append(d)
    return out


def import_name(filename: str) -> tuple[str, str] | None:
    """Ім'я файлу звіту → (дата стендапу, назва). standup-2026-11-13-morning.txt → ранковий."""
    m = re.match(r"^(?:morning-)?standup-(\d{4}-\d{2}-\d{2})(-morning)?\.(txt|md)$", filename)
    if not m:
        return None
    morning = filename.startswith("morning-") or bool(m.group(2))
    return m.group(1), "імпортовано" + (" · ранковий" if morning else "")


# ---------------------------------------------------------------- підсумок дня (закриття днів, DESIGN 29.11.2026 §4)

DAY_COMMITS_PER_TICKET = 3     # тем комітів на тікет у «Зроблено»; решта — «ще N»
DAY_COMMIT_SUBJECT_MAX = 90


def hm(seconds: float) -> str:
    """Тривалість для людини: «0 хв», «25 хв», «2 год», «2 год 05 хв» (хвилини — найближча ціла)."""
    if seconds <= 0:
        return "0 хв"
    m = math.floor(seconds / 60 + 0.5)   # half-up, як Math.round на сторінці (round() у Python — до парного)
    if m == 0:
        return "менше хвилини"
    h, mm = divmod(m, 60)
    if not h:
        return f"{mm} хв"
    return f"{h} год {mm:02d} хв" if mm else f"{h} год"


def _short(subject: str) -> str:
    s = re.sub(r"\s+", " ", subject).strip()
    return s if len(s) <= DAY_COMMIT_SUBJECT_MAX else s[:DAY_COMMIT_SUBJECT_MAX - 1].rstrip() + "…"


def _commit_ref(c: dict) -> str:
    return f"{c['sha'][:7]} {_short(c['subject'])}"


def _open_since(day: date, open_from: str | None) -> str:
    if not open_from:
        return ""
    when = datetime.fromisoformat(open_from)
    return when.strftime("%H:%M") if when.date() == day else when.strftime("%d.%m %H:%M")


def day_text(snapshot: dict, titles: dict[str, str] | None = None) -> str:
    """Український підсумок закритого дня зі знімка (algo 1): детермінований, без LLM і без Jira. Назви задач — з
    параметра або зі знімка (`titles`). Опис роботи — як записано, повністю, без markdown."""
    titles = titles if titles is not None else snapshot.get("titles") or {}
    day = date.fromisoformat(snapshot["day"])
    cal, tsum = snapshot["calendar_sec"], snapshot["tickets_sum_sec"]
    works = {w["id"]: w for w in snapshot["works"]}
    commits = snapshot.get("commits")
    lines = [f"Підсумок дня: {WEEKDAYS[day.weekday()]}, {day:%d.%m.%Y}"]
    if cal > 0:
        lines.append(f"Фактичний час дня: {hm(cal)} ({snapshot['first']}–{snapshot['last']}, "
                     "перекриття пораховано один раз).")
    else:
        lines.append("Фактичний час дня: 0 хв (записів часу немає).")
    if snapshot["parallel_sec"] > 0:
        lines.append(f"За тікетами разом: {hm(tsum)} — більше за фактичний час, бо {hm(snapshot['parallel_sec'])} "
                     "роботи йшли паралельно (кілька агентів).")

    timed = {t["key"] for t in snapshot["tickets"]}
    shown: set[int] = set()
    rows = sorted(snapshot["tickets"], key=lambda t: (t["key"] is None, -t["sec"], t["key"] or ""))
    if rows:
        lines += ["", "Зроблено:"]
    for t in rows:
        key = t["key"]
        head = f"- {key or 'Без тікета'} — {hm(t['sec'])}"
        if t["batch"]:
            n = max(len(works[w]["tickets"]) for w in t["works"])
            head += f" (пачка, тікетів: {n}; час кожному повністю)"
        descs: list[str] = []
        for wid in t["works"]:   # опис пачки — один раз, під першим тікетом, де вона трапилась
            d = sentence(works[wid]["description"])
            if d and (wid not in shown or len(works[wid]["tickets"]) <= 1) and d not in descs:
                descs.append(d)
            shown.add(wid)
        title = sentence(titles[key]) if key in titles else ""
        if title:
            lines.append(f"{head}: {title}")
        elif descs:
            lines.append(f"{head}: {descs.pop(0)}")
        else:
            lines.append(f"{head}.")
        lines += [f"  {d}" for d in descs]
        mine = [c for c in (commits or []) if key and key in c["tickets"]]
        if mine:
            extra = len(mine) - DAY_COMMITS_PER_TICKET
            lines.append("  Коміти: " + "; ".join(_commit_ref(c) for c in mine[:DAY_COMMITS_PER_TICKET])
                         + (f"; ще {extra}." if extra > 0 else "."))

    if commits:
        loose: dict[str, list[dict]] = {}
        for c in commits:
            for k in (c["tickets"] or ["інше"]):
                if k not in timed:
                    loose.setdefault(k, []).append(c)
        if loose:
            lines += ["", "Коміти без записаного часу:"]
            for k in sorted(loose, key=lambda k: (k == "інше", k)):
                cs = loose[k]
                extra = len(cs) - DAY_COMMITS_PER_TICKET
                lines.append(f"- {k}: {len(cs)} (" + "; ".join(_commit_ref(c) for c in cs[:DAY_COMMITS_PER_TICKET])
                             + (f"; ще {extra}" if extra > 0 else "") + ").")

    doing = [w for w in snapshot["works"] if w["open_at_midnight"]]
    if doing:
        lines += ["", "Робиться (запис відкритий на кінець дня, триває далі):"]
        for w in sorted(doing, key=lambda w: w["id"]):
            lines.append(f"- {', '.join(w['tickets']) or 'Без тікета'} — запис #{w['id']} з "
                         f"{_open_since(day, w.get('open_from'))}.")

    notes = []
    for f in snapshot["flags"]:
        if f["kind"] == "override":
            notes.append(f"- Робота #{f['work_id']}: години правлено вручну ({hm(f['override_min'] * 60)}) — "
                         "у дні враховано фактичні інтервали.")
        elif f["kind"] == "estimate":
            notes.append(f"- Робота #{f['work_id']} — оцінка з дат комітів (seed).")
    if snapshot.get("commits_error"):
        notes.append(f"- Коміти недоступні: {snapshot['commits_error']}.")
    if notes:
        lines += ["", "Примітки:"] + notes
    return "\n".join(lines) + "\n"
