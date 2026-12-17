"""Projects are independent: separate files, no leaks, damage stays local (PLAN Task 7, Review Focus 1).

Ingest-level leaks (same rule ids and fingerprints in two projects) are in test_ingest.py; here the settings side.
"""
import sqlite3
import unittest

from domain.applicability import Override, Selection
from support import Env, make_settings


def sel(profile, level="standard"):
    return Selection(profile=profile, approaches=frozenset({"ddd"}), facets=frozenset({"ui"}),
                     dims={"process": frozenset({"spec-driven"})}, level=level)


def ov(reason):
    return Override(rule_id="DOC-001", action="disable", severity=None, paths=(), reason=reason)


class IndependenceTest(unittest.TestCase):
    def setUp(self):
        self.env = Env(with_catalogue_repo=False)
        self.store, self.svc = make_settings(self.env)
        self.addCleanup(self.env.close)

    def tearDown(self):
        self.store.close()

    def test_same_rule_ids_in_two_projects_do_not_leak(self):
        self.svc.add_override("sample", ov("sample reason"))
        self.svc.add_override("demo", ov("demo reason"))
        a = self.svc.get("sample").overrides
        c = self.svc.get("demo").overrides
        self.assertEqual([r.reason for r in a], ["sample reason"])
        self.assertEqual([r.reason for r in c], ["demo reason"])

    def test_settings_and_history_are_per_project(self):
        self.svc.save("sample", sel("modular-monolith", "strict"), 1)
        self.svc.save("demo", sel("monolith"), 2)
        self.assertEqual(self.svc.get("sample").selection.profile, "modular-monolith")
        self.assertEqual(self.svc.get("demo").selection.profile, "monolith")
        self.assertEqual(self.svc.get("demo").catalogue_version, 2)
        self.assertEqual(len(self.svc.history("sample")), 1)
        self.assertEqual(len(self.svc.history("demo")), 1)

    def test_each_project_data_lives_in_its_own_file_only(self):
        self.svc.add_override("sample", ov("only here"))
        self.svc.get("demo")
        self.store.close()
        for key, expected in (("sample", 1), ("demo", 0)):
            con = sqlite3.connect(self.env.project_db(key))
            try:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM override").fetchone()[0], expected, key)
            finally:
                con.close()
        self.store, self.svc = make_settings(self.env)

    def test_the_project_key_is_not_a_column_filter_two_files_two_schemas(self):
        self.svc.get("sample")
        self.svc.get("demo")
        self.assertNotEqual(self.env.project_db("sample"), self.env.project_db("demo"))
        self.assertEqual(self.env.project_db("sample").parent, self.env.project_db("demo").parent)

    def test_removing_one_database_file_does_not_break_the_other_project(self):
        self.svc.save("sample", sel("modular-monolith"), 1)
        self.svc.save("demo", sel("monolith"), 1)
        self.env.project_db("demo").unlink()
        self.assertEqual(self.svc.get("sample").selection.profile, "modular-monolith")
        self.svc.save("sample", sel("modular-monolith", "strict"), 1)
        self.assertEqual(self.svc.get("sample").selection.level, "strict")

    def test_a_damaged_database_stays_local(self):
        self.svc.save("sample", sel("modular-monolith"), 1)
        self.svc.save("demo", sel("monolith"), 1)
        self.store.close()
        self.env.project_db("demo").write_bytes(b"this is not an sqlite database" * 100)
        store2, svc2 = make_settings(self.env)  # must not raise because of the other project's file
        try:
            self.assertEqual(svc2.get("sample").selection.profile, "modular-monolith")
            with self.assertRaises(Exception):
                svc2.get("demo")
        finally:
            store2.close()
        self.store, self.svc = make_settings(self.env)  # tearDown closes it

    def test_other_project_files_are_byte_identical_after_writes_to_one(self):
        self.svc.get("demo")
        self.store.close()
        before = self.env.sha256_of(self.env.project_db("demo"))
        self.store, self.svc = make_settings(self.env)
        self.svc.save("sample", sel("modular-monolith"), 1)
        self.svc.add_override("sample", ov("x"))
        self.store.close()
        self.assertEqual(self.env.sha256_of(self.env.project_db("demo")), before)
        self.store, self.svc = make_settings(self.env)


if __name__ == "__main__":
    unittest.main()
