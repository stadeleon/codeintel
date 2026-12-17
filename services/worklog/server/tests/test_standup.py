import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fakejira import EMAIL, TOKEN, FakeJira
from starlette.testclient import TestClient

import app as appmod
import ledger
import projects as projmod
import standup
from jira import JiraClient
from store import Db, open_store

HOST = "http://worklog.codeintel.localhost"
PROXY = "proxy-token-for-tests"
WD = {"start": "09:00", "end": "18:00", "lunch_start": "13:00", "lunch_end": "14:00"}
CFG = {"default": "demo", "projects": {"demo": {
    "timezone": "Europe/Warsaw", "workday": WD, "norm_hours": 8, "workdays": ["mon", "tue", "wed", "thu", "fri"],
    "jira": {"keys": ["DEMO"], "secrets": "c.env"}, "since": "2026-11-13", "writes_enabled": False}}}


class StandupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeJira()
        self.db = Db(os.path.join(self.tmp.name, "w.db"), clock=lambda: datetime(2026, 11, 19, 17, tzinfo=timezone.utc))
        ps, d = projmod.parse(CFG)
        self.hub = appmod.Hub(self.db, ps, d, lambda p: (lambda: JiraClient(self.fake.url, EMAIL, TOKEN, keys=p.keys,
                                                                             tz=p.tz)),
                              today=lambda p: date(2026, 11, 19))
        self.svc = self.hub.get("demo")
        self.store = self.svc.store
        f = self.fake
        f.issues.update({
            "DEMO-399": {"summary": "In-memory test DB", "status": "Done", "priority": "High"},
            "DEMO-403": {"summary": "Platform workspace slug", "status": "Done", "priority": "Medium"},
            "DEMO-418": {"summary": "Partner cabinet UI", "status": "In Progress", "priority": "High", "assignee": "acc-me"},
            "DEMO-417": {"summary": "Partner API", "status": "Ready to Review", "priority": "High", "assignee": "acc-me"},
            "DEMO-411": {"summary": "Invite codes", "status": "Ready to Review", "priority": "High", "assignee": "acc-me"},
            "DEMO-32": {"summary": "Foreign in progress", "status": "In Progress", "priority": "High", "assignee": "acc-x"},
            "DEMO-155": {"summary": "Foreign review", "status": "Ready to Review", "priority": "High"},
            "DEMO-421": {"summary": "E2E partner", "status": "To Do", "priority": "Highest", "assignee": "acc-me"},
            "DEMO-6": {"summary": "Low thing", "status": "Backlog", "priority": "Lowest", "assignee": "acc-me"},
            "DEMO-7": {"summary": "Someone else's", "status": "To Do", "priority": "Highest", "assignee": "acc-x"},
        })

    def tearDown(self):
        self.fake.close()
        self.db.close()
        self.tmp.cleanup()

    def log_day(self, day="2026-11-19", hours=(("DEMO-399", 5), ("DEMO-403", 3))):
        h = 9
        for key, n in hours:
            for _ in range(n):
                hh = h if h < 13 else h + 1
                self.fake.add(key, "acc-me", f"{day}T{hh:02d}:00:00.000+0100", 3600,
                              comment={"type": "doc", "version": 1, "content": [
                                  {"type": "paragraph", "content": [{"type": "text", "text": f"Work on {key}."}]}]})
                h += 1

    def test_draft_formed_when_norm_logged(self):
        self.log_day()
        r = self.svc.sync()
        self.assertEqual(r["standups"], ["2026-11-19"])
        s = self.store.standup_for_logged("2026-11-19")
        self.assertEqual((s["source"], s["standup_date"], s["edited"]), ("auto", "2026-11-20", False))
        self.assertEqual(s["text"], (
            "Стендап — пʼятниця 20.11.2026 (залоговано за четвер 19.11: 8 год)\n"
            "\n"
            "Зроблено\n"
            "\n"
            "Закрито:\n"
            "- DEMO-399: In-memory test DB [потрібен опис]\n"
            "- DEMO-403: Platform workspace slug [потрібен опис]\n"
            "\n"
            "Робиться\n"
            "- DEMO-418: Partner cabinet UI [потрібен опис]\n"
            "\n"
            "У плані\n"
            "- Дев-шипінг DEMO-417, 411 — за вашим словом.\n"
            "- DEMO-421: E2E partner [потрібен опис]\n"
            "- Далі з беклогу: DEMO-6.\n"))
        self.assertEqual(self.fake.posts, [])  # лише читання Jira
        self.assertEqual(self.svc.sync()["standups"], [])  # другий раз — без дубля

    def test_real_like_day_matches_manual_standup_shape(self):
        """Фікстура за реальним днем (пʼятниця 20.11.2026): форма як у ручних стендапів 10–18.11 —
        групи за етапом і епіком, «- DEMO-NN: суть», без годин по тікетах і без англійських описів ворклогів."""
        db = Db(os.path.join(self.tmp.name, "real.db"), clock=lambda: datetime(2026, 11, 23, 7, tzinfo=timezone.utc))
        self.addCleanup(db.close)
        ps, d = projmod.parse(CFG)
        hub = appmod.Hub(db, ps, d, lambda p: (lambda: JiraClient(self.fake.url, EMAIL, TOKEN, keys=p.keys, tz=p.tz)),
                         today=lambda p: date(2026, 11, 23))
        svc = hub.get("demo")
        f = self.fake
        f.issues.clear()
        me, rtr = "acc-me", "Ready to Review"
        f.issues.update({
            "DEMO-410": {"summary": "Partner program (Demo Club)", "status": "Backlog", "type": "Epic",
                         "priority": "Medium", "assignee": me},
            "DEMO-434": {"summary": "Partner: акаунт, зареєстрований за кодом, чекає ручної активації персоналом",
                         "status": rtr, "parent": "DEMO-410", "assignee": me},
            "DEMO-433": {"summary": "Partner: екран зміни профілю для персоналу", "status": rtr, "parent": "DEMO-410",
                         "assignee": me},
            "DEMO-429": {"summary": "Partner: статус “платить / тестує” по кожній запрошеній компанії", "status": rtr,
                         "parent": "DEMO-410", "assignee": me},
            "DEMO-411": {"summary": "Partner: коди запрошень", "status": rtr, "parent": "DEMO-410", "assignee": me},
            "DEMO-412": {"summary": "Partner: реєстрація за кодом", "status": rtr, "parent": "DEMO-410", "assignee": me},
            "DEMO-435": {"summary": "Тести: аудит тестів, що залежать від часу доби", "status": rtr, "assignee": me},
            "DEMO-425": {"summary": "Report exports: two simultaneous requests with one Idempotency-Key answer 409",
                         "status": rtr, "assignee": me},
            "DEMO-440": {"summary": "Денна квота: пояснити клієнтові, що ліміт скидається о 00:00 UTC", "status": rtr,
                         "assignee": me},
            "DEMO-423": {"summary": "Confluence: не перезаписувати незмінені сторінки", "status": "Ready to test on stage",
                         "assignee": me},
            "DEMO-436": {"summary": "Gateway: дати в журналі беруться з місцевого часу контейнера", "status": "In Progress",
                         "priority": "Medium", "assignee": me},
            "DEMO-327": {"summary": "Метрики API і `планувальника`", "status": "To Do", "priority": "Medium", "assignee": me},
            "DEMO-409": {"summary": "WebSocket: підписка звіряє власника", "status": "Backlog", "priority": "High",
                         "assignee": me},
            "DEMO-407": {"summary": "API: наступна хвиля async-обробників", "status": "Backlog", "priority": "Medium",
                         "assignee": me},
        })
        start = datetime(2026, 11, 20, 8, tzinfo=timezone.utc)  # 09:00 за Варшавою
        for key, quarters, note in (
                ("DEMO-434", 5, "Accounts signed up with an invitation code now wait for manual activation by staff."),
                ("DEMO-433", 3, "Staff profile settings screen."),
                ("DEMO-435", 5, "Follow-up after lead review."),
                ("DEMO-429", 2, "Partner cabinet: paying/testing status per invited company."),
                ("DEMO-425", 5, "Reports: two simultaneous export requests now get the first response."),
                ("DEMO-440", 3, "Daily limits UTC reset hint."),
                ("DEMO-423", 4, "Confluence generator keeps unchanged pages."),
                ("DEMO-436", 5, "Знайдено причину: час береться з контейнера. Далі виправлення.")):
            f.add(key, me, start.astimezone(ZoneInfo("Europe/Warsaw")).strftime("%Y-%m-%dT%H:%M:%S.000%z"),
                  quarters * 900, comment={"type": "doc", "version": 1, "content": [
                      {"type": "paragraph", "content": [{"type": "text", "text": note}]}]})
            start += timedelta(seconds=quarters * 900)
        self.assertEqual(svc.sync()["standups"], ["2026-11-20"])
        t = svc.store.standup_for_logged("2026-11-20")["text"]
        self.assertEqual(t, (
            "Стендап — понеділок 23.11.2026 (залоговано за пʼятницю 20.11: 8 год)\n"
            "\n"
            "Зроблено\n"
            "\n"
            "Уже на дев-сервері, на тестуванні:\n"
            "- DEMO-423: Confluence: не перезаписувати незмінені сторінки [потрібен опис]\n"
            "\n"
            "Partner program (Demo Club), DEMO-410 — готово й перевірено, чекає вашого слова на дев-шипінг:\n"
            "- DEMO-434: акаунт, зареєстрований за кодом, чекає ручної активації персоналом [потрібен опис]\n"
            "- DEMO-433: екран зміни профілю для персоналу [потрібен опис]\n"
            "- DEMO-429: статус “платить / тестує” по кожній запрошеній компанії [потрібен опис]\n"
            "\n"
            "Готово й перевірено, чекає вашого слова на дев-шипінг:\n"
            "- DEMO-435: Тести: аудит тестів, що залежать від часу доби [потрібен опис]\n"
            "- DEMO-425: Report exports: two simultaneous requests with one Idempotency-Key answer 409 [потрібен опис]\n"
            "- DEMO-440: Денна квота: пояснити клієнтові, що ліміт скидається о 00:00 UTC [потрібен опис]\n"
            "\n"
            "Робота триває:\n"
            "- DEMO-436: Gateway: дати в журналі беруться з місцевого часу контейнера [потрібен опис]\n"
            "\n"
            "Робиться\n"
            "- DEMO-436: Gateway: дати в журналі беруться з місцевого часу контейнера [потрібен опис]\n"
            "\n"
            "У плані\n"
            "- Дев-шипінг DEMO-440, 433–435, 429, 425, 411, 412 — за вашим словом.\n"
            "- DEMO-327: Метрики API і планувальника [потрібен опис]\n"
            "- Далі з беклогу: DEMO-409, DEMO-407.\n"))
        for md in ("#", "**", "`", "|"):  # простий текст для копі-пасти
            self.assertNotIn(md, t)
        self.assertNotIn("год:", t)  # години — лише в шапці
        self.assertNotIn("Staff profile settings", t)  # описи ворклогів не потрапляють (і англійські, і українські)
        self.assertNotIn("знайдено причину", t)
        self.assertEqual(f.posts, [])

    def test_plain_text_helpers(self):
        self.assertEqual(standup.compress_keys(["DEMO-412", "DEMO-9", "DEMO-411", "SMP-01"]), "DEMO-9, 411, 412, SMP-01")
        self.assertEqual(standup.accusative(date(2026, 11, 20)), "пʼятницю")
        self.assertEqual(standup.accusative(date(2026, 11, 18)), "середу")
        self.assertEqual(standup.accusative(date(2026, 11, 16)), "понеділок")
        self.assertEqual(standup.sentence("Тікет `x` (опис)"), "Тікет x (опис).")
        self.assertEqual(standup.sentence("Готово."), "Готово.")

    def test_no_draft_below_norm(self):
        self.log_day(hours=(("DEMO-399", 5),))
        self.assertEqual(self.svc.sync()["standups"], [])
        self.assertEqual(self.store.standup_list(), [])

    def test_manual_edit_not_overwritten(self):
        self.log_day()
        self.svc.sync()
        s = self.store.standup_for_logged("2026-11-19")
        self.store.standup_save(s["id"], "Людський текст.\n")
        self.store.standup_put_auto("2026-11-19", "2026-11-20", "нова чернетка")  # автоформування
        got = self.store.standup_get(s["id"])
        self.assertEqual((got["text"], got["edited"], got["has_generated"]), ("Людський текст.\n", True, True))
        with self.assertRaises(ValueError):
            self.svc.standup_regenerate(s["id"], confirm=False)
        got = self.svc.standup_regenerate(s["id"], confirm=True)
        self.assertFalse(got["edited"])
        self.assertTrue(got["text"].startswith("Стендап — пʼятниця 20.11.2026"))

    def test_import_idempotent_and_blocks_auto_for_that_day(self):
        text = "Стендап — пʼятниця 20.11.2026 (руками)\n\nЗроблено\n- щось\n"
        s, new = self.store.standup_import("2026-11-20", "імпортовано", text, "standup-2026-11-20.txt")
        self.assertTrue(new)
        self.assertEqual(s["text"], text)
        s2, new2 = self.store.standup_import("2026-11-20", "імпортовано", text, "standup-2026-11-20.txt")
        self.assertEqual((new2, s2["id"]), (False, s["id"]))
        self.log_day()
        self.assertEqual(self.svc.sync()["standups"], [])  # на 20.11 звіт уже є
        self.assertEqual(len(self.store.standup_list()), 1)

    def test_tickets_word_forms(self):
        self.assertEqual([f"{n} {standup.tickets_word(n)}" for n in (1, 2, 5, 11, 21, 22)],
                         ["1 тікет", "2 тікети", "5 тікетів", "11 тікетів", "21 тікет", "22 тікети"])

    def test_save_keeps_or_replaces_title(self):
        s = self.store.standup_create("2026-11-20", "a\n", "чернетка з Jira")
        self.assertEqual(self.svc.standup_save("b\n", s["id"], None, "")["title"], "чернетка з Jira")
        self.assertEqual(self.svc.standup_save("c\n", s["id"], None, "переписано")["title"], "переписано")

    def test_import_name(self):
        self.assertEqual(standup.import_name("standup-2026-11-13-morning.txt"), ("2026-11-13", "імпортовано · ранковий"))
        self.assertEqual(standup.import_name("morning-standup-2026-10-30.md"), ("2026-10-30", "імпортовано · ранковий"))
        self.assertEqual(standup.import_name("standup-2026-11-18.txt"), ("2026-11-18", "імпортовано"))
        self.assertIsNone(standup.import_name("roadmap-2026-11-04.md"))

    def test_import_cli(self):
        env = dict(os.environ, WORKLOG_DB=os.path.join(self.tmp.name, "w.db"),
                   WORKLOG_PROJECTS=os.path.join(self.tmp.name, "p.yaml"))
        with open(env["WORKLOG_PROJECTS"], "w") as f:
            json.dump(CFG, f)  # JSON — підмножина YAML
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        text = "Стендап — середа 18.11.2026\nЗроблено\n"
        for expect in ("імпортовано", "вже є"):
            p = subprocess.run([sys.executable, os.path.join(here, "import_standups.py"), "demo",
                                "standup-2026-11-18.txt"], input=text.encode(), capture_output=True, env=env)
            self.assertEqual(p.returncode, 0, p.stderr.decode())
            self.assertIn(expect, p.stdout.decode())
        rows = open_store(env["WORKLOG_DB"]).standup_list()
        self.assertEqual([(r["standup_date"], r["source"], r["text"]) for r in rows], [("2026-11-18", "import", text)])

    def test_http_and_mcp(self):
        self.log_day()
        self.svc.sync()
        c = TestClient(appmod.create_app(self.hub, PROXY), base_url=HOST)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        h = {"X-Codeintel-Token": PROXY}
        lst = c.get("/api/standups", headers=h).json()["standups"]
        sid = lst[0]["id"]
        r = c.put(f"/api/standups/{sid}", headers=h, json={"text": "Правка.\n"})
        self.assertEqual((r.status_code, r.json()["edited"]), (200, True))
        self.assertEqual(c.post(f"/api/standups/{sid}/regenerate", headers=h, json={}).status_code, 400)
        self.assertEqual(c.put(f"/api/standups/{sid}", headers=h, json={"text": ""}).status_code, 400)
        self.assertEqual(c.get("/api/standups/9999", headers=h).status_code, 404)
        hdr = dict(h, Accept="application/json, text/event-stream")

        def call(name, args):
            r = c.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                  "params": {"name": name, "arguments": args}})
            return r.json()["result"]
        res = call("standup_get", {"project": "demo", "standup_id": sid})
        self.assertEqual(json.loads(res["content"][0]["text"])["text"], "Правка.\n")
        res = call("standup_save", {"project": "demo", "standup_id": sid, "text": "Людською мовою.\n",
                                    "title": "переписано вручну"})
        got = json.loads(res["content"][0]["text"])
        self.assertEqual((got["text"], got["title"], got["edited"]), ("Людською мовою.\n", "переписано вручну", True))
        r = c.put(f"/api/standups/{sid}", headers=h, json={"text": "Ще.\n", "title": "з HTTP"})
        self.assertEqual(r.json()["title"], "з HTTP")
        self.assertTrue(call("standup_list", {})["isError"])  # project обовʼязковий
        res = call("standup_save", {"project": "demo", "standup_date": "2026-11-21", "text": "Новий.\n"})
        self.assertEqual(json.loads(res["content"][0]["text"])["source"], "manual")

    def test_due_days_respects_since_and_workdays(self):
        self.log_day(day="2026-11-12")  # до since
        self.svc.sync()
        self.assertEqual(standup.due_days(self.store, self.svc.project, date(2026, 11, 19)), [])

    def test_row_order_unlogged_first(self):
        rows = [{"id": 1, "status": "залоговано", "done_from": "2026-11-13 09:00"},
                {"id": 2, "status": "буфер", "done_from": "2026-11-17 09:00"},
                {"id": 3, "status": "до обліку", "done_from": "2026-11-01 09:00"},
                {"id": 4, "status": "частково", "done_from": "2026-11-15 09:00"},
                {"id": 5, "status": "розбіжність", "done_from": None}]
        self.assertEqual([r["id"] for r in sorted(rows, key=ledger.row_order)], [4, 2, 5, 3, 1])


class SerializedDbTest(unittest.TestCase):
    def test_threads_share_connection_under_lock(self):
        import threading
        with tempfile.TemporaryDirectory() as d:
            db = Db(os.path.join(d, "w.db"))
            st = db.project("demo")
            st.standup_create("2026-11-20", "x\n")
            errs = []

            def work(i):
                try:
                    for n in range(200):
                        st.list_works(); st.standup_list(); db.meta_set(f"k{i}", str(n))
                except Exception as e:  # noqa: BLE001
                    errs.append(repr(e))
            ts = [threading.Thread(target=work, args=(i,)) for i in range(6)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(errs, [])
            r = db.db.execute("SELECT count(*) FROM standups")
            self.assertEqual((r.fetchone()[0], list(r)[0][0]), (1, 1))  # вичитано повністю, ітерується повторно
            db.close()


if __name__ == "__main__":
    unittest.main()
