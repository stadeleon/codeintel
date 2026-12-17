"""Перерозподіл дня (слово замовника 24.11.2026): у add/fit разом із залогованим понад норму — усе на дату
(наявні записи сервісу + нові) пропорційно вміщується в норму; наявні змінюються PUT-ом.

Випадок, з якого це взялось, — 23.11.2026: 135 хв (режим add) + потім «вмістити в 8 год» ще 480 хв на ту
саму дату = 615 хв; fit стискав лише нові рядки в X і не віднімав уже залогованого."""
import os
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone

from fakejira import EMAIL, TOKEN, FakeJira

import app as appmod
import projects as projmod
from jira import JiraClient
from scheduler import TZ, Existing, RowIn, Window, schedule
from store import Db

MON = date(2026, 11, 23)
WED = date(2026, 11, 18)


def at(d, hh, mm=0):
    return datetime.combine(d, time(hh, mm), TZ)


def ex(i, ticket, d, hh, mm, minutes):
    return Existing(str(i), ticket, at(d, hh, mm), minutes)


def busy_of(*items):
    out = {}
    for m in items:
        out.setdefault(m.start.date(), []).append((m.start, m.end))
    return out


def day_spans(p):
    """Усе, що буде на дату після запису: незмінені наявні + змінені + нові (start, хв, хто)."""
    return sorted([(u.start, u.minutes, "w" + u.worklog_id) for u in p.updates]
                  + [(e.start, e.minutes, f"r{e.row_id}:{e.ticket}") for e in p.entries])


def no_overlap(spans):
    for (a0, am, _), (b0, _, _) in zip(spans, spans[1:]):
        if a0 + timedelta(minutes=am) > b0:
            return False
    return True


