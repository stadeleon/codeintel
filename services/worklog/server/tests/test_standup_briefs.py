"""Опис тікета від тімліда (ticket_briefs, схема v7) і стендап мовою менеджера (рішення власника 11.12.2026).

Генератор детермінований: текст рядка — з опису тімліда; без опису — назва з Jira й позначка «[потрібен опис]».
Зразок форми — стендап 39 проєкту demo (11.12.2026), погоджений власником.
"""
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timezone

from fakejira import EMAIL, TOKEN, FakeJira
from starlette.testclient import TestClient

import app as appmod
import projects as projmod
import standup
import store as storemod
from jira import JiraClient
from store import Db

HOST = "http://worklog.codeintel.localhost"
PROXY = "proxy-token-for-tests"
WD = {"start": "09:00", "end": "18:00", "lunch_start": "13:00", "lunch_end": "14:00"}
CFG = {"default": "demo", "projects": {"demo": {
    "timezone": "Europe/Warsaw", "workday": WD, "norm_hours": 8, "workdays": ["mon", "tue", "wed", "thu", "fri"],
    "jira": {"keys": ["DEMO"], "secrets": "c.env"}, "since": "2026-11-13", "writes_enabled": False}}}
RTR = "Ready to Review"
SD, LOGGED = date(2026, 12, 11), date(2026, 12, 10)

T516 = ("автоматичне ввімкнення й вимкнення регіонів у складах за даними постачальника SupplierX. Раз на добу "
        "система бачить, у яких регіонах постачальник має запаси, закриває регіони без запасів і відкриває ті, де запаси "
        "з'явились. Замовлення з черги для закритого регіону переносяться в інший склад. Персонал може примусово відкрити "
        "регіон. Про зміни по регіонах із замовленнями і про збій синхронізації приходить сповіщення в Telegram.")
T515 = ("один сайт тепер показується в звітах одним рядком, хоч з «www.», хоч без. Звіт проєкту й паузи сайтів "
        "рахують його однаково.")
T499 = ("прибрано старе поле кодів запрошень, яке лишилось після переходу на нову партнерську програму. "
        "Користувачі нічого не помітять, а система стала простішою й надійнішою.")
T520 = ("екрани керування SupplierX для персоналу (налаштування модуля, регіони постачальника в складі, журнал змін). "
        "Макет погоджено, розробку почнемо за вашою командою.")
T521 = ("дослідити, як показувати клієнтові при створенні проєкту, скільки замовлень по регіону можливо зараз, за добу "
        "й за місяць.")

# Форма тексту стендапу 39 (11.12.2026), погодженого власником: структура дослівна, зміст знеособлено.
STANDUP_39 = (
    "Стендап — пʼятниця 11.12.2026 (залоговано за четвер 10.12: 8 год)\n"
    "\n"
    "Зроблено\n"
    "\n"
    "Готово й перевірено, чекає вашого слова на дев-шипінг:\n"
    f"- DEMO-516 (разом із 517, 518, 519): {T516}\n"
    f"- DEMO-515: {T515}\n"
    f"- DEMO-499: {T499}\n"
    "\n"
    "Робиться\n"
    f"- DEMO-520: {T520}\n"
    "\n"
    "У плані\n"
    "- Дев-шипінг DEMO-516–519, 515, 499 — за вашим словом.\n"
    f"- DEMO-521: {T521}\n"
    "- Далі з беклогу: суворий контроль архітектури коду (DEMO-498), метрики навантаження API й черги замовлень "
    "(DEMO-327), автоматичні тести в CI (DEMO-343), підготовка до масштабу (DEMO-17) і ще 18 задач.\n")


def iss(key, summary, status, parent="", parent_summary="", type="Task"):
    return {"key": key, "summary": summary, "status": status, "priority": "Medium", "type": type, "parent": parent,
            "parent_summary": parent_summary}


def brief(text="", short="", group_with=None):
    return {"text": text, "short": short, "group_with": group_with}


def done(*pairs):
    return [{"key": k, "minutes": m, "notes": []} for k, m in pairs]


