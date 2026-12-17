"""Storage of discovery (PLAN Task D6, DESIGN 13.8): migration v4 -> v5, records of discovery, the settings row that carries
``set_by`` and the base ``discovery_id``, the history that points at the evidence, retention.

Real SQLite files in a temp dir; a phase-1 database is written by hand here (never produced by the code under test).
No sleeping: the clock is ``FakeClock``.
"""
import hashlib
import json
import sqlite3
import unittest
from pathlib import Path

from domain.applicability import UNCONFIRMED, Selection
from ports.discovery import DiscoveryRecord, SettingsWrite
from support import Env, make_settings

PHASE1_V4 = """
CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK (id = 1), profile TEXT NOT NULL, approaches TEXT NOT NULL, facets TEXT NOT NULL,
    dimensions TEXT NOT NULL, level TEXT NOT NULL, catalogue_version INTEGER NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE settings_history (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, by TEXT NOT NULL, at TEXT NOT NULL,
    before TEXT NOT NULL, after TEXT NOT NULL);
CREATE TABLE stack_component (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, language TEXT,
    frameworks TEXT NOT NULL DEFAULT '[]', source TEXT NOT NULL DEFAULT 'detected', evidence TEXT);
CREATE TABLE override (id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id TEXT NOT NULL, action TEXT NOT NULL, severity TEXT,
    paths TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL, created_at TEXT NOT NULL, review_by TEXT);
CREATE TABLE suite (name TEXT PRIMARY KEY, tool TEXT, format TEXT, mapping_ref TEXT);
CREATE TABLE run (id INTEGER PRIMARY KEY AUTOINCREMENT, suite TEXT NOT NULL, branch TEXT NOT NULL, "commit" TEXT NOT NULL,
    dirty INTEGER NOT NULL DEFAULT 0, trigger TEXT, tool_version TEXT, started_at TEXT, received_at TEXT NOT NULL,
    status TEXT NOT NULL, status_reason TEXT, catalogue_version INTEGER, settings_hash TEXT, mapping_hash TEXT,
    counts TEXT NOT NULL DEFAULT '{}', raw_ref TEXT, tests_total INTEGER, tests_skipped INTEGER NOT NULL DEFAULT 0);
CREATE TABLE finding (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run(id), rule_id TEXT, raw_rule TEXT,
    severity TEXT NOT NULL, severity_source TEXT NOT NULL, path TEXT, line INTEGER, symbol TEXT, message TEXT,
    fingerprint TEXT NOT NULL, test_id TEXT, outside_profile INTEGER NOT NULL DEFAULT 0, value REAL, threshold REAL, unit TEXT);
CREATE TABLE coverage (run_id INTEGER NOT NULL REFERENCES run(id), rule_id TEXT NOT NULL, checked_by TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL, PRIMARY KEY (run_id, rule_id));
CREATE TABLE recommendation (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, rule_id TEXT, priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open', dismiss_reason TEXT, locations TEXT NOT NULL DEFAULT '[]', text TEXT,
    created_run INTEGER, resolved_run INTEGER, fingerprint TEXT);
CREATE TABLE attestation (id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id TEXT NOT NULL, commit_sha TEXT NOT NULL, kind TEXT NOT NULL,
    verdict TEXT NOT NULL, by TEXT NOT NULL, note TEXT, at TEXT NOT NULL);
CREATE TABLE discovery (id INTEGER PRIMARY KEY AUTOINCREMENT, commit_sha TEXT, graph_sha TEXT, status TEXT NOT NULL, stack TEXT,
    structure TEXT, profile_guess TEXT, facet_guess TEXT, started_at TEXT, finished_at TEXT);
CREATE INDEX run_by_branch ON run (branch, suite, id);
INSERT INTO settings VALUES (1, 'modular-monolith', '["ddd"]', '["ui"]', '{"process": ["spec-driven"]}', 'standard', 4, '2026-11-20T10:00:00Z');
INSERT INTO settings_history (kind, by, at, before, after) VALUES ('settings', 'page', '2026-11-20T10:00:00Z', '{}', '{"level": "standard"}');
INSERT INTO run (suite, branch, "commit", received_at, status) VALUES ('web', 'dev', 'abc', '2026-11-21T10:00:00Z', 'ok');
INSERT INTO finding (run_id, rule_id, severity, severity_source, fingerprint) VALUES (1, 'ARCH-001', 'warning', 'rule', 'fp1');
INSERT INTO discovery (status, started_at) VALUES ('done', '2026-11-22T10:00:00Z');
PRAGMA user_version = 4;
"""

