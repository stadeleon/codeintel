"""Per-project SQLite store and settings (PLAN Task 7, DESIGN 3.2-3.4, 12 A4/A5).

Seam: ``support.make_settings`` documents the constructors and methods under test.
"""
import sqlite3
import unittest
from pathlib import Path

from domain.applicability import UNCONFIRMED, Override, Selection
from support import Env, make_settings

TABLES = {"settings", "settings_history", "stack_component", "override", "suite", "run", "finding", "coverage",
          "recommendation", "attestation", "discovery"}


def sel(profile="modular-monolith", approaches=("ddd", "hexagonal"), facets=("ui", "server"),
        process=("spec-driven",), level="strict"):
    return Selection(profile=profile, approaches=frozenset(approaches), facets=frozenset(facets),
                     dims={"process": frozenset(process)}, level=level)


def ov(rule_id="DOC-001", action="disable", severity=None, paths=(), reason="legacy code, tracked in SMP-1"):
    return Override(rule_id=rule_id, action=action, severity=severity, paths=tuple(paths), reason=reason)


def tables(db_path: Path) -> set[str]:
    con = sqlite3.connect(db_path)
    try:
        return {n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()


def user_version(db_path: Path) -> int:
    con = sqlite3.connect(db_path)
    try:
        return con.execute("PRAGMA user_version").fetchone()[0]
    finally:
        con.close()


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.env = Env(with_catalogue_repo=False)
        self.store, self.svc = make_settings(self.env)
        self.addCleanup(self.env.close)
        self.addCleanup(self.store.close)

    def db(self, key):
        return self.env.project_db(key)


class SchemaTest(StoreCase):
    def test_one_database_file_per_registry_project(self):
        self.svc.get("sample")
        self.svc.get("demo")
        self.assertTrue(self.db("sample").is_file())
        self.assertTrue(self.db("demo").is_file())
        self.assertNotEqual(self.db("sample"), self.db("demo"))

    def test_phase_one_tables_exist_and_schema_is_versioned(self):
        self.svc.get("sample")
        self.assertTrue(TABLES <= tables(self.db("sample")), TABLES - tables(self.db("sample")))
        self.assertGreaterEqual(user_version(self.db("sample")), 1)

    def test_app_start_creates_the_files_of_all_registry_projects(self):
        env = Env()
        try:
            env.start()
            self.assertTrue(env.project_db("sample").is_file())
            self.assertTrue(env.project_db("demo").is_file())
        finally:
            env.close()

    def test_no_backup_for_a_fresh_database_or_an_up_to_date_one(self):
        self.svc.get("sample")
        self.store.close()
        store2, svc2 = make_settings(self.env)
        try:
            svc2.get("sample")
        finally:
            store2.close()
        self.assertEqual(list(self.db("sample").parent.glob("sample.db.bak*")), [])

    def test_migration_backup_created(self):
        path = self.db("sample")
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE legacy (x INTEGER)")
        con.execute("INSERT INTO legacy VALUES (42)")
        con.execute("PRAGMA user_version = 0")
        con.commit()
        con.close()
        before = self.env.sha256_of(path)
        store2, svc2 = make_settings(self.env)
        try:
            svc2.get("sample")
        finally:
            store2.close()
        backups = list(path.parent.glob("sample.db.bak-v0-*"))
        self.assertEqual(len(backups), 1, [p.name for p in path.parent.iterdir()])
        self.assertEqual(self.env.sha256_of(backups[0]), before, "the backup is a byte copy taken BEFORE migrating")
        self.assertGreaterEqual(user_version(path), 1)


class SettingsTest(StoreCase):
    def test_unconfirmed_until_saved(self):
        st = self.svc.get("sample")
        self.assertIs(st.confirmed, False)
        self.assertIsNone(st.catalogue_version)
        self.assertEqual(st.selection.profile, UNCONFIRMED.profile)
        self.assertEqual(st.selection.level, UNCONFIRMED.level)
        self.assertEqual(set(st.selection.approaches), set())
        self.assertEqual(set(st.selection.facets), set())
        self.assertEqual(st.overrides, [])

    def test_save_then_get_round_trips(self):
        self.svc.save("sample", sel(), catalogue_version=3)
        st = self.svc.get("sample")
        self.assertIs(st.confirmed, True)
        self.assertEqual(st.catalogue_version, 3)
        self.assertEqual(st.selection.profile, "modular-monolith")
        self.assertEqual(set(st.selection.approaches), {"ddd", "hexagonal"})
        self.assertEqual(set(st.selection.facets), {"ui", "server"})
        self.assertEqual({k: set(v) for k, v in st.selection.dims.items()}, {"process": {"spec-driven"}})
        self.assertEqual(st.selection.level, "strict")

    def test_settings_survive_a_restart(self):
        self.svc.save("sample", sel(), catalogue_version=3)
        self.store.close()
        store2, svc2 = make_settings(self.env)
        try:
            self.assertEqual(svc2.get("sample").selection.profile, "modular-monolith")
        finally:
            store2.close()

    def test_settings_history_before_after(self):
        self.env.clock.advance(minutes=1)
        self.svc.save("sample", sel(level="standard"), catalogue_version=3)
        self.env.clock.advance(minutes=1)
        self.svc.save("sample", sel(level="strict"), catalogue_version=3)
        hist = [h for h in self.svc.history("sample") if h["kind"] == "settings"]
        self.assertEqual(len(hist), 2)
        first, second = hist
        self.assertEqual(first["by"], "owner")
        self.assertEqual(first["before"]["profile"], UNCONFIRMED.profile)
        self.assertEqual(first["before"]["level"], UNCONFIRMED.level)
        self.assertEqual(first["after"]["level"], "standard")
        self.assertEqual(second["before"]["level"], "standard")
        self.assertEqual(second["after"]["level"], "strict")
        self.assertEqual(second["after"]["profile"], "modular-monolith")
        self.assertLess(first["at"], second["at"])
        self.assertTrue(first["at"].startswith("2026-11-29T12:01:00"), first["at"])

    def test_history_is_per_project(self):
        self.svc.save("sample", sel(), catalogue_version=1)
        self.assertEqual(self.svc.history("demo"), [])

    def test_upgrade_catalogue_changes_only_the_pinned_version_and_is_recorded(self):
        self.svc.save("sample", sel(), catalogue_version=1)
        self.svc.upgrade_catalogue("sample", 2)
        st = self.svc.get("sample")
        self.assertEqual(st.catalogue_version, 2)
        self.assertEqual(st.selection.level, "strict")
        kinds = [h["kind"] for h in self.svc.history("sample")]
        self.assertEqual(kinds, ["settings", "catalogue_upgrade"])

    def test_unknown_project_refused(self):
        for call in (lambda: self.svc.get("ghost"), lambda: self.svc.save("ghost", sel(), 1),
                     lambda: self.svc.add_override("ghost", ov()), lambda: self.svc.history("ghost"),
                     lambda: self.svc.reset_results("ghost")):
            with self.assertRaises(ValueError) as cm:
                call()
            self.assertIn("sample", str(cm.exception))
            self.assertIn("demo", str(cm.exception))
        self.assertFalse(self.db("sample").parent.joinpath("ghost.db").exists())


class OverrideTest(StoreCase):
    def test_override_requires_reason(self):
        for reason in ("", "   ", None):
            with self.subTest(reason=reason):
                with self.assertRaises(ValueError):
                    self.svc.add_override("sample", ov(reason=reason))
        self.assertEqual(self.svc.get("sample").overrides, [])

    def test_override_rejects_bad_action_and_missing_severity(self):
        with self.assertRaises(ValueError):
            self.svc.add_override("sample", ov(action="silence"))
        with self.assertRaises(ValueError):
            self.svc.add_override("sample", ov(action="severity", severity=None))
        with self.assertRaises(ValueError):
            self.svc.add_override("sample", ov(action="severity", severity="fatal"))
        self.assertEqual(self.svc.get("sample").overrides, [])

    def test_add_list_delete(self):
        oid = self.svc.add_override("sample", ov("ARCH-001", "severity", severity="critical", paths=["web/**"],
                                                   reason="owner decision"))
        rows = self.svc.get("sample").overrides
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row.id, row.rule_id, row.action, row.severity, tuple(row.paths), row.reason),
                         (oid, "ARCH-001", "severity", "critical", ("web/**",), "owner decision"))
        self.assertTrue(str(row.created_at).startswith("2026-11-29T12:00:00"))
        self.svc.delete_override("sample", oid)
        self.assertEqual(self.svc.get("sample").overrides, [])

    def test_delete_unknown_override_is_a_lookup_error(self):
        with self.assertRaises(LookupError):
            self.svc.delete_override("sample", 999)

    def test_overrides_survive_saving_new_settings(self):
        self.svc.add_override("sample", ov())
        self.svc.save("sample", sel(), catalogue_version=1)
        self.assertEqual(len(self.svc.get("sample").overrides), 1)

    def test_enable_override_for_an_optional_rule_needs_a_reason_too(self):
        with self.assertRaises(ValueError):
            self.svc.add_override("sample", ov("SEC-008", "enable", reason=""))
        oid = self.svc.add_override("sample", ov("SEC-008", "enable", reason="we ship ML models"))
        self.assertIsNotNone(oid)