class RebalanceSchedulerTest(unittest.TestCase):
    def test_day_23_11_rows_empty_fits_existing_into_norm(self):
        """Точна копія 23.11 (15 записів, 615 хв): лише перерозподіл, без нових рядків."""
        cur = [("168967", "DEMO-419", 9, 0, 30), ("168968", "DEMO-420", 9, 30, 105), ("168970", "DEMO-417", 11, 15, 15),
               ("168971", "DEMO-435", 11, 30, 15), ("168974", "DEMO-442", 11, 45, 30), ("168975", "DEMO-441", 12, 15, 30),
               ("168976", "DEMO-443", 12, 45, 15), ("168977", "DEMO-443", 14, 0, 30), ("168978", "DEMO-436", 14, 30, 90),
               ("168979", "DEMO-409", 16, 0, 105), ("168972", "DEMO-435", 17, 45, 15), ("168973", "DEMO-435", 18, 0, 15),
               ("168980", "DEMO-444", 18, 15, 30), ("168981", "DEMO-444", 18, 45, 60), ("168982", "DEMO-445", 19, 45, 30)]
        mov = [ex(i, t, MON, h, m, n) for i, t, h, m, n in cur]
        self.assertEqual(sum(m.minutes for m in mov), 615)
        p = schedule([], "fit", [MON], Window.default(), busy_of(*mov), movable={MON: mov}, day_cap=480)
        self.assertEqual(p.errors, [])
        final = {m.worklog_id: (m.start, m.minutes) for m in mov}
        final.update({u.worklog_id: (u.start, u.minutes) for u in p.updates})
        self.assertEqual(sum(v[1] for v in final.values()), 480)
        self.assertEqual((p.day_before, p.day_after), (615, 480))
        got = {i: (s.strftime("%H:%M"), n) for i, (s, n) in final.items()}
        self.assertEqual(got, {
            # залишок округлення (−45) — по 15 хв по черзі трьом найбільшим (105, 105, 90 → по 60; слово 24.11)
            "168967": ("09:00", 30), "168968": ("09:30", 60), "168970": ("10:30", 15), "168971": ("10:45", 15),
            "168974": ("11:00", 30), "168975": ("11:30", 30), "168976": ("12:00", 15), "168977": ("12:15", 30),
            "168972": ("12:45", 15),   # точний добір закрив 15 хв до обіду
            "168978": ("14:00", 60), "168979": ("15:00", 60), "168973": ("16:00", 15), "168980": ("16:15", 30),
            "168981": ("16:45", 45), "168982": ("17:30", 30)})
        spans = sorted(final.values())
        self.assertTrue(no_overlap([(s, n, "") for s, n in spans]))
        self.assertFalse(any(s < at(MON, 14) and s + timedelta(minutes=n) > at(MON, 13) for s, n in spans))
        self.assertEqual(p.entries, [])
        self.assertNotIn("168967", {u.worklog_id for u in p.updates})  # незмінений — не в переліку змін
        self.assertTrue(any("168968" in w and "1.75 год" in w and "1 год" in w for w in p.warnings), p.warnings)

    def test_fit_after_logged_day_rebalances_all_into_norm(self):
        """Сценарій перебору 23.11: 135 хв уже є, «вмістити в 8» новий рядок — разом 8 год, а не 10,25."""
        mov = [ex(1, "DEMO-1", WED, 9, 0, 135)]
        p = schedule([RowIn(7, 600, ["DEMO-2"])], "fit", [WED], Window.default(), busy_of(*mov), x_hours=8,
                     movable={WED: mov}, day_cap=480)
        self.assertEqual(p.errors, [])
        spans = day_spans(p)
        self.assertEqual(sum(n for _, n, _ in spans), 480)
        self.assertTrue(no_overlap(spans))
        self.assertEqual([(u.worklog_id, u.old_minutes, u.minutes, u.start.strftime("%H:%M")) for u in p.updates],
                         [("1", 135, 105, "09:00")])
        self.assertEqual([(e.start.strftime("%H:%M"), e.minutes) for e in p.entries], [("10:45", 135), ("14:00", 240)])
        self.assertEqual((p.target, p.after), ({7: 375}, {7: 375}))

    def test_add_over_norm_rebalances(self):
        mov = [ex(1, "DEMO-1", WED, 9, 0, 240)]
        p = schedule([RowIn(7, 360, ["DEMO-2"])], "add", [WED], Window.default(), busy_of(*mov),
                     movable={WED: mov}, day_cap=480)
        self.assertEqual(p.errors, [])
        self.assertEqual([(u.minutes, u.start.strftime("%H:%M")) for u in p.updates], [(195, "09:00")])
        self.assertEqual([(e.start.strftime("%H:%M"), e.minutes) for e in p.entries], [("12:15", 45), ("14:00", 240)])
        self.assertFalse(any(w.startswith("Разом із залогованим") for w in p.warnings), p.warnings)

    def test_manual_worklogs_stay_and_reduce_room(self):
        manual = (at(WED, 9), at(WED, 10))
        mov = [ex(1, "DEMO-1", WED, 10, 0, 180)]
        busy = {WED: [manual, (mov[0].start, mov[0].end)]}
        p = schedule([RowIn(7, 300, ["DEMO-2"])], "add", [WED], Window.default(), busy, movable={WED: mov},
                     day_cap=480)
        self.assertEqual(p.errors, [])
        spans = day_spans(p) + [(manual[0], 60, "manual")]
        self.assertEqual(sum(n for _, n, _ in spans), 480)
        self.assertTrue(no_overlap(sorted(spans)))
        self.assertEqual([(u.minutes, u.start.strftime("%H:%M")) for u in p.updates], [(165, "10:00")])
        self.assertEqual(sum(e.minutes for e in p.entries), 255)

    def test_only_manual_on_day_fits_new_rows_into_free_room(self):
        busy = {WED: [(at(WED, 9), at(WED, 13))]}
        p = schedule([RowIn(1, 360, ["X-1"])], "add", [WED], Window.default(), busy, day_cap=480)
        self.assertEqual((p.errors, p.updates), ([], []))
        self.assertEqual([(e.start.strftime("%H:%M"), e.minutes) for e in p.entries], [("14:00", 240)])

    def test_manual_already_at_norm_is_error(self):
        busy = {WED: [(at(WED, 9), at(WED, 13)), (at(WED, 14), at(WED, 18))]}
        p = schedule([RowIn(1, 60, ["X-1"])], "add", [WED], Window.default(), busy, day_cap=480)
        self.assertTrue(p.errors)
        self.assertEqual((p.entries, p.updates), ([], []))

    def test_under_norm_appends_without_updates(self):
        mov = [ex(1, "DEMO-1", WED, 9, 0, 60)]
        p = schedule([RowIn(7, 60, ["DEMO-2"])], "add", [WED], Window.default(), busy_of(*mov), movable={WED: mov})
        self.assertEqual(p.updates, [])
        self.assertEqual([(e.start.strftime("%H:%M"), e.minutes) for e in p.entries], [("10:00", 60)])
        self.assertIsNone(p.day_after)

    def test_rebalance_false_keeps_old_overflow_with_warning(self):
        mov = [ex(1, "DEMO-1", WED, 9, 0, 240)]
        p = schedule([RowIn(7, 360, ["DEMO-2"])], "add", [WED], Window.default(), busy_of(*mov),
                     movable={WED: mov}, day_cap=480, rebalance=False)
        self.assertEqual(p.updates, [])
        self.assertEqual(sum(e.minutes for e in p.entries), 360)
        self.assertIn("Разом із залогованим 10 год — понад 8 год норми дня", p.warnings)

    def test_as_is_and_spread_never_rebalance(self):
        mov = [ex(1, "DEMO-1", WED, 9, 0, 240)]
        p = schedule([RowIn(7, 360, ["DEMO-2"])], "as_is", [WED], Window.default(), busy_of(*mov), movable={WED: mov})
        self.assertEqual(p.updates, [])
        p = schedule([RowIn(7, 240, ["DEMO-2"])], "spread", [WED], Window.default(), busy_of(*mov), movable={WED: mov})
        self.assertEqual(p.updates, [])

    def test_rows_empty_without_overflow_is_error(self):
        mov = [ex(1, "DEMO-1", WED, 9, 0, 240)]
        p = schedule([], "fit", [WED], Window.default(), busy_of(*mov), movable={WED: mov})
        self.assertIn("Не вибрано жодного рядка", p.errors)

    def test_manual_split_with_rebalance_is_error(self):
        mov = [ex(1, "DEMO-1", WED, 9, 0, 240)]
        p = schedule([RowIn(7, 360, ["DEMO-2", "DEMO-3"], split={"DEMO-2": 300, "DEMO-3": 60})], "add", [WED],
                     Window.default(), busy_of(*mov), movable={WED: mov})
        self.assertTrue(any("rebalance=false" in e for e in p.errors), p.errors)