PROPOSAL = {"profile": "modular-monolith", "approaches": ["ddd", "hexagonal"], "dims": {"process": ["spec-driven"]},
            "facets": ["ui", "worklog"], "level": "strict"}


def sel(level="strict", facets=("ui", "worklog")):
    return Selection(profile="modular-monolith", approaches=frozenset({"ddd", "hexagonal"}), facets=frozenset(facets),
                     dims={"process": frozenset({"spec-driven"})}, level=level)


def rec(n=1, *, status="ok", key="auto", commit=None, trigger="start", proposal=PROPOSAL, evidence=None, stack=None) -> DiscoveryRecord:
    key = f"key-{n}" if key == "auto" else key
    ok = status == "ok"
    return DiscoveryRecord(commit=commit or f"{n:040x}", branch="dev", catalogue_version=3, engine_version="1", input_key=key,
                           trigger=trigger, status=status, proposal=dict(proposal) if ok else None,
                           proposal_hash=f"h{n}" if ok else None, evidence=evidence if ok else None, stack=stack if ok else None,
                           error=None if ok else "git: no such repository", duration_ms=12,
                           started_at="2026-11-30T12:00:00Z", finished_at="2026-11-30T12:00:01Z")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Case(unittest.TestCase):
    def setUp(self):
        self.env = Env(with_catalogue_repo=False)
        self.addCleanup(self.env.close)

    def open(self):
        store, svc = make_settings(self.env)
        self.addCleanup(store.close)
        return store, svc

    def table(self, key, sql, *args):
        con = sqlite3.connect(f"file:{self.env.project_db(key)}?mode=ro", uri=True)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()


