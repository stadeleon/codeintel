"""Log-preview messages name a row by its tickets and description, not only by the row number (owner request 30.11)."""
import os
import tempfile
import unittest
from unittest import mock
from datetime import date, datetime, timezone

from fakejira import EMAIL, TOKEN, FakeJira

import app as appmod
import projects as projmod
from jira import JiraClient
from scheduler import RowIn, Window, row_label, schedule
from store import Db
from test_scheduler import WED, at
from test_app import CFG


class RowLabelTest(unittest.TestCase):
    def test_one_ticket_and_description(self):
        self.assertEqual(row_label(195, ["DEMO-479"], "CSV export: frontend"), "DEMO-479 «CSV export: frontend» (#195)")

    def test_several_tickets_are_joined(self):
        self.assertEqual(row_label(7, ["DEMO-1", "DEMO-2", "DEMO-3"], "Batch."), "DEMO-1, DEMO-2, DEMO-3 «Batch.» (#7)")

    def test_no_tickets(self):
        self.assertEqual(row_label(7, [], "Batch."), "«Batch.» (#7)")
        self.assertEqual(row_label(7, None, "Batch."), "«Batch.» (#7)")

    def test_no_description(self):
        self.assertEqual(row_label(7, ["DEMO-1"], ""), "DEMO-1 (#7)")
        self.assertEqual(row_label(7, ["DEMO-1"], None), "DEMO-1 (#7)")
        self.assertEqual(row_label(7, ["DEMO-1"], "   "), "DEMO-1 (#7)")

    def test_neither_tickets_nor_description(self):
        self.assertEqual(row_label(7, [], ""), "(#7)")

    def test_description_at_limit_is_kept(self):
        d = "x" * 40
        self.assertEqual(row_label(7, ["A-1"], d), f"A-1 «{d}» (#7)")

    def test_description_over_limit_is_cut_with_ellipsis(self):
        got = row_label(7, ["A-1"], "y" * 41)
        self.assertEqual(got, "A-1 «" + "y" * 39 + "…» (#7)")

    def test_custom_limit(self):
        self.assertEqual(row_label(7, [], "abcdefghij", limit=5), "«abcd…» (#7)")


class SplitNoteTest(unittest.TestCase):
    """A row split by lunch yields a note; «(запис на X)» is kept unless X is the row's only ticket."""

    def _notes(self, tickets, desc="Desc.", chosen=None):
        busy = {WED: [(at(WED, 9), at(WED, 12, 30))]}
        row = RowIn(7, 75, chosen or tickets, None, row_label(7, tickets, desc), label_tickets=tuple(tickets))
        p = schedule([row], "add", [WED], Window.default(), busy)
        self.assertEqual(p.errors, [])
        return p.notes

    def test_single_ticket_has_no_suffix(self):
        self.assertEqual(self._notes(["DEMO-2"]), ["DEMO-2 «Desc.» (#7) ділиться на 2 записи через обід або межу дня."])

    def test_several_tickets_keep_suffix(self):
        notes = self._notes(["DEMO-2", "DEMO-3"], chosen=["DEMO-2"])
        self.assertEqual(notes, ["DEMO-2, DEMO-3 «Desc.» (#7) (запис на DEMO-2) ділиться на 2 записи через обід або межу дня."])

    def test_no_tickets_keeps_suffix(self):
        notes = self._notes([], chosen=["DEMO-2"])
        self.assertEqual(notes, ["«Desc.» (#7) (запис на DEMO-2) ділиться на 2 записи через обід або межу дня."])


