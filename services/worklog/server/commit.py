"""Синхронізація з Jira і запис розкладу.

Ідемпотентність: розклад має сталий id; кожен запис несе властивість ворклогу сервісу (jira.property_key)
{row_id, schedule_id, seq}. Перед кожним POST ворклоги тікета перечитуються, і запис пропускається,
якщо в Jira вже є ворклог з тією ж (schedule_id, seq) або ворклог без властивості з тим самим
started (UTC) і тривалістю. Після запису — перечитування й звірка за вмістом, не за кодом відповіді.

Перерозподіл дня (payload["updates"]): перед новими записами наявні ворклоги сервісу змінюються PUT-ом.
Ідемпотентно: у Jira вже «стане» — пропуск; «було» — PUT; інше (змінено руками, видалено) — зупинка.
Після кожної зміни очікуване в базі оновлюється (started, тривалість), covers_min лишається — рядок
і далі вважається залогованим повністю, а не «розбіжністю».
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from jira import JiraClient, JiraError, check_key
from scheduler import TZ
import ledger
from store import Store, parse_dt, to_utc_str


DIRECT_READ_DAYS = 30  # тікети записів сервісу за останні N днів читаються напряму (індекс JQL відстає)


def sync(store: Store, client: JiraClient, since: date, keys: list[str] | None = None) -> int:
    rows = client.my_worklogs(since, keys)
    if keys is None:
        # пошук JQL може відставати від щойно записаного: тікети, куди писав сервіс, читаються напряму,
        # щоб повна заміна копії не «видалила» свіжий запис і не зробила з нього розбіжність
        seen = {r["issue_key"] for r in rows}
        recent = to_utc_str(store.clock() - timedelta(days=DIRECT_READ_DAYS))
        for k in sorted({e["issue_key"] for e in store.expected() if e["started_utc"] >= recent} - seen):
            rows += client.issue_worklogs(k, since)
    # повне читання замінює всю копію проєкту (зниклі в Jira ворклоги зникають і тут);
    # читання окремих тікетів — лише їх, від since
    store.replace_jira_worklogs(rows, to_utc_str(datetime.combine(since, time(0), store.tz)) if keys else None, keys)
    store.meta_set("last_sync", to_utc_str(store.clock()))
    return len(rows)


def find_written(existing: list[dict], sid: str, e: dict) -> dict | None:
    """Ворклог у Jira, що вже відповідає запису розкладу e (за властивістю або точним збігом)."""
    for w in existing:
        p = w.get("prop") or {}
        if p.get("schedule_id") == sid and p.get("seq") == e["seq"]:
            return w
    for w in existing:
        if not w.get("prop") and w["started_utc"] == e["started_utc"] and w["seconds"] == e["seconds"]:
            return w
    return None


def expected_entries(sid: str, payload: dict, tz=TZ) -> list[dict]:
    covers = payload.get("covers", {})
    return [{"seq": e["seq"], "row_id": e["row_id"], "issue_key": e["ticket"],
             "started_utc": to_utc_str(parse_dt(e["start"], tz)), "seconds": int(e["minutes"]) * 60,
             "covers_min": int(covers.get(str(e["row_id"]), 0)), "comment": e.get("comment", ""),
             "start": parse_dt(e["start"], tz)}
            for e in payload.get("entries", [])]


def _apply_updates(store: Store, client: JiraClient, updates: list[dict], rep: dict) -> None:
    """PUT наявних ворклогів перерозподілу дня; помилка — ValueError/JiraError (обробляє викликач)."""
    for u in updates:
        new_start = parse_dt(u["start"], store.tz)
        new = (to_utc_str(new_start), int(u["minutes"]) * 60)
        w = next((x for x in client.issue_worklogs(u["ticket"], None) if x["id"] == str(u["worklog_id"])), None)
        if w is None:
            raise ValueError(f"ворклогу {u['ticket']} #{u['worklog_id']} у Jira немає — перерозподіл зупинено")
        cur = (w["started_utc"], w["seconds"])
        if cur == new:
            rep["skipped"] += 1
        elif cur == (u["old_started_utc"], u["old_seconds"]):
            client.update_worklog(u["ticket"], str(u["worklog_id"]), new_start, new[1])
            rep["updated"] += 1
        else:
            raise ValueError(f"ворклог {u['ticket']} #{u['worklog_id']} у Jira змінено поза сервісом — "
                             "перерозподіл зупинено, зробіть новий перегляд")
        store.update_expected(u["schedule_id"], int(u["seq"]), new[0], new[1])


def commit_schedule(store: Store, client: JiraClient, sid: str, since: date | None = None) -> dict:
    rep = {"schedule_id": sid, "written": 0, "updated": 0, "skipped": 0, "verified": 0, "mismatched": 0,
           "mismatches": [], "error": None}
    sched = store.get_schedule(sid)
    if not sched:
        rep["error"] = f"розкладу {sid} немає"
        return rep
    payload = sched["payload"]
    updates = payload.get("updates") or []
    if payload.get("errors") or not (payload.get("entries") or updates):
        rep["error"] = "розклад має помилки або порожній — запис не виконується"
        return rep
    if not client.allow_write:
        rep["error"] = "запис у Jira вимкнено для цього проєкту (writes_enabled: false у projects.yaml)"
        return rep
    try:
        for e in payload["entries"] + updates:
            check_key(e["ticket"], client.keys)
    except ValueError as ex:
        rep["error"] = str(ex)
        return rep
    entries = expected_entries(sid, payload, store.tz)
    first = min([e["start"].astimezone(store.tz).date() for e in entries]
                + [parse_dt(u["start"], store.tz).astimezone(store.tz).date() for u in updates])
    since = since or first  # вікно читання не нижче since проєкту
    keys = list(dict.fromkeys([e["issue_key"] for e in entries] + [u["ticket"] for u in updates]))

    if sched["status"] not in ("done", "mismatch"):
        was = sched["status"]
        store.add_expected(sid, entries)
        store.set_schedule_status(sid, "committing")
        try:
            # спершу стиснути наявне (перерозподіл дня), потім — нові записи; частки рахуються вже після змін
            _apply_updates(store, client, updates, rep)
            shares = ledger.entry_shares(store)
            done, first = ledger.done_by_ticket(store)
            for key in [k for k in keys if any(x["issue_key"] == k for x in entries)]:
                for e in [x for x in entries if x["issue_key"] == key]:
                    # уся історія тікета: і find_written, і інваріант бачать усе, що є в Jira
                    existing = client.issue_worklogs(key, None)
                    if find_written(existing, sid, e):
                        rep["skipped"] += 1
                        continue
                    # ІНВАРІАНТ: у Jira на тікеті (з першого дня роботи на ньому) + ще не записане
                    # з цього розкладу ≤ зроблене на тікеті. Інакше — це подвійний облік.
                    in_jira = ledger.coverage_in_jira(store, existing, first.get(key), shares)
                    planned = sum(ledger.share(shares, (sid, x["seq"]), x["seconds"]) for x in entries
                                  if x["issue_key"] == key and not find_written(existing, sid, x))
                    if in_jira + planned > done.get(key, 0) + 0.5:
                        rep["error"] = (f"на {key} у Jira вже {in_jira / 60:.2f} год, зроблено {done.get(key, 0) / 60:.2f} год "
                                        f"— ще {planned / 60:.2f} год дали б подвійний облік; запис зупинено")
                        if rep["written"] or rep["skipped"] or rep["updated"] or was == "failed":
                            store.set_schedule_status(sid, "failed")
                        else:  # нічого не записано — назад у чернетку, без очікуваних записів
                            store.revert_to_draft(sid)
                        return rep
                    client.add_worklog(key, e["start"], e["seconds"], e["comment"],
                                       {"row_id": e["row_id"], "schedule_id": sid, "seq": e["seq"]})
                    rep["written"] += 1
        except (JiraError, PermissionError, ValueError) as ex:
            rep["error"] = str(ex)
            store.set_schedule_status(sid, "failed")
            try:
                sync(store, client, since, keys)
            except Exception:  # noqa: BLE001 — головна помилка вже в rep
                pass
            return rep
        except Exception as ex:  # noqa: BLE001 — розклад не має застрягти в committing
            rep["error"] = f"неочікувана помилка: {type(ex).__name__}: {ex}"
            store.set_schedule_status(sid, "failed")
            return rep

    try:
        sync(store, client, since, keys)
    except JiraError as ex:
        rep["error"] = f"записано, але перечитати Jira не вдалося: {ex}"
        store.set_schedule_status(sid, "failed")
        return rep
    current = store.jira_worklogs()
    for e in entries:
        w = find_written([dict(x, prop=_prop(x)) for x in current if x["issue_key"] == e["issue_key"]], sid, e)
        if w and w["started_utc"] == e["started_utc"] and w["seconds"] == e["seconds"]:
            rep["verified"] += 1
        else:
            rep["mismatched"] += 1
            rep["mismatches"].append({"seq": e["seq"], "ticket": e["issue_key"], "started_utc": e["started_utc"],
                                      "seconds": e["seconds"], "jira": w and {"started_utc": w["started_utc"],
                                                                              "seconds": w["seconds"]}})
    by_id = {x["id"]: x for x in current}
    for u in updates:
        w = by_id.get(str(u["worklog_id"]))
        want = (to_utc_str(parse_dt(u["start"], store.tz)), int(u["minutes"]) * 60)
        if w and (w["started_utc"], w["seconds"]) == want:
            rep["verified"] += 1
        else:
            rep["mismatched"] += 1
            rep["mismatches"].append({"worklog_id": u["worklog_id"], "ticket": u["ticket"], "started_utc": want[0],
                                      "seconds": want[1], "jira": w and {"started_utc": w["started_utc"],
                                                                         "seconds": w["seconds"]}})
    # усе записано, але Jira відрізняється — не «недописаний» (дописувати нічого), а «розбіжність»
    store.set_schedule_status(sid, "done" if rep["mismatched"] == 0 else "mismatch")
    if rep["mismatched"]:
        rep["error"] = "записано, але в Jira інакше — рядки позначено «розбіжність»; «Прийняти як у Jira» на рядку"
    return rep


def _prop(row: dict) -> dict | None:
    if row.get("prop_schedule_id") is None:
        return None
    return {"row_id": row["prop_row_id"], "schedule_id": row["prop_schedule_id"], "seq": row["prop_seq"]}
