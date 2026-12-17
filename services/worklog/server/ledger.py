"""Зведення таблиці: рядки робіт, що з них залоговано в Jira, статуси й підсумки (в межах проєкту).

Зіставлення ворклогу Jira з рядком (по черзі):
  1. властивість ворклогу сервісу (jira.property_key) (row_id) — ворклог записав сервіс;
  2. ручне зіставлення (таблиця matches);
  3. підказка seed: той самий тікет і started (пояс проєкту, до хвилини);
  4. за тікетом і датою: єдиний не покритий повністю рядок із тікетами рівно [тікет], у якому є
     інтервал роботи в день ворклогу (пояс проєкту).
Немає збігу за датою, але є такі рядки з роботою, що почалась не пізніше дня ворклогу, — ворклог іде
в «без рядка» з цими кандидатами (ручне зіставлення; рахується в «залоговано»). Жодного кандидата —
сирота: adopt_orphans створює для неї рядок source="jira"; такий рядок можна перевʼязати на інший
(match), і тоді він зникає сам.

Покриття рядка записами розкладу (група = розклад × рядок):
  - записаний запис, що в Jira змінено (started або тривалість) — «розбіжність»;
  - розклад done: усі записи є — покрито covers_min рядка; якогось немає — «розбіжність»;
  - розклад committing/failed (недописаний): покрито пропорційно записаному, решта лишається в
    буфері, розклад видно як «недописаний» — його можна дописати або скасувати;
  - розклад abandoned (скасований): записане покриває своїми хвилинами, незаписане — у буфері.
Ручні ворклоги покривають своїми хвилинами. «У буфері» = незалоговане з усіх рядків.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from scheduler import TZ
from store import Store, from_utc_str

UNFINISHED = ("committing", "failed")


def _local(s: str, tz=TZ):
    return from_utc_str(s).astimezone(tz)


def _fmt(s: str, tz=TZ) -> str:
    return _local(s, tz).strftime("%Y-%m-%d %H:%M")


def _visible(store: Store, exclude_schedule: str | None) -> list[dict]:
    """Копія Jira без записів розкладу exclude_schedule — і з властивістю, і без неї (знайдені за
    точним started і тривалістю, якщо Jira властивість не зберегла)."""
    wls = store.jira_worklogs()
    if not exclude_schedule:
        return wls
    gone = {x["id"] for x in wls if x["prop_schedule_id"] == exclude_schedule}
    by_key = defaultdict(list)
    for x in wls:
        by_key[x["issue_key"]].append(x)
    for e in store.expected():
        if e["schedule_id"] == exclude_schedule:
            hit = _find(by_key[e["issue_key"]], exclude_schedule, e)
            if hit:
                gone.add(hit["id"])
    return [x for x in wls if x["id"] not in gone]


def _assign(store: Store, exclude_schedule: str | None = None):
    works = {w["id"]: w for w in store.list_works()}
    minutes = {i: store.work_minutes(w) for i, w in works.items()}
    wls = _visible(store, exclude_schedule)
    manual = store.matches()          # рішення людини — остаточні
    auto = store.matches(auto=True)   # дзеркала сервісу — переоцінюються щоразу
    hints = defaultdict(list)
    for w in works.values():
        if w["hint_key"]:
            hints[(w["hint_key"], w["hint_started"])].append(w["id"])
    # записи сервісу, у яких Jira не зберегла властивість: за точним (тікет, started, тривалість)
    exp_rows = {(e["issue_key"], e["started_utc"], e["seconds"]): e["row_id"] for e in store.expected()
                if e["schedule_id"] != exclude_schedule}
    assign, unmatched, orphans = {}, {}, []
    rest = []
    for x in wls:
        k = (x["issue_key"], x["started_utc"], x["seconds"])
        if x["prop_row_id"] is not None and x["prop_row_id"] in works:
            assign[x["id"]] = x["prop_row_id"]
        elif x["prop_schedule_id"] is None and exp_rows.get(k) in works:
            assign[x["id"]] = exp_rows[k]
        elif x["id"] in manual and manual[x["id"]] in works:
            assign[x["id"]] = manual[x["id"]]
        elif len(h := hints.get((x["issue_key"], _local(x["started_utc"], store.tz).strftime("%Y-%m-%dT%H:%M")),
                                [])) == 1:
            assign[x["id"]] = h[0]
        else:
            rest.append(x)
    covered = defaultdict(int)
    by_id = {x["id"]: x for x in wls}
    for wid, rid in assign.items():
        covered[rid] += by_id[wid]["seconds"] // 60
    for x in rest:
        day = _local(x["started_utc"], store.tz).date()
        cands, same_day = [], []
        for i, w in works.items():
            if w["tickets"] != [x["issue_key"]] or covered[i] >= minutes[i] or w["source"] == "jira":
                continue
            days = {_local(iv["start_utc"], store.tz).date() for iv in w["intervals"]}
            if w["intervals"] and min(days) > day:
                continue
            cands.append(i)
            if day in days:
                same_day.append(i)
        mins = x["seconds"] // 60
        same_day = [i for i in same_day if mins <= minutes[i] - covered[i]]  # переходить, лише якщо вміщається
        if len(same_day) == 1:  # рядок тієї самої роботи (з дзеркала теж переходить сюди)
            assign[x["id"]] = same_day[0]
            covered[same_day[0]] += mins
        elif cands:  # є незакритий рядок цього тікета — це кандидат, не окрема робота: ручне зіставлення
            unmatched[x["id"]] = cands
        elif auto.get(x["id"]) in works:  # дзеркало лише коли кандидатів немає
            assign[x["id"]] = auto[x["id"]]
        else:
            orphans.append(x)
    return works, minutes, wls, assign, unmatched, orphans


def adopt_orphans(store: Store) -> int:
    """Рядки для ворклогів-сиріт; рядки source=jira, що лишились без ворклогу (видалено в Jira або
    перевʼязано на інший рядок), прибираються. Атомарно."""
    with store.tx():
        works, _, _, assign, _, orphans = _assign(store)
        alive = set(assign.values())
        for wid, w in works.items():
            if w["source"] == "jira" and wid not in alive and not w["intervals"]:
                store.delete_jira_row(wid)
        for x in orphans:
            wid = store.create_work([x["issue_key"]], x["comment"] or "", "jira", minutes=x["seconds"] // 60)
            store.set_match(x["id"], wid, auto=True)
        return len(orphans)


def _find(jira: list[dict], sid: str, e: dict) -> dict | None:
    for x in jira:
        if x["prop_schedule_id"] == sid and x["prop_seq"] == e["seq"]:
            return x
    for x in jira:
        if x["prop_schedule_id"] is None and x["started_utc"] == e["started_utc"] and x["seconds"] == e["seconds"]:
            return x
    return None


def build_state(store: Store, exclude_schedule: str | None = None) -> dict:
    """Знімок під замком сховища (синхронізація з Jira не вклинюється посередині).
    exclude_schedule — порахувати так, ніби цього розкладу не було (перевірка застарілості)."""
    with store.lock:
        return _build(store, exclude_schedule)


def _build(store: Store, exclude_schedule: str | None) -> dict:
    tz = store.tz
    works, minutes, wls, assign, unmatched, orphans = _assign(store, exclude_schedule)
    by_work = defaultdict(list)
    for x in wls:
        if x["id"] in assign:
            by_work[assign[x["id"]]].append(x)
    exp = defaultdict(list)
    for e in store.expected():
        if e["schedule_id"] != exclude_schedule:
            exp[(e["schedule_id"], e["row_id"])].append(e)
    sched_status = {sid: (store.get_schedule(sid) or {}).get("status") for sid in {k[0] for k in exp}}
    fit = store.fit_matches()
    jira_by_key = defaultdict(list)
    for x in wls:
        jira_by_key[x["issue_key"]].append(x)

    rows = []
    sums = {"done_min": 0, "logged_min": 0, "buffer_min": 0}
    for rid, w in works.items():
        mine = by_work.get(rid, [])
        if w["source"] == "jira" and not mine and not w["intervals"]:
            continue  # дзеркало, чий ворклог перейшов до рядка роботи: прибере adopt_orphans
        covered, discrepancy, pending, bad = 0, False, [], set()
        service_ids = set()
        for (sid, row), entries in exp.items():
            if row != rid:
                continue
            status = sched_status.get(sid)
            present_sec = total_sec = n_present = actual_sec = 0
            changed = False
            for e in entries:
                total_sec += e["seconds"]
                hit = _find(jira_by_key[e["issue_key"]], sid, e)
                if not hit:
                    continue
                service_ids.add(hit["id"])
                actual_sec += hit["seconds"]
                if hit["started_utc"] == e["started_utc"] and hit["seconds"] == e["seconds"]:
                    n_present += 1
                    present_sec += e["seconds"]
                else:
                    changed = True
            covers = entries[0]["covers_min"]
            # частка «було», що відповідає фактично наявному в Jira (без обрізання: якщо в Jira
            # більше, ніж зроблено, — це видно як covered > minutes → «розбіжність»)
            actual_cov = covers * actual_sec // total_sec if total_sec else 0
            if status == "abandoned":  # скасовано або прийнято як є в Jira: покриває фактично наявне
                covered += actual_cov
            elif changed or (n_present < len(entries) and status in ("done", "mismatch")):
                discrepancy = True
                bad.add(sid)
                covered += actual_cov
            elif n_present == len(entries):
                covered += covers
            else:  # недописаний: пропорційно записаному, решта — у буфері
                covered += covers * present_sec // total_sec if total_sec else 0
                pending.append(sid)
        # зовнішні ворклоги, зараховані як «вмістити»: разом покривають рядок повністю (після since)
        fit_ids = [wid for wid, r in fit.items() if r == rid]
        if fit_ids:
            present = {x["id"]: x for x in mine}
            if all(f in present for f in fit_ids):
                covered += minutes[rid] - store.pre_since_minutes(w)
            else:  # частину видалено в Jira — розбіжність, покрито лише наявне
                discrepancy = True
                covered += sum(present[f]["seconds"] // 60 for f in fit_ids if f in present)
            service_ids |= {f for f in fit_ids if f in present}
        for x in mine:
            if x["id"] not in service_ids:
                covered += x["seconds"] // 60
        logged_by_date = defaultdict(int)
        for x in mine:
            logged_by_date[_local(x["started_utc"], tz).date().isoformat()] += x["seconds"] // 60
        logged_min = sum(logged_by_date.values())
        m = minutes[rid]
        pre = store.pre_since_minutes(w)  # до обліку: сервіс не логує, у буфер не йде
        if covered > m - pre and not w["accepted"]:
            discrepancy = True  # у Jira більше, ніж зроблено після since (напр. записано двічі)
        if discrepancy:
            status = "розбіжність"
        elif covered == 0 and logged_min == 0 and pre >= m:
            status = "до обліку"
        elif covered == 0 and logged_min == 0:
            status = "буфер"
        elif covered >= m - pre:
            status = "залоговано"
        else:
            status = "частково"
        ivs = w["intervals"]
        rows.append({
            "id": rid, "tickets": w["tickets"], "description": w["description"], "source": w["source"],
            "estimate": w["estimate"], "minutes": m, "open": any(iv["end_utc"] is None for iv in ivs),
            "manual_hours": w["minutes_override"] is not None and bool(ivs),
            "done_from": _fmt(ivs[0]["start_utc"], tz) if ivs else None,
            "done_to": _fmt(max(iv["end_utc"] or ivs[-1]["start_utc"] for iv in ivs), tz) if ivs else None,
            "logged": [{"date": d, "minutes": v} for d, v in sorted(logged_by_date.items())],
            "worklogs": [{"id": x["id"], "ticket": x["issue_key"], "started": _fmt(x["started_utc"], tz),
                          "minutes": x["seconds"] // 60, "service": x["id"] in service_ids} for x in mine],
            "logged_min": logged_min, "covered_min": covered, "status": status, "pre_since_min": pre,
            "pending_schedules": sorted(set(pending)), "discrepant_schedules": sorted(bad),
        })
        sums["done_min"] += m
        sums["logged_min"] += logged_min
        sums["buffer_min"] += max(0, m - pre - covered)
    sums["logged_min"] += sum(x["seconds"] // 60 for x in wls if x["id"] in unmatched)
    rows.sort(key=row_order)
    um = [{"worklog_id": x["id"], "ticket": x["issue_key"], "started": _fmt(x["started_utc"], tz),
           "minutes": x["seconds"] // 60, "comment": x["comment"], "candidates": unmatched[x["id"]]}
          for x in wls if x["id"] in unmatched]
    um += [{"worklog_id": x["id"], "ticket": x["issue_key"], "started": _fmt(x["started_utc"], tz),
            "minutes": x["seconds"] // 60, "comment": x["comment"], "candidates": []} for x in orphans]
    pend = [{"id": s["id"], "status": s["status"], "created_at": s["created_at"],
             "rows": sorted({e["row_id"] for e in s["payload"].get("entries", [])}),
             "entries": len(s["payload"].get("entries", []))}
            for s in store.schedules(UNFINISHED) if s["id"] != exclude_schedule]
    return {"summary": sums, "rows": rows, "unmatched": um, "pending": pend}


# Порядок за замовчуванням (замовник 19.11): незалоговане згори, далі залоговане; усередині — за часом роботи.
STATUS_RANK = {"розбіжність": 0, "буфер": 0, "частково": 0, "до обліку": 1, "залоговано": 2}


def row_order(r: dict):
    return (STATUS_RANK.get(r["status"], 0), r["done_from"] or "9999", r["id"])


def busy(store: Store, exclude_schedule: str | None = None) -> dict[date, list]:
    out = defaultdict(list)
    for x in _visible(store, exclude_schedule):
        s = _local(x["started_utc"], store.tz)
        out[s.date()].append((s, s + timedelta(seconds=x["seconds"])))
    return dict(out)


def busy_minutes(store: Store, exclude_schedule: str | None = None) -> dict[date, int]:
    return {d: sum(int((b - a).total_seconds() // 60) for a, b in v)
            for d, v in busy(store, exclude_schedule).items()}


def own_work(store: Store) -> dict[str, int]:
    out = defaultdict(int)
    for w in store.list_works():
        if len(w["tickets"]) == 1:
            out[w["tickets"][0]] += store.work_minutes(w)
    return dict(out)


# ---- інваріант запису: у Jira на тікеті не більше, ніж зроблено ----

def done_by_ticket(store: Store) -> tuple[dict[str, int], dict[str, date | None]]:
    """Зроблене на тікеті і перший день роботи на ньому.
    Рядки проєкту: рядок-пачка рахується кожному своєму тікету повністю (верхня межа). Дзеркала Jira
    (source=jira — окрема робота, залогована руками; ворклог без кандидата серед рядків) — теж
    зроблене, їхній «день роботи» — день їхнього ворклогу. Ворклог, що є кандидатом незакритого рядка
    («без рядка»), дзеркалом не стає і до зробленого не додається — так ручний дубль лишається видимим
    інваріанту. Перший день None — є рядок без інтервалів (seed): тоді рахується вся історія Jira."""
    done, first = defaultdict(int), {}
    _, _, wls, assign, _, _ = _assign(store)  # дзеркало рахується лише з ворклогом, який воно ЗАРАЗ має
    wl_day = {x["id"]: _local(x["started_utc"], store.tz).date() for x in wls}
    by_mirror = defaultdict(list)
    for wid, rid in assign.items():
        by_mirror[rid].append(wl_day[wid])
    for w in store.list_works():
        m = store.work_minutes(w) - store.pre_since_minutes(w)  # до обліку не логується — і не рахується
        if w["source"] == "jira":
            if not by_mirror.get(w["id"]):
                continue  # дзеркало без ворклогу — прибирається adopt_orphans
            d0 = min(by_mirror[w["id"]])
        else:
            d0 = min((_local(iv["start_utc"], store.tz).date() for iv in w["intervals"]), default=None)
        for t in w["tickets"]:
            done[t] += m
            if t not in first:
                first[t] = d0
            elif first[t] is not None:
                first[t] = None if d0 is None else min(first[t], d0)
    if store.since:  # межа історії — не раніше since проєкту (до нього ні зроблене, ні Jira не рахуються)
        first = {t: max(d, store.since) if d else store.since for t, d in first.items()}
    return dict(done), first


def entry_shares(store: Store) -> dict[tuple[str, int], tuple[int, int]]:
    """(schedule_id, seq) → (covers_min групи «розклад × рядок», сума запланованих секунд групи).
    Частка запису = covers × секунди / сума: для запланованого — заплановані секунди, для наявного
    в Jira — фактичні (як у _build), тож скорочений руками й прийнятий ворклог покриває менше."""
    groups = defaultdict(list)
    for e in store.expected():
        groups[(e["schedule_id"], e["row_id"])].append(e)
    out = {}
    for es in groups.values():
        total = sum(e["seconds"] for e in es)
        for e in es:
            out[(e["schedule_id"], e["seq"])] = (es[0]["covers_min"], total)
    return out


def share(shares: dict, key, seconds: int) -> float:
    covers, total = shares[key]
    return covers * seconds / total if total else 0.0


def coverage_in_jira(store: Store, worklogs: list[dict], since: date | None, shares: dict) -> float:
    """Скільки «зробленого» вже покривають ворклоги тікета (з дня since; None — уся історія):
    запис сервісу — своєю часткою розкладу за фактичними секундами, решта — своїми хвилинами."""
    exact = {(e["issue_key"], e["started_utc"], e["seconds"]): (e["schedule_id"], e["seq"]) for e in store.expected()}
    # ворклоги «як вмістити»: частка зробленого рядка пропорційно своїм секундам серед зарахованих
    fit, fit_share = store.fit_matches(), {}
    if fit:
        secs = {x["id"]: x["seconds"] for x in store.jira_worklogs()}
        works = {w["id"]: w for w in store.list_works()}
        for rid in set(fit.values()):
            ids = [f for f, r in fit.items() if r == rid]
            tot = sum(secs.get(f, 0) for f in ids)
            w = works.get(rid)
            net = store.work_minutes(w) - store.pre_since_minutes(w) if w else 0
            for f in ids:
                fit_share[f] = net * secs.get(f, 0) / tot if tot else 0
    total = 0.0
    for w in worklogs:
        if since and _local(w["started_utc"], store.tz).date() < since:
            continue
        if w["id"] in fit_share:
            total += fit_share[w["id"]]
            continue
        p = w.get("prop") or {}
        key = (p.get("schedule_id"), p.get("seq")) if p else exact.get((w["issue_key"], w["started_utc"], w["seconds"]))
        total += share(shares, key, w["seconds"]) if key in shares else w["seconds"] / 60
    return total


# ---- перерозподіл дня: які наявні записи сервіс може змінити ----

def movable(store: Store, d: date) -> list[dict]:
    """Ворклоги дати d (пояс проєкту), які перерозподіл дня може змінити: записані сервісом
    (властивість ворклогу сервісу (jira.property_key)), розклад «done», і в Jira рівно те, що записано (started і тривалість
    збігаються з очікуваним). Ручні, скасованих/недописаних розкладів і змінені в Jira — не чіпаються."""
    done = {s["id"] for s in store.schedules(("done",))}
    exp = {(e["schedule_id"], e["seq"]): e for e in store.expected()}
    out = []
    for x in store.jira_worklogs():
        s = _local(x["started_utc"], store.tz)
        if s.date() != d or x["prop_schedule_id"] not in done:
            continue
        e = exp.get((x["prop_schedule_id"], x["prop_seq"]))
        if not e or (e["issue_key"], e["started_utc"], e["seconds"]) != (x["issue_key"], x["started_utc"], x["seconds"]):
            continue
        out.append({"worklog_id": x["id"], "ticket": x["issue_key"], "start": s, "minutes": x["seconds"] // 60,
                    "schedule_id": x["prop_schedule_id"], "seq": x["prop_seq"],
                    "started_utc": x["started_utc"], "seconds": x["seconds"]})
    out.sort(key=lambda m: (m["start"], m["worklog_id"]))
    return out