def day_39():
    """Дані дня 10.12.2026 (форма стендапу 39) і описи, рівні його тексту."""
    d = done(("DEMO-516", 120), ("DEMO-517", 60), ("DEMO-518", 45), ("DEMO-519", 45), ("DEMO-515", 120),
             ("DEMO-499", 90))
    info = {k: iss(k, f"Jira title {k}", RTR) for k in ("DEMO-516", "DEMO-517", "DEMO-518", "DEMO-519", "DEMO-515",
                                                          "DEMO-499")}
    doing = [iss("DEMO-520", "SupplierX staff screens", "In Progress")] + \
        [iss(k, f"Jira title {k}", RTR) for k in ("DEMO-499", "DEMO-515", "DEMO-516", "DEMO-517", "DEMO-518", "DEMO-519")]
    backlog = [iss("DEMO-498", "Strict architecture", "Backlog"), iss("DEMO-327", "API metrics", "Backlog"),
               iss("DEMO-343", "Hosted CI", "Backlog"), iss("DEMO-17", "Scale readiness", "Backlog")]
    backlog += [iss(f"DEMO-{600 + i}", f"Backlog item {i}", "Backlog") for i in range(18)]
    planned = [iss("DEMO-521", "Region order capacity research", "To Do"),
               iss("DEMO-410", "Partner program", "Backlog", type="Epic")] + backlog
    briefs = {
        "DEMO-516": brief(T516, "регіони в складах за SupplierX"),
        "DEMO-517": brief("частина синхронізації регіонів.", group_with="DEMO-516"),
        "DEMO-518": brief("частина синхронізації регіонів.", group_with="DEMO-516"),
        "DEMO-519": brief("сповіщення про зміни регіонів.", group_with="DEMO-516"),
        "DEMO-515": brief(T515), "DEMO-499": brief(T499), "DEMO-520": brief(T520), "DEMO-521": brief(T521),
        "DEMO-498": brief("x", "суворий контроль архітектури коду"),
        "DEMO-327": brief("x", "метрики навантаження API й черги замовлень"),
        "DEMO-343": brief("x", "автоматичні тести в CI"),
        "DEMO-17": brief("x", "підготовка до масштабу"),
    }
    return d, info, doing, planned, briefs


def build(d, info, doing, planned, briefs, minutes=480):
    return standup.build_text(SD, LOGGED, minutes, d, info, doing, planned, briefs)


class BriefTextTest(unittest.TestCase):
    def test_briefs_equal_to_standup_39_reproduce_it(self):
        self.assertEqual(build(*day_39()), STANDUP_39)

    def test_brief_text_replaces_jira_title(self):
        t = build(done(("DEMO-1", 60)), {"DEMO-1": iss("DEMO-1", "Reports: refactor report_rows", "Done")}, [], [],
                  {"DEMO-1": brief("гроші клієнтів тепер не губляться при збої")})
        self.assertIn("Закрито:\n- DEMO-1: гроші клієнтів тепер не губляться при збої.\n", t)
        self.assertNotIn("report_rows", t)

    def test_no_brief_gives_title_and_marker(self):
        t = build(done(("DEMO-1", 60)), {"DEMO-1": iss("DEMO-1", "Reports: refactor `report_rows`.", "Done")},
                  [iss("DEMO-2", "Worker retries", "In Progress")], [iss("DEMO-3", "E2E partner", "To Do")], {})
        self.assertIn("- DEMO-1: Reports: refactor report_rows [потрібен опис]\n", t)
        self.assertIn("Робиться\n- DEMO-2: Worker retries [потрібен опис]\n", t)
        self.assertIn("- DEMO-3: E2E partner [потрібен опис]\n", t)

    def test_empty_brief_text_counts_as_missing(self):
        t = build(done(("DEMO-1", 60)), {"DEMO-1": iss("DEMO-1", "Title", "Done")}, [], [],
                  {"DEMO-1": brief("  ", "коротко")})
        self.assertIn("- DEMO-1: Title [потрібен опис]\n", t)

    def test_ukrainian_worklog_note_is_not_appended(self):
        d = [{"key": "DEMO-1", "minutes": 60, "notes": ["Знайдено причину: час береться з контейнера."]}]
        t = build(d, {"DEMO-1": iss("DEMO-1", "DLR dates", "In Progress")}, [], [], {})
        self.assertIn("- DEMO-1: DLR dates [потрібен опис]\n", t)
        self.assertNotIn("Знайдено причину", t)