class MigrationV5Test(Case):
    def phase1(self, key="sample"):
        path = self.env.project_db(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        con.executescript(PHASE1_V4)
        con.commit()
        con.close()
        return path

    def test_phase_1_data_survives_and_the_existing_settings_row_is_owned_by_the_owner(self):
        path = self.phase1()
        store, _ = self.open()
        self.assertEqual(self.table("sample", "PRAGMA user_version"), [(6,)])
        self.assertEqual(self.table("sample", "SELECT profile, level, catalogue_version, set_by, discovery_id FROM settings"),
                         [("modular-monolith", "standard", 4, "owner", None)])
        self.assertEqual(self.table("sample", "SELECT kind, by FROM settings_history"), [("settings", "page")])
        self.assertEqual(self.table("sample", 'SELECT suite, "commit" FROM run'), [("web", "abc")])
        self.assertEqual(self.table("sample", "SELECT rule_id, fingerprint FROM finding"), [("ARCH-001", "fp1")])
        self.assertEqual(self.table("sample", "SELECT status FROM discovery"), [("done",)])
        stored = store.read_settings("sample")
        self.assertEqual((stored.set_by, stored.discovery_id), ("owner", None))
        self.assertTrue(path.is_file())

    def test_a_byte_copy_of_the_old_file_is_made_before_the_migration(self):
        path = self.phase1()
        original = digest(path)
        self.open()
        backups = sorted(path.parent.glob("sample.db.bak-v4-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(digest(backups[0]), original)

    def test_the_new_columns_and_the_unique_input_key_exist(self):
        self.phase1()
        self.open()
        discovery = {r[1] for r in self.table("sample", "PRAGMA table_info(discovery)")}
        self.assertLessEqual({"branch", "catalogue_version", "engine_version", "input_key", "trigger", "proposal", "proposal_hash",
                              "evidence", "stack", "error", "duration_ms"}, discovery)
        self.assertLessEqual({"discovery_id", "commit"}, {r[1] for r in self.table("sample", "PRAGMA table_info(settings_history)")})
        indexes = self.table("sample", "SELECT name, \"unique\" FROM pragma_index_list('discovery')")
        self.assertTrue(any(unique == 1 for _, unique in indexes))

    def test_opening_a_migrated_file_again_changes_nothing_and_makes_no_second_copy(self):
        path = self.phase1()
        store, _ = self.open()
        store.close()
        after_first = digest(path)
        self.open()
        self.assertEqual(digest(path), after_first)
        self.assertEqual(len(list(path.parent.glob("sample.db.bak-*"))), 1)

    def test_a_half_applied_migration_is_finished_without_a_duplicate_column_error(self):
        path = self.phase1()
        con = sqlite3.connect(path)
        con.execute("ALTER TABLE settings ADD COLUMN set_by TEXT NOT NULL DEFAULT 'owner'")  # applied, version not yet moved
        con.commit()
        con.close()
        store, _ = self.open()
        self.assertEqual(store.broken(), {})
        self.assertEqual(self.table("sample", "PRAGMA user_version"), [(6,)])

    def test_a_fresh_database_is_v6_and_has_no_backup(self):
        store, _ = self.open()
        store.read_settings("sample")
        self.assertEqual(self.table("sample", "PRAGMA user_version"), [(6,)])
        self.assertEqual(list(self.env.project_db("sample").parent.glob("*.bak-*")), [])

    def test_the_migration_reports_how_many_settings_rows_became_owned(self):
        self.phase1()
        store, _ = self.open()
        self.assertEqual(store.migrations["sample"], {"from": 4, "to": 6, "settings_rows_owner": 1})

    def test_a_database_from_a_newer_build_is_refused_for_that_project_only(self):
        self.phase1("demo")
        con = sqlite3.connect(self.env.project_db("demo"))
        con.execute("PRAGMA user_version = 7")
        con.commit()
        con.close()
        store, _ = self.open()
        self.assertIn("demo", store.broken())
        self.assertNotIn("sample", store.broken())
        self.assertIn("newer", store.broken()["demo"])
        store.read_settings("sample")  # the other project keeps working

    def test_a_project_without_settings_has_none_after_the_migration(self):
        path = self.phase1()
        con = sqlite3.connect(path)
        con.execute("DELETE FROM settings")
        con.commit()
        con.close()
        store, _ = self.open()
        self.assertIsNone(store.read_settings("sample"))


class DiscoveryRecordsTest(Case):
    def setUp(self):
        super().setUp()
        self.store, _ = self.open()

    def test_a_record_round_trips_with_unicode(self):
        evidence = {"entries": [{"id": "i18n", "note": "перевірено"}]}
        stack = {"roots": [{"path": "web", "languages": [{"language": "typescript", "files": 3, "share": 1.0}]}]}
        new_id = self.store.add_discovery("sample", rec(1, evidence=evidence, stack=stack))
        got = self.store.get_discovery("sample", new_id)
        self.assertEqual((got.id, got.commit, got.branch, got.status, got.trigger), (new_id, f"{1:040x}", "dev", "ok", "start"))
        self.assertEqual((got.proposal, got.evidence, got.stack), (PROPOSAL, evidence, stack))
        self.assertEqual((got.proposal_hash, got.catalogue_version, got.engine_version, got.duration_ms), ("h1", 3, "1", 12))

    def test_an_unknown_id_is_none(self):
        self.assertIsNone(self.store.get_discovery("sample", 99))

    def test_a_repeated_input_key_names_the_existing_record_and_adds_nothing(self):
        first = self.store.add_discovery("sample", rec(1, key="same"))
        with self.assertRaises(LookupError) as cm:
            self.store.add_discovery("sample", rec(2, key="same"))
        self.assertIn(str(first), str(cm.exception))
        self.assertEqual(len(self.store.list_discoveries("sample", 10)), 1)

    def test_discovery_by_key_finds_the_record(self):
        new_id = self.store.add_discovery("sample", rec(1, key="k"))
        self.assertEqual(self.store.discovery_by_key("sample", "k").id, new_id)
        self.assertIsNone(self.store.discovery_by_key("sample", "other"))

    def test_error_rows_have_no_key_and_may_repeat_so_that_a_failed_run_can_be_tried_again(self):
        a = self.store.add_discovery("sample", rec(1, status="error", key=None))
        b = self.store.add_discovery("sample", rec(2, status="error", key=None))
        self.assertNotEqual(a, b)
        got = self.store.get_discovery("sample", a)
        self.assertEqual((got.status, got.error, got.proposal, got.input_key), ("error", "git: no such repository", None, None))

    def test_latest_ok_skips_a_newer_error_and_none_returns_it(self):
        ok = self.store.add_discovery("sample", rec(1))
        err = self.store.add_discovery("sample", rec(2, status="error", key=None))
        self.assertEqual(self.store.latest_discovery("sample").id, ok)
        self.assertEqual(self.store.latest_discovery("sample", status=None).id, err)
        self.assertEqual(self.store.latest_discovery("sample", status="error").id, err)

    def test_no_record_at_all_is_none(self):
        self.assertIsNone(self.store.latest_discovery("sample"))
        self.assertIsNone(self.store.latest_discovery("sample", status=None))

    def test_the_history_is_newest_first_without_the_evidence_and_respects_the_limit(self):
        for n in range(1, 6):
            self.store.add_discovery("sample", rec(n, evidence={"big": "x" * 50}, stack={"roots": []}))
        listed = self.store.list_discoveries("sample", 3)
        self.assertEqual([r.commit for r in listed], [f"{n:040x}" for n in (5, 4, 3)])
        self.assertTrue(all(r.evidence is None and r.stack is None for r in listed))
        self.assertTrue(all(r.proposal == PROPOSAL for r in listed))

    def test_a_project_does_not_see_the_records_of_another(self):
        new_id = self.store.add_discovery("sample", rec(1, key="k"))
        self.assertIsNone(self.store.get_discovery("demo", new_id))
        self.assertIsNone(self.store.discovery_by_key("demo", "k"))
        self.assertEqual(self.store.list_discoveries("demo", 10), [])
        self.assertIsNone(self.store.latest_discovery("demo"))
        self.store.add_discovery("demo", rec(1, key="k"))  # the same key in another project is not a repeat

    def test_an_unknown_project_is_refused(self):
        with self.assertRaises(ValueError):
            self.store.list_discoveries("nope", 5)


class SettingsRowTest(Case):
    def setUp(self):
        super().setUp()
        self.store, self.svc = self.open()

    def write(self, *, set_by="discovery", discovery_id=None, kind="discovery-initial", by="discovery", commit="c1", selection=None):
        self.store.write_settings("sample", selection or sel(), 3, set_by=set_by, discovery_id=discovery_id,
                                  at="2026-11-30T12:00:01Z",
                                  history={"kind": kind, "by": by, "commit": commit, "discovery_id": discovery_id,
                                           "before": {"profile": "UNCONFIRMED"}, "after": {"profile": "modular-monolith"}})

    def test_write_settings_stores_the_row_and_the_history_row_together(self):
        new_id = self.store.add_discovery("sample", rec(1))
        self.write(discovery_id=new_id, commit="c1")
        stored = self.store.read_settings("sample")
        self.assertEqual((stored.set_by, stored.discovery_id, stored.catalogue_version), ("discovery", new_id, 3))
        self.assertEqual(stored.selection, sel())
        self.assertEqual(self.store.history("sample"),
                         [{"kind": "discovery-initial", "by": "discovery", "at": "2026-11-30T12:00:01Z",
                           "before": {"profile": "UNCONFIRMED"}, "after": {"profile": "modular-monolith"},
                           "discovery_id": new_id, "commit": "c1"}])

    def test_a_history_row_that_cannot_be_written_rolls_the_settings_back(self):
        with self.assertRaises(Exception):
            self.store.write_settings("sample", sel(), 3, set_by="discovery", discovery_id=None, at="t",
                                      history={"by": "discovery"})  # no "kind": the history insert fails
        self.assertIsNone(self.store.read_settings("sample"))
        self.assertEqual(self.store.history("sample"), [])

    def test_an_owner_save_sets_set_by_owner_and_keeps_the_base(self):
        new_id = self.store.add_discovery("sample", rec(1))
        self.write(discovery_id=new_id)
        self.store.save_settings("sample", sel(level="standard"), 3, "2026-11-30T13:00:00Z", {"level": "strict"}, {"level": "standard"})
        stored = self.store.read_settings("sample")
        self.assertEqual((stored.set_by, stored.discovery_id, stored.selection.level), ("owner", new_id, "standard"))
        last = self.store.history("sample")[-1]
        self.assertEqual((last["kind"], last["by"]), ("settings", "owner"))

    def test_a_catalogue_upgrade_by_the_owner_sets_set_by_owner(self):
        self.write(discovery_id=None)
        self.store.set_catalogue_version("sample", 4, "2026-11-30T13:00:00Z", {"catalogue_version": 3}, {"catalogue_version": 4})
        stored = self.store.read_settings("sample")
        self.assertEqual((stored.set_by, stored.catalogue_version), ("owner", 4))

    def test_overrides_do_not_change_set_by(self):
        from domain.applicability import Override

        self.write(discovery_id=None)
        self.store.add_override("sample", Override(rule_id="DOC-001", action="disable", severity=None, paths=(), reason="why"),
                                "2026-11-30T13:00:00Z")
        self.assertEqual(self.store.read_settings("sample").set_by, "discovery")

    def test_settings_of_one_project_are_not_visible_in_another(self):
        self.write()
        self.assertIsNone(self.store.read_settings("demo"))


class RecordDiscoveryTest(Case):
    """``record_discovery`` appends the record and applies a writing rule in ONE transaction."""

    def setUp(self):
        super().setUp()
        self.store, _ = self.open()

    def initial(self, row, record):
        return SettingsWrite(effect="initial", selection=sel(), catalogue_version=3, kind="discovery-initial")

    def test_the_rule_sees_no_row_the_first_time_and_the_record_with_its_new_id(self):
        seen = []

        def rule(row, record):
            seen.append((row, record.id))
            return SettingsWrite(effect="none")

        new_id, decision = self.store.record_discovery("sample", rec(1), rule, keep=200)
        self.assertEqual(seen, [(None, new_id)])
        self.assertEqual(decision.effect, "none")
        self.assertIsNone(self.store.read_settings("sample"))

    def test_an_initial_decision_writes_the_settings_and_a_history_row_with_the_evidence_pointer(self):
        new_id, _ = self.store.record_discovery("sample", rec(1, commit="c" * 40), self.initial, keep=200)
        stored = self.store.read_settings("sample")
        self.assertEqual((stored.set_by, stored.discovery_id, stored.catalogue_version), ("discovery", new_id, 3))
        (entry,) = self.store.history("sample")
        self.assertEqual((entry["kind"], entry["by"], entry["commit"], entry["discovery_id"]),
                         ("discovery-initial", "discovery", "c" * 40, new_id))
        self.assertEqual((entry["before"]["profile"], entry["before"]["level"], entry["before"]["catalogue_version"]),
                         (UNCONFIRMED.profile, UNCONFIRMED.level, None))  # «was» = UNCONFIRMED
        self.assertEqual(entry["after"]["profile"], "modular-monolith")

    def test_the_rule_gets_the_row_with_the_proposal_it_took_its_values_from(self):
        first, _ = self.store.record_discovery("sample", rec(1), self.initial, keep=200)
        seen = []

        def rule(row, record):
            seen.append(row)
            return SettingsWrite(effect="none")

        self.store.record_discovery("sample", rec(2), rule, keep=200)
        (row,) = seen
        self.assertEqual((row.set_by, row.discovery_id, row.base, row.catalogue_version), ("discovery", first, PROPOSAL, 3))
        self.assertEqual(row.selection, sel())

    def test_set_base_moves_the_pointer_without_a_history_row(self):
        self.store.record_discovery("sample", rec(1), self.initial, keep=200)
        second, _ = self.store.record_discovery("sample", rec(2),
                                                lambda row, record: SettingsWrite(effect="none", set_base=True), keep=200)
        self.assertEqual(self.store.read_settings("sample").discovery_id, second)
        self.assertEqual(len(self.store.history("sample")), 1)

    def test_a_none_decision_changes_neither_the_row_nor_the_history(self):
        self.store.record_discovery("sample", rec(1), self.initial, keep=200)
        before = (self.store.read_settings("sample"), self.store.history("sample"))
        self.store.record_discovery("sample", rec(2), lambda row, record: SettingsWrite(effect="pending"), keep=200)
        self.assertEqual((self.store.read_settings("sample"), self.store.history("sample")), before)

    def test_a_rule_that_raises_leaves_neither_the_record_nor_the_settings(self):
        def boom(row, record):
            raise RuntimeError("rule failed")

        with self.assertRaises(RuntimeError):
            self.store.record_discovery("sample", rec(1), boom, keep=200)
        self.assertEqual(self.store.list_discoveries("sample", 10), [])
        self.assertIsNone(self.store.read_settings("sample"))

    def test_a_repeated_key_raises_and_does_not_run_the_rule(self):
        self.store.record_discovery("sample", rec(1, key="same"), self.initial, keep=200)
        called = []
        with self.assertRaises(LookupError):
            self.store.record_discovery("sample", rec(2, key="same"), lambda r, d: called.append(1) or SettingsWrite(effect="none"), keep=200)
        self.assertEqual(called, [])

    def test_retention_keeps_the_newest_and_every_record_the_settings_or_the_history_point_at(self):
        first, _ = self.store.record_discovery("sample", rec(1), self.initial, keep=3)  # settings + history point at #1
        ids = [first]
        for n in range(2, 8):
            new_id, _ = self.store.record_discovery("sample", rec(n), lambda r, d: SettingsWrite(effect="none"), keep=3)
            ids.append(new_id)
        kept = {r.id for r in self.store.list_discoveries("sample", 100)}
        self.assertEqual(kept, {first, *ids[-3:]})

    def test_a_record_that_only_old_history_points_at_survives_after_the_base_moved(self):
        first, _ = self.store.record_discovery("sample", rec(1), self.initial, keep=2)
        moved = SettingsWrite(effect="auto", selection=sel(level="standard"), catalogue_version=3, kind="discovery-auto")
        second, _ = self.store.record_discovery("sample", rec(2), lambda r, d: moved, keep=2)
        for n in range(3, 7):
            self.store.record_discovery("sample", rec(n), lambda r, d: SettingsWrite(effect="none"), keep=2)
        kept = {r.id for r in self.store.list_discoveries("sample", 100)}
        self.assertIn(first, kept)  # the first history row points at it
        self.assertIn(second, kept)  # the settings row and the second history row point at it
        self.assertIsNotNone(self.store.get_discovery("sample", first).proposal)

    def test_retention_of_one_project_never_touches_another(self):
        for n in range(1, 6):
            self.store.add_discovery("demo", rec(n))
        for n in range(1, 6):
            self.store.record_discovery("sample", rec(n), lambda r, d: SettingsWrite(effect="none"), keep=2)
        self.assertEqual(len(self.store.list_discoveries("demo", 100)), 5)
        self.assertEqual(len(self.store.list_discoveries("sample", 100)), 2)


class NoRawContentTest(Case):
    def test_the_record_holds_only_what_it_was_given_no_author_address_or_code(self):
        store, _ = self.open()
        store.add_discovery("sample", rec(1, evidence={"entries": []}, stack={"roots": []}))
        dump = json.dumps(self.table("sample", "SELECT * FROM discovery"), ensure_ascii=False)
        self.assertNotRegex(dump, r"[\w.+-]+@[\w-]+\.[\w.]+")


if __name__ == "__main__":
    unittest.main()