class SplitNoteFromRowTicketsTest(unittest.TestCase):
    """The split note takes the tickets the label shows from the row (RowIn.label_tickets), never by parsing the label text."""

    TAIL = "ділиться на 2 записи через обід або межу дня."

    def _plan(self, label, label_tickets, chosen):
        busy = {WED: [(at(WED, 9), at(WED, 12, 30))]}
        row = RowIn(7, 75, chosen, None, label, label_tickets=label_tickets)
        p = schedule([row], "add", [WED], Window.default(), busy)
        self.assertEqual(p.errors, [])
        return p

    def _notes(self, label, label_tickets, chosen):
        return self._plan(label, label_tickets, chosen).notes

    def test_plan_records_the_tickets_the_label_shows(self):
        self.assertEqual(self._plan("DEMO-2, DEMO-3 «D» (#7)", ("DEMO-2", "DEMO-3"), ["DEMO-2"]).label_tickets,
                         {7: ("DEMO-2", "DEMO-3")})

    def test_label_naming_exactly_the_entry_ticket_does_not_repeat_it(self):
        self.assertEqual(self._notes("DEMO-2 «Desc.» (#7)", ("DEMO-2",), ["DEMO-2"]), [f"DEMO-2 «Desc.» (#7) {self.TAIL}"])

    def test_label_with_another_single_ticket_names_the_entry_ticket(self):
        # the schedule used a default ticket that the label does not show
        self.assertEqual(self._notes("DEMO-2 «Desc.» (#7)", ("DEMO-2",), ["DEMO-9"]),
                         [f"DEMO-2 «Desc.» (#7) (запис на DEMO-9) {self.TAIL}"])

    def test_label_without_tickets_names_the_entry_ticket(self):
        self.assertEqual(self._notes("«Desc.» (#7)", (), ["DEMO-2"]), [f"«Desc.» (#7) (запис на DEMO-2) {self.TAIL}"])

    def test_two_label_tickets_name_the_entry_ticket(self):
        self.assertEqual(self._notes("DEMO-2, DEMO-3 «Desc.» (#7)", ("DEMO-2", "DEMO-3"), ["DEMO-2"]),
                         [f"DEMO-2, DEMO-3 «Desc.» (#7) (запис на DEMO-2) {self.TAIL}"])

    def test_row_without_label_shows_id_and_names_the_ticket(self):
        self.assertEqual(self._notes("", (), ["DEMO-2"]), [f"#7 (запис на DEMO-2) {self.TAIL}"])

    def test_description_with_label_separators_gives_the_same_note_as_a_plain_one(self):
        plain = self._notes(row_label(7, ["DEMO-2"], "Plain."), ("DEMO-2",), ["DEMO-2"])
        nasty = self._notes(row_label(7, ["DEMO-2"], "a « b (# c"), ("DEMO-2",), ["DEMO-2"])
        self.assertEqual(plain, [f"DEMO-2 «Plain.» (#7) {self.TAIL}"])
        self.assertEqual(nasty, [f"DEMO-2 «a « b (# c» (#7) {self.TAIL}"])

    def test_ticketless_row_with_such_a_description_still_names_the_ticket(self):
        self.assertEqual(self._notes(row_label(7, [], "a « b (# c"), (), ["DEMO-2"]),
                         [f"«a « b (# c» (#7) (запис на DEMO-2) {self.TAIL}"])

    def test_decision_ignores_the_label_text(self):
        # a label whose text equals the ticket, while the row says it shows no tickets
        self.assertEqual(self._notes("DEMO-2", (), ["DEMO-2"]), [f"DEMO-2 (запис на DEMO-2) {self.TAIL}"])


class PreviewMessagesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeJira()
        self.db = Db(os.path.join(self.tmp.name, "w.db"), clock=lambda: datetime(2026, 11, 17, 12, tzinfo=timezone.utc))
        ps, default = projmod.parse(CFG)
        self.hub = appmod.Hub(self.db, ps, default,
                              lambda p: (lambda: JiraClient(self.fake.url, EMAIL, TOKEN, allow_write=p.writes_enabled,
                                                            keys=p.keys, tz=p.tz)),
                              today=lambda p: date(2026, 11, 17))
        self.svc = self.hub.get("demo")
        self.store = self.svc.store

    def tearDown(self):
        self.fake.close()
        self.db.close()
        self.tmp.cleanup()

    def _preview(self, *ids):
        return self.svc.preview({"row_ids": list(ids), "date_from": "2026-11-18", "mode": "add"})

    def _assert_labelled(self, errors, label, fragment):
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(label, errors[0])
        self.assertIn(fragment, errors[0])

    def test_open_interval(self):
        w = self.svc.work_start(["DEMO-5"], "Running job.")["work_id"]
        self._assert_labelled(self._preview(w)["errors"], f"DEMO-5 «Running job.» (#{w})", "триває")

    def test_pending_schedule(self):
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=600)
        self.fake.drop_before_store = {2}
        p = self._preview(w)
        self.assertTrue(self.svc.commit(p["schedule_id"])["error"])
        self._assert_labelled(self._preview(w)["errors"], f"DEMO-1 «One.» (#{w})", "недописаний запис")

    def test_mismatch(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "One.")
        p = self._preview(w)
        orig = self.fake.add
        self.fake.add = lambda key, author, started, seconds, comment=None, properties=None: orig(
            key, author, started, seconds // 2, comment, properties)
        self.svc.commit(p["schedule_id"])
        self._assert_labelled(self._preview(w)["errors"], f"DEMO-1 «One.» (#{w})", "розбіжність")

    def test_bad_status(self):
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        self.assertIsNone(self.svc.commit(self._preview(w)["schedule_id"])["error"])
        self._assert_labelled(self._preview(w)["errors"], f"DEMO-1 «One.» (#{w})", "має статус «залоговано»")

    def test_no_description(self):
        w = self.store.create_work(["DEMO-1"], "", "seed", minutes=60)
        self._assert_labelled(self._preview(w)["errors"], f"DEMO-1 (#{w})", "немає опису")

    def test_no_ticket(self):
        w = self.store.create_work([], "Orphan.", "seed", minutes=60)
        self._assert_labelled(self._preview(w)["errors"], f"«Orphan.» (#{w})", "немає тікета")

    def test_zero_hours(self):
        # The ledger never yields a loggable row with nothing left to log, so force that state to reach the guard.
        w = self.store.create_work(["DEMO-1"], "Zero.", "seed", minutes=60)
        real = appmod.ledger.build_state

        def zeroed(*a, **kw):
            st = real(*a, **kw)
            for r in st["rows"]:
                r["pre_since_min"] = r["minutes"]
            return st
        with mock.patch.object(appmod.ledger, "build_state", zeroed):
            errors = self._preview(w)["errors"]
        self._assert_labelled(errors, f"DEMO-1 «Zero.» (#{w})", "нуль годин")

    def test_missing_row(self):
        errors = self._preview(9999)["errors"]
        self.assertEqual(errors, ["Рядка #9999 немає"])

    def test_ticket_not_in_row(self):
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=60)
        r = self.svc.preview({"row_ids": [w], "date_from": "2026-11-18", "mode": "add", "tickets": {str(w): ["DEMO-9"]}})
        self._assert_labelled(r["errors"], f"DEMO-1 «One.» (#{w})", "DEMO-9")

    def test_stale_schedule_names_row_by_tickets(self):
        w = self.store.work_add(["DEMO-1"], [("2026-11-16T09:00", "2026-11-16T10:00")], "One.")
        p = self._preview(w)
        self.svc.update_work(w, minutes=120)
        err = self.svc.commit(p["schedule_id"])["error"]
        self.assertIn(f"DEMO-1 «One.» (#{w}): години змінились", err)

    def test_split_note_in_preview(self):
        w = self.store.create_work(["DEMO-1"], "One.", "seed", minutes=600)
        notes = self._preview(w)["notes"]
        self.assertTrue(notes)
        self.assertTrue(all(n.startswith(f"DEMO-1 «One.» (#{w}) ділиться") for n in notes), notes)

    def test_split_note_in_preview_with_separators_in_the_description(self):
        w = self.store.create_work(["DEMO-1"], "a « b (# c", "seed", minutes=600)
        notes = self._preview(w)["notes"]
        self.assertTrue(notes)
        self.assertTrue(all(n.startswith(f"DEMO-1 «a « b (# c» (#{w}) ділиться") for n in notes), notes)


if __name__ == "__main__":
    unittest.main()