class StageHeadersTest(unittest.TestCase):
    def test_headers_in_manager_words_without_jira_status(self):
        d = done(("DEMO-1", 60), ("DEMO-2", 50), ("DEMO-3", 40), ("DEMO-4", 30), ("DEMO-5", 20))
        info = {"DEMO-1": iss("DEMO-1", "a", "Done"), "DEMO-2": iss("DEMO-2", "b", "Ready to test on stage"),
                "DEMO-3": iss("DEMO-3", "c", "QA review"), "DEMO-4": iss("DEMO-4", "d", "In Progress"),
                "DEMO-5": iss("DEMO-5", "e", "Blocked")}
        t = build(d, info, [], [], {})
        heads = [ln for ln in t.splitlines() if ln.endswith(":") and not ln.startswith("-")]
        self.assertEqual(heads, ["Закрито:", "Уже на дев-сервері, на тестуванні:",
                                 "Готово й перевірено, чекає вашого слова на дев-шипінг:", "Робота триває:", "Інше:"])
        for status in ("(Done)", "(Ready to test on stage)", "(QA review)", "(In Progress)"):
            self.assertNotIn(status, t)

    def test_epic_header_uses_brief_short(self):
        d = done(("DEMO-11", 60), ("DEMO-12", 30))
        info = {k: iss(k, f"Partner: thing {k}", "Done", "DEMO-410", "Partner program") for k in ("DEMO-11", "DEMO-12")}
        t = build(d, info, [], [], {"DEMO-410": brief("x", "Партнерська програма")})
        self.assertIn("Партнерська програма (DEMO-410) — закрито:\n", t)
        self.assertIn("- DEMO-11: thing DEMO-11 [потрібен опис]\n", t)  # спільний префікс назв Jira прибрано
        t = build(d, info, [], [], {})
        self.assertIn("Partner program (DEMO-410) — закрито:\n", t)


class GroupingTest(unittest.TestCase):
    def test_members_collapse_into_lead_line(self):
        d = done(("DEMO-517", 60), ("DEMO-516", 30), ("DEMO-518", 20))
        info = {k: iss(k, f"t{k}", "Done") for k in ("DEMO-516", "DEMO-517", "DEMO-518")}
        b = {"DEMO-516": brief("регіони за постачальником"), "DEMO-517": brief("y", group_with="DEMO-516"),
             "DEMO-518": brief("z", group_with="DEMO-516")}
        t = build(d, info, [], [], b)
        self.assertIn("Закрито:\n- DEMO-516 (разом із 517, 518): регіони за постачальником.\n\nРобиться", t)
        self.assertNotIn("- DEMO-517", t)

    def test_cross_stage_group_is_placed_by_lead_stage(self):
        d = done(("DEMO-517", 120), ("DEMO-516", 30))
        info = {"DEMO-516": iss("DEMO-516", "lead", RTR), "DEMO-517": iss("DEMO-517", "member", "Done")}
        b = {"DEMO-516": brief("регіони за постачальником"), "DEMO-517": brief("y", group_with="DEMO-516")}
        t = build(d, info, [], [], b)
        self.assertNotIn("Закрито:", t)
        self.assertIn("Готово й перевірено, чекає вашого слова на дев-шипінг:\n"
                      "- DEMO-516 (разом із 517): регіони за постачальником.\n", t)

    def test_member_without_its_lead_stands_alone(self):
        d = done(("DEMO-519", 60))
        t = build(d, {"DEMO-519": iss("DEMO-519", "Notify", "Done")}, [], [],
                  {"DEMO-519": brief("сповіщення про зміни", group_with="DEMO-516")})
        self.assertIn("- DEMO-519: сповіщення про зміни.\n", t)
        self.assertNotIn("DEMO-516", t)

    def test_group_in_dev_shipping_list(self):
        doing = [iss(k, k, RTR) for k in ("DEMO-499", "DEMO-516", "DEMO-517", "DEMO-518", "DEMO-519", "DEMO-515")]
        b = {k: brief("x", group_with="DEMO-516") for k in ("DEMO-517", "DEMO-518", "DEMO-519")}
        t = build([], {}, doing, [], b)
        self.assertIn("- Дев-шипінг DEMO-516–519, 515, 499 — за вашим словом.\n", t)

    def test_dev_shipping_without_groups_compresses_runs(self):
        doing = [iss(f"DEMO-{n}", "t", RTR) for n in (411, 412, 425, 429, 433, 434, 435, 440)]
        t = build([], {}, doing, [], {})
        self.assertIn("- Дев-шипінг DEMO-440, 433–435, 429, 425, 411, 412 — за вашим словом.\n", t)

    def test_member_in_progress_goes_with_review_lead(self):
        doing = [iss("DEMO-517", "member", "In Progress"), iss("DEMO-516", "lead", RTR)]
        t = build([], {}, doing, [], {"DEMO-517": brief("y", group_with="DEMO-516")})
        self.assertIn("Робиться\n- Тікетів In Progress немає.\n", t)
        self.assertIn("- Дев-шипінг DEMO-516, 517 — за вашим словом.\n", t)

    def test_group_in_todo_and_in_progress(self):
        doing = [iss("DEMO-30", "lead", "In Progress"), iss("DEMO-31", "m", "In Progress")]
        planned = [iss("DEMO-40", "lead", "To Do"), iss("DEMO-41", "m", "To Do")]
        b = {"DEMO-30": brief("перше"), "DEMO-31": brief("y", group_with="DEMO-30"),
             "DEMO-40": brief("друге"), "DEMO-41": brief("y", group_with="DEMO-40")}
        t = build([], {}, doing, planned, b)
        self.assertIn("Робиться\n- DEMO-30 (разом із 31): перше.\n", t)
        self.assertIn("- DEMO-40 (разом із 41): друге.\n", t)