WD = {"start": "09:00", "end": "18:00", "lunch_start": "13:00", "lunch_end": "14:00"}
CFG = {"default": "demo", "projects": {
    "demo": {"timezone": "Europe/Warsaw", "workday": WD, "norm_hours": 8,
                "workdays": ["mon", "tue", "wed", "thu", "fri"], "jira": {"keys": ["DEMO"], "secrets": "c.env"},
                "since": "2026-11-13", "writes_enabled": True}}}


class RebalanceServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeJira()
        self.db = Db(os.path.join(self.tmp.name, "w.db"), clock=lambda: datetime(2026, 11, 17, 12, tzinfo=timezone.utc))
        ps, default = projmod.parse(CFG)
        self.hub = appmod.Hub(self.db, ps, default,
                              lambda p: (lambda: JiraClient(self.fake.url, EMAIL, TOKEN, allow_write=True,
                                                            keys=p.keys, tz=p.tz)),
                              today=lambda p: date(2026, 11, 17))
        self.svc = self.hub.get("demo")
        self.store = self.svc.store

    def tearDown(self):
        self.fake.close()
        self.db.close()
        self.tmp.cleanup()

    def _row(self, w):
        return [x for x in self.svc.state()["rows"] if x["id"] == w][0]

    def _day_jira(self, d="2026-11-18"):
        out = []
        for k, ws in self.fake.worklogs.items():
            for w in ws:
                s = datetime.strptime(w["started"], "%Y-%m-%dT%H:%M:%S.%f%z").astimezone(TZ)
                if s.date().isoformat() == d:
                    out.append((s, w["timeSpentSeconds"] // 60, k, w["id"]))
        return sorted(out)

    def _logged_135(self):
        a = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T11:15")], "One.")
        p = self.svc.preview({"row_ids": [a], "date_from": "2026-11-18", "mode": "add"})
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        return a

    def test_fit_onto_logged_day_rewrites_existing_and_stays_8h(self):
        a = self._logged_135()
        b = self.store.work_add(["DEMO-2"], [("2026-11-16T12:00", "2026-11-16T22:00")], "Two.")
        p = self.svc.preview({"row_ids": [b], "date_from": "2026-11-18", "mode": "fit", "x_hours": 8})
        self.assertEqual(p["errors"], [])
        wid = self.fake.worklogs["DEMO-1"][0]["id"]
        self.assertEqual(p["updates"], [{"worklog_id": wid, "ticket": "DEMO-1", "date": "2026-11-18",
                                         "before": "09:00–11:15", "before_min": 135,
                                         "after": "09:00–10:45", "after_min": 105}])
        self.assertEqual((p["day_total_before"], p["day_total_after"]), (615, 480))
        self.assertEqual(self.fake.puts, [])  # перегляд нічого не пише
        rep = self.svc.commit(p["schedule_id"])
        self.assertIsNone(rep["error"], rep)
        self.assertEqual((rep["updated"], rep["written"], rep["mismatched"]), (1, 2, 0))
        self.assertEqual([x["query"] for x in self.fake.puts], ["adjustEstimate=leave"])
        day = self._day_jira()
        self.assertEqual(sum(m for _, m, _, _ in day), 480)
        self.assertTrue(all(a0 + timedelta(minutes=am) <= b0 for (a0, am, _, _), (b0, _, _, _) in zip(day, day[1:])))
        w = self.fake.worklogs["DEMO-1"][0]
        self.assertEqual([p["key"] for p in w["properties"]], ["codeintel-worklog"])  # властивість лишилась
        for r in (a, b):  # стиснуте наявне — не «розбіжність» і не повернення в буфер
            self.assertEqual(self._row(r)["status"], "залоговано")
        self.svc.sync()
        self.assertEqual((self._row(a)["status"], self._row(a)["logged"]), ("залоговано", [{"date": "2026-11-18", "minutes": 105}]))
        self.assertEqual(self.svc.state()["summary"]["buffer_min"], 0)

    def test_rebalance_only_over_norm_day(self):
        a = self._logged_135()
        b = self.store.work_add(["DEMO-2"], [("2026-11-16T12:00", "2026-11-16T22:00")], "Two.")
        p = self.svc.preview({"row_ids": [b], "date_from": "2026-11-18", "mode": "fit", "x_hours": 8,
                              "rebalance": False})
        self.assertEqual(p["updates"], [])
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(sum(m for _, m, _, _ in self._day_jira()), 615)  # старий перебір відтворено
        posts = len(self.fake.posts)
        q = self.svc.preview({"row_ids": [], "date_from": "2026-11-18", "mode": "fit"})
        self.assertEqual(q["errors"], [])
        self.assertEqual(q["entries"], [])
        self.assertEqual((q["day_total_before"], q["day_total_after"]), (615, 480))
        rep = self.svc.commit(q["schedule_id"])
        self.assertIsNone(rep["error"], rep)
        self.assertEqual(rep["written"], 0)
        self.assertEqual(sum(m for _, m, _, _ in self._day_jira()), 480)
        for r in (a, b):
            self.assertEqual(self._row(r)["status"], "залоговано")
        self.assertEqual(len(self.fake.posts), posts)  # перерозподіл не створив нових ворклогів

    def test_manual_worklog_is_not_rewritten(self):
        self._logged_135()
        self.fake.add("DEMO-9", "acc-me", "2026-11-18T14:00:00.000+0100", 3600)
        self.svc.sync()
        b = self.store.work_add(["DEMO-2"], [("2026-11-16T12:00", "2026-11-16T20:00")], "Two.")
        p = self.svc.preview({"row_ids": [b], "date_from": "2026-11-18", "mode": "add"})
        self.assertEqual(p["errors"], [])
        self.assertEqual([u["ticket"] for u in p["updates"]], ["DEMO-1"])
        self.assertIsNone(self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual({x["key"] for x in self.fake.puts}, {"DEMO-1"})
        self.assertEqual(self.fake.worklogs["DEMO-9"][0]["timeSpentSeconds"], 3600)
        day = self._day_jira()
        self.assertEqual(sum(m for _, m, _, _ in day), 480)
        self.assertTrue(all(a0 + timedelta(minutes=am) <= b0 for (a0, am, _, _), (b0, _, _, _) in zip(day, day[1:])))

    def test_existing_changed_by_hand_after_preview_is_stale(self):
        self._logged_135()
        b = self.store.work_add(["DEMO-2"], [("2026-11-16T12:00", "2026-11-16T22:00")], "Two.")
        p = self.svc.preview({"row_ids": [b], "date_from": "2026-11-18", "mode": "fit"})
        self.fake.worklogs["DEMO-1"][0]["timeSpentSeconds"] = 7200
        rep = self.svc.commit(p["schedule_id"])
        self.assertIn("застарів", rep["error"])
        self.assertEqual((self.fake.puts, len(self.fake.posts)), ([], 1))

    def test_put_failure_then_retry_completes_once(self):
        a = self._logged_135()
        b = self.store.work_add(["DEMO-2"], [("2026-11-16T12:00", "2026-11-16T22:00")], "Two.")
        p = self.svc.preview({"row_ids": [b], "date_from": "2026-11-18", "mode": "fit"})
        self.fake.fail_put = {1}
        rep = self.svc.commit(p["schedule_id"])
        self.assertTrue(rep["error"])
        self.assertEqual(len(self.fake.posts), 1)  # нові записи не пішли, поки наявне не стиснуте
        rep = self.svc.commit(p["schedule_id"])
        self.assertIsNone(rep["error"], rep)
        self.assertEqual((len(self.fake.puts), rep["updated"]), (2, 1))
        rep = self.svc.commit(p["schedule_id"])  # повтор уже записаного — нічого нового
        self.assertEqual((len(self.fake.puts), len(self.fake.posts)), (2, 3))
        self.assertEqual(sum(m for _, m, _, _ in self._day_jira()), 480)
        self.assertEqual(self._row(a)["status"], "залоговано")

    def test_post_failure_after_put_retry_is_not_stale(self):
        """PUT пройшов, новий запис упав: повтор не вважає власну зміну «застарілістю» дня."""
        a = self._logged_135()
        b = self.store.work_add(["DEMO-2"], [("2026-11-16T12:00", "2026-11-16T22:00")], "Two.")
        p = self.svc.preview({"row_ids": [b], "date_from": "2026-11-18", "mode": "fit"})
        self.fake.drop_before_store = {2}
        self.assertTrue(self.svc.commit(p["schedule_id"])["error"])
        self.assertEqual(len(self.fake.puts), 1)
        rep = self.svc.commit(p["schedule_id"])
        self.assertIsNone(rep["error"], rep)
        self.assertEqual((len(self.fake.puts), rep["updated"], rep["skipped"]), (1, 0, 1))
        self.assertEqual(sum(m for _, m, _, _ in self._day_jira()), 480)
        self.assertEqual((self._row(a)["status"], self._row(b)["status"]), ("залоговано", "залоговано"))


if __name__ == "__main__":
    unittest.main()