class ResetResultsTest(StoreCase):
    def test_reset_results_keeps_settings(self):
        self.svc.save("sample", sel(), catalogue_version=3)
        self.svc.add_override("sample", ov())
        n_hist = len(self.svc.history("sample"))
        before_files = {p.name for p in self.db("sample").parent.iterdir()}
        self.svc.reset_results("sample")
        st = self.svc.get("sample")
        self.assertEqual((st.selection.profile, st.catalogue_version), ("modular-monolith", 3))
        self.assertEqual(len(st.overrides), 1)
        hist = self.svc.history("sample")
        self.assertEqual(len(hist), n_hist + 1)
        self.assertEqual(hist[-1]["kind"], "reset_results")
        self.assertEqual(hist[-1]["by"], "owner")
        new_files = {p.name for p in self.db("sample").parent.iterdir()} - before_files
        self.assertTrue(any(n.startswith("sample.db.bak") for n in new_files),
                        f"a copy of the database file is taken before resetting; new files: {new_files}")

    def test_reset_results_does_not_touch_the_other_project(self):
        self.svc.save("demo", sel(), catalogue_version=1)
        self.store.close()  # flush: compare the file bytes
        store2, svc2 = make_settings(self.env)
        try:
            before = self.env.sha256_of(self.db("demo"))
            svc2.reset_results("sample")
            self.assertEqual(self.env.sha256_of(self.db("demo")), before)
        finally:
            store2.close()


if __name__ == "__main__":
    unittest.main()