class BacklogLineTest(unittest.TestCase):
    def line(self, n_short, n_bare, briefs_extra=None):
        planned = [iss(f"DEMO-{100 + i}", "t", "Backlog") for i in range(n_short + n_bare)]
        b = {f"DEMO-{100 + i}": brief("x", f"задача {i}") for i in range(n_short)}
        b.update(briefs_extra or {})
        t = build([], {}, [], planned, b)
        return [ln for ln in t.splitlines() if ln.startswith("- Далі з беклогу")][0]

    def test_first_four_with_short_and_rest_counted(self):
        self.assertEqual(self.line(5, 0), "- Далі з беклогу: задача 0 (DEMO-100), задача 1 (DEMO-101), задача 2 "
                                          "(DEMO-102), задача 3 (DEMO-103) і ще 1 задача.")

    def test_plural_forms(self):
        self.assertTrue(self.line(4, 2).endswith("і ще 2 задачі."))
        self.assertTrue(self.line(4, 5).endswith("і ще 5 задач."))
        self.assertTrue(self.line(4, 11).endswith("і ще 11 задач."))
        self.assertTrue(self.line(4, 21).endswith("і ще 21 задача."))
        self.assertEqual(standup.tasks_word(22), "задачі")

    def test_tickets_with_short_are_preferred_and_bare_keys_fill(self):
        planned = [iss(f"DEMO-{n}", "t", "Backlog") for n in (1, 2, 3, 4, 5, 6)]
        b = {"DEMO-2": brief("x", "друга"), "DEMO-5": brief("x", "п'ята")}
        t = build([], {}, [], planned, b)
        self.assertIn("- Далі з беклогу: DEMO-1, друга (DEMO-2), DEMO-3, п'ята (DEMO-5) і ще 2 задачі.\n", t)

    def test_no_rest(self):
        self.assertEqual(self.line(1, 1), "- Далі з беклогу: задача 0 (DEMO-100), DEMO-101.")

    def test_epics_skipped(self):
        planned = [iss("DEMO-410", "Epic", "Backlog", type="Epic"), iss("DEMO-6", "Low", "Backlog")]
        t = build([], {}, [], planned, {})
        self.assertIn("- Далі з беклогу: DEMO-6.\n", t)


class BriefStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Db(os.path.join(self.tmp.name, "w.db"), clock=lambda: datetime(2026, 12, 11, 9, tzinfo=timezone.utc))
        self.addCleanup(self.db.close)
        self.st = self.db.project("demo")

    def test_upsert_and_get(self):
        got = self.st.brief_set("516", "регіони за постачальником", "регіони")
        self.assertEqual(got, {"key": "DEMO-516", "short": "регіони", "text": "регіони за постачальником",
                               "group_with": None, "updated_at": "2026-12-11T09:00:00Z"})
        self.st.brief_set("DEMO-517", "частина", group_with="demo-516")
        self.st.brief_set("DEMO-516", "нове")   # upsert замінює всі поля
        self.assertEqual(self.st.brief_get(["DEMO-516", "DEMO-517", "DEMO-999"]), [
            {"key": "DEMO-516", "short": "", "text": "нове", "group_with": None, "updated_at": "2026-12-11T09:00:00Z"},
            {"key": "DEMO-517", "short": "", "text": "частина", "group_with": "DEMO-516",
             "updated_at": "2026-12-11T09:00:00Z"}])
        self.assertEqual(self.st.brief_get(["DEMO-999"]), [])
        self.assertEqual(set(self.st.briefs()), {"DEMO-516", "DEMO-517"})

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.st.brief_set("DEMO-1", "  ")
        with self.assertRaises(ValueError):
            self.st.brief_set("DEMO-1", "x", group_with="DEMO-1")
        with self.assertRaises(ValueError):
            self.st.brief_set("FOO-1", "x")
        self.st.brief_set("DEMO-2", "x", group_with="DEMO-1")
        with self.assertRaises(ValueError):   # без ланцюжків: DEMO-3 → DEMO-2 → DEMO-1
            self.st.brief_set("DEMO-3", "x", group_with="DEMO-2")
        with self.assertRaises(ValueError):   # DEMO-1 уже веде групу — сам не може бути учасником
            self.st.brief_set("DEMO-1", "x", group_with="DEMO-9")

    def test_projects_are_isolated(self):
        self.st.brief_set("DEMO-1", "x")
        other = self.db.project("other")
        self.assertEqual(other.brief_get(["DEMO-1"]), [])


class MigrationV7Test(unittest.TestCase):
    def test_v6_database_upgrades_keeps_data_and_makes_backup(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "w.db")
            conn = sqlite3.connect(path)
            for sqls in storemod.MIGRATIONS[:6]:
                for sql in sqls:
                    conn.execute(sql)
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', '6')")
            conn.execute("INSERT INTO standups(project, standup_date, logged_date, title, source, text, edited,"
                         " created_at, updated_at) VALUES('demo','2026-12-11','2026-12-10','t','auto','людський',1,"
                         "'2026-12-10T19:50:22Z','2026-12-11T08:52:37Z')")
            conn.commit()
            conn.close()
            db = Db(path, clock=lambda: datetime(2026, 12, 11, 10, tzinfo=timezone.utc))
            self.assertEqual(db.meta_get("schema_version"), str(len(storemod.MIGRATIONS)))
            self.assertGreaterEqual(len(storemod.MIGRATIONS), 7)
            self.assertEqual([tuple(r) for r in db.q("SELECT text, edited, updated_at FROM standups")],
                             [("людський", 1, "2026-12-11T08:52:37Z")])
            st = db.project("demo")
            st.brief_set("DEMO-1", "x")
            self.assertEqual(len(st.brief_get(["DEMO-1"])), 1)
            db.close()
            self.assertEqual([f for f in os.listdir(d) if ".bak-" in f], ["w.db.bak-v6-20261211T100000Z"])


class ServiceAndMcpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeJira()
        self.db = Db(os.path.join(self.tmp.name, "w.db"), clock=lambda: datetime(2026, 11, 19, 17, tzinfo=timezone.utc))
        ps, d = projmod.parse(CFG)
        self.hub = appmod.Hub(self.db, ps, d, lambda p: (lambda: JiraClient(self.fake.url, EMAIL, TOKEN, keys=p.keys,
                                                                             tz=p.tz)),
                              today=lambda p: date(2026, 11, 19))
        self.svc = self.hub.get("demo")
        self.fake.issues.update({
            "DEMO-399": {"summary": "In-memory test DB", "status": "Done", "priority": "High"},
            "DEMO-403": {"summary": "Platform workspace slug", "status": "Done", "priority": "Medium"},
        })

    def tearDown(self):
        self.fake.close()
        self.db.close()
        self.tmp.cleanup()

    def log_day(self):
        for i, key in enumerate(["DEMO-399"] * 5 + ["DEMO-403"] * 3):
            hh = 9 + i if 9 + i < 13 else 10 + i
            self.fake.add(key, "acc-me", f"2026-11-19T{hh:02d}:00:00.000+0100", 3600)

    def test_generated_draft_uses_briefs(self):
        self.svc.store.brief_set("DEMO-399", "тести працюють швидше, без окремої бази")
        self.svc.store.brief_set("DEMO-403", "y", group_with="DEMO-399")
        self.log_day()
        self.svc.sync()
        t = self.svc.store.standup_for_logged("2026-11-19")["text"]
        self.assertIn("Закрито:\n- DEMO-399 (разом із 403): тести працюють швидше, без окремої бази.\n", t)

    def test_briefs_never_touch_existing_standups(self):
        self.log_day()
        self.svc.sync()
        s = self.svc.store.standup_for_logged("2026-11-19")
        self.svc.store.standup_save(s["id"], "Людський текст.\n")
        auto_before = self.svc.store.standup_get(s["id"])
        self.svc.store.brief_set("DEMO-399", "новий опис")
        self.assertEqual(self.svc.sync()["standups"], [])
        self.assertEqual(self.svc.store.standup_get(s["id"]), auto_before)

    def test_mcp_and_http(self):
        c = TestClient(appmod.create_app(self.hub, PROXY), base_url=HOST)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        h = {"X-Codeintel-Token": PROXY}
        hdr = dict(h, Accept="application/json, text/event-stream")

        def call(name, args):
            r = c.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                  "params": {"name": name, "arguments": args}})
            return r.json()["result"]

        def payload(res):
            return json.loads(res["content"][0]["text"])
        tools = c.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()
        names = {t["name"]: t for t in tools["result"]["tools"]}
        self.assertIn("ticket_brief_set", names)
        self.assertIn("ticket_brief_get", names)
        self.assertIn("Ukrainian", names["ticket_brief_set"]["description"])
        self.assertEqual(payload(call("ticket_brief_get", {"project": "demo", "keys": ["DEMO-1"]})), {"briefs": []})
        got = payload(call("ticket_brief_set", {"project": "demo", "key": "DEMO-516", "text": "регіони",
                                                "short": "регіони коротко"}))
        self.assertEqual((got["key"], got["short"], got["group_with"]), ("DEMO-516", "регіони коротко", None))
        got = payload(call("ticket_brief_set", {"project": "demo", "key": "517", "text": "y",
                                                "group_with": "DEMO-516"}))
        self.assertEqual(got["group_with"], "DEMO-516")
        res = payload(call("ticket_brief_get", {"project": "demo", "keys": ["DEMO-517", "DEMO-516"]}))
        self.assertEqual([b["key"] for b in res["briefs"]], ["DEMO-516", "DEMO-517"])
        self.assertTrue(call("ticket_brief_set", {"project": "demo", "key": "DEMO-1", "text": ""})["isError"])
        self.assertTrue(call("ticket_brief_get", {"keys": ["DEMO-1"]})["isError"])  # project обовʼязковий
        r = c.get("/api/briefs", headers=h, params={"keys": "DEMO-516,DEMO-9"})
        self.assertEqual([b["key"] for b in r.json()["briefs"]], ["DEMO-516"])
        r = c.put("/api/briefs/DEMO-520", headers=h, json={"text": "екрани", "short": "екрани"})
        self.assertEqual((r.status_code, r.json()["key"]), (200, "DEMO-520"))
        self.assertEqual(c.put("/api/briefs/DEMO-520", headers=h, json={"text": ""}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
