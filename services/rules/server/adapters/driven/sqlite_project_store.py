"""One SQLite file per project: ``<data_dir>/projects/<key>.db`` (DESIGN 3.4).

A query of one project can never reach the data of another: they are different files. One connection per file, every
statement under a lock and read to the end (the lesson of the worklog service). The schema is versioned with
``PRAGMA user_version``; a database that needs migrating is copied to ``<key>.db.bak-v<N>-<time>`` first. A damaged
file makes only its own project fail; the others keep working.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable
from typing import Any

from domain.applicability import UNCONFIRMED, Selection
from domain.findings import baseline_run
from domain.overrides import Override, OverrideRow
from ports.catalogue import Clock
from ports.projects import ProjectRef, StoredSettings, UnknownProject
from ports.discovery import (DiscoveryRecord, SettingsChange, SettingsRow, SettingsWrite, StackDecision, StructureRecord,
                             WritingRule)
from ports.runs import NewRun

SCHEMA_VERSION = 6
log = logging.getLogger("rules")

_V1 = """
BEGIN;
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1), profile TEXT NOT NULL, approaches TEXT NOT NULL, facets TEXT NOT NULL,
    dimensions TEXT NOT NULL, level TEXT NOT NULL, catalogue_version INTEGER NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, by TEXT NOT NULL, at TEXT NOT NULL,
    before TEXT NOT NULL, after TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stack_component (
    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, language TEXT, frameworks TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'detected', evidence TEXT);
CREATE TABLE IF NOT EXISTS override (
    id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id TEXT NOT NULL, action TEXT NOT NULL, severity TEXT,
    paths TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL, created_at TEXT NOT NULL, review_by TEXT);
CREATE TABLE IF NOT EXISTS suite (
    name TEXT PRIMARY KEY, tool TEXT, format TEXT, mapping_ref TEXT);
CREATE TABLE IF NOT EXISTS run (
    id INTEGER PRIMARY KEY AUTOINCREMENT, suite TEXT NOT NULL, branch TEXT NOT NULL, commit_sha TEXT NOT NULL,
    dirty INTEGER NOT NULL DEFAULT 0, trigger TEXT, tool_version TEXT, started_at TEXT, received_at TEXT NOT NULL,
    status TEXT NOT NULL, status_reason TEXT, catalogue_version INTEGER, settings_hash TEXT, mapping_hash TEXT,
    counts TEXT NOT NULL DEFAULT '{}', raw_ref TEXT);
CREATE TABLE IF NOT EXISTS finding (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run(id), rule_id TEXT, raw_rule TEXT,
    severity TEXT NOT NULL, severity_source TEXT NOT NULL, path TEXT, line INTEGER, symbol TEXT, message TEXT,
    fingerprint TEXT NOT NULL, test_id TEXT, outside_profile INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS coverage (
    run_id INTEGER NOT NULL REFERENCES run(id), rule_id TEXT NOT NULL, checked_by TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL, PRIMARY KEY (run_id, rule_id));
CREATE TABLE IF NOT EXISTS recommendation (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, rule_id TEXT, priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open', dismiss_reason TEXT, locations TEXT NOT NULL DEFAULT '[]', text TEXT,
    created_run INTEGER, resolved_run INTEGER, fingerprint TEXT);
CREATE TABLE IF NOT EXISTS attestation (
    id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id TEXT NOT NULL, commit_sha TEXT NOT NULL, kind TEXT NOT NULL,
    verdict TEXT NOT NULL, by TEXT NOT NULL, note TEXT, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS discovery (
    id INTEGER PRIMARY KEY AUTOINCREMENT, commit_sha TEXT, graph_sha TEXT, status TEXT NOT NULL, stack TEXT,
    structure TEXT, profile_guess TEXT, facet_guess TEXT, started_at TEXT, finished_at TEXT);
PRAGMA user_version = 1;
COMMIT;
"""
_MIGRATIONS: dict[int, str] = {1: _V1}  # target user_version -> static script; later ones are built by code


def _v2_script(columns: Callable[[str], set[str]]) -> str:
    """Migration 1 -> 2, idempotent: a table that already has the new shape (a file touched by a newer build or a
    half-applied run) is left as it is."""
    steps = ["BEGIN;"]
    if "commit_sha" in columns("run") and "commit" not in columns("run"):
        steps.append('ALTER TABLE run RENAME COLUMN commit_sha TO "commit";')
    for col, kind in (("value", "REAL"), ("threshold", "REAL"), ("unit", "TEXT")):
        if col not in columns("finding"):
            steps.append(f"ALTER TABLE finding ADD COLUMN {col} {kind};")
    steps += ["CREATE INDEX IF NOT EXISTS run_by_branch ON run (branch, suite, id);",
              "PRAGMA user_version = 2;", "COMMIT;"]
    return "\n".join(steps)


def _v3_script(columns: Callable[[str], set[str]]) -> str:
    """Migration 2 -> 3: how many checks the report held (``tests_total``), idempotent like the previous one."""
    steps = ["BEGIN;"]
    if "tests_total" not in columns("run"):
        steps.append("ALTER TABLE run ADD COLUMN tests_total INTEGER;")
    steps += ["PRAGMA user_version = 3;", "COMMIT;"]
    return "\n".join(steps)


def _v4_script(columns: Callable[[str], set[str]]) -> str:
    """Migration 3 -> 4: how many checks of the report the tool skipped (``tests_skipped``), idempotent. Older runs read 0."""
    steps = ["BEGIN;"]
    if "tests_skipped" not in columns("run"):
        steps.append("ALTER TABLE run ADD COLUMN tests_skipped INTEGER NOT NULL DEFAULT 0;")
    steps += ["PRAGMA user_version = 4;", "COMMIT;"]
    return "\n".join(steps)


def _v5_script(columns: Callable[[str], set[str]]) -> str:
    """Migration 4 -> 5 (discovery of the settings, DESIGN 13.8), idempotent. A settings row of phase 1 was written by
    the page, so ``set_by`` defaults to ``owner``; the record of a discovery gets its input key, proposal and evidence."""
    steps = ["BEGIN;"]
    for table, col, ddl in (
            ("settings", "set_by", "TEXT NOT NULL DEFAULT 'owner'"), ("settings", "discovery_id", "INTEGER"),
            ("settings_history", "discovery_id", "INTEGER"), ("settings_history", "\"commit\"", "TEXT"),
            ("discovery", "branch", "TEXT"), ("discovery", "catalogue_version", "INTEGER"),
            ("discovery", "engine_version", "TEXT"), ("discovery", "input_key", "TEXT"),
            ("discovery", "trigger", "TEXT"), ("discovery", "proposal", "TEXT"), ("discovery", "proposal_hash", "TEXT"),
            ("discovery", "evidence", "TEXT"), ("discovery", "error", "TEXT"), ("discovery", "duration_ms", "INTEGER")):
        if col.strip('"') not in columns(table):
            steps.append(f"ALTER TABLE {table} ADD COLUMN {col} {ddl};")
    steps += ["CREATE UNIQUE INDEX IF NOT EXISTS discovery_input_key ON discovery (input_key);",
              "PRAGMA user_version = 5;", "COMMIT;"]
    return "\n".join(steps)


def _v6_script(columns: Callable[[str], set[str]]) -> str:
    """Migration 5 -> 6 (discovery of the structure, DESIGN 15.4), idempotent: the structure of a discovery, the owner's
    decisions on stack components, and the exception marks of findings."""
    steps = [
        "BEGIN;",
        "CREATE TABLE IF NOT EXISTS structure (discovery_id INTEGER PRIMARY KEY REFERENCES discovery(id), engine TEXT NOT NULL, "
        "bindings_sha TEXT NOT NULL, graph_sha TEXT, graph_status TEXT NOT NULL, matrix_json TEXT NOT NULL, "
        "evaluators_json TEXT NOT NULL, detail_json TEXT NOT NULL DEFAULT '{}', run_id INTEGER, host_json TEXT, "
        "duration_ms INTEGER NOT NULL DEFAULT 0, computed_at TEXT NOT NULL);",
        "CREATE TABLE IF NOT EXISTS stack_decision (component_key TEXT PRIMARY KEY, status TEXT NOT NULL, reason TEXT, "
        "at TEXT NOT NULL, by TEXT NOT NULL);"]
    for col in ("excepted_source", "excepted_reason"):
        if col not in columns("finding"):
            steps.append(f"ALTER TABLE finding ADD COLUMN {col} TEXT;")
    steps += ["PRAGMA user_version = 6;", "COMMIT;"]
    return "\n".join(steps)


def _script_for(target: int, columns: Callable[[str], set[str]]) -> str:
    if target in _MIGRATIONS:
        return _MIGRATIONS[target]
    return {2: _v2_script, 3: _v3_script, 4: _v4_script, 5: _v5_script, 6: _v6_script}[target](columns)


class _Serialized:
    """One connection under one lock; every statement is read to the end before the lock is released."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)

    def query(self, sql: str, args: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with self._lock:
            return list(self._conn.execute(sql, args).fetchall())

    def transaction(self, work: Callable[[sqlite3.Connection], Any]) -> Any:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                result = work(self._conn)
                self._conn.execute("COMMIT")
                return result
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def script(self, sql: str) -> None:
        with self._lock:
            self._conn.executescript(sql)

    def backup_to(self, dest: str) -> None:
        with self._lock:
            target = sqlite3.connect(dest)
            try:
                self._conn.backup(target)
            finally:
                target.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _stamp(clock: Clock) -> str:
    return clock.now().strftime("%Y%m%dT%H%M%SZ")


def replace_id(record: DiscoveryRecord, new_id: int) -> DiscoveryRecord:
    return dataclasses.replace(record, id=new_id)


def _doc(selection: Selection | None, catalogue_version: int | None) -> dict[str, Any]:
    """The settings as the history keeps them (``UNCONFIRMED`` when there was no row)."""
    s = selection or UNCONFIRMED
    return {"profile": s.profile, "approaches": sorted(s.approaches), "facets": sorted(s.facets),
            "dims": {k: sorted(v) for k, v in sorted(s.dims.items())}, "level": s.level,
            "catalogue_version": catalogue_version}


class SqliteProjectStore:
    def __init__(self, data_dir: str, clock: Clock, projects: dict[str, ProjectRef]):
        self._data_dir = data_dir
        self._clock = clock
        self._keys = sorted(projects)
        self._dir = os.path.join(data_dir, "projects")
        os.makedirs(self._dir, exist_ok=True)
        self._dbs: dict[str, _Serialized] = {}
        self._broken: dict[str, str] = {}
        self.migrations: dict[str, dict[str, int]] = {}  # project -> {from, to, settings_rows_owner} of a migration done now
        for key in self._keys:
            try:
                self._dbs[key] = self._open(key)
            except (sqlite3.DatabaseError, OSError, RuntimeError) as exc:  # damage stays local to this project
                self._broken[key] = f"{type(exc).__name__}: {exc}"

    def broken(self) -> dict[str, str]:
        """Projects whose database could not be opened, with the reason."""
        return dict(self._broken)

    # ---- opening, migration ---------------------------------------------------------------------------
    def _path(self, key: str) -> str:
        return os.path.join(self._dir, f"{key}.db")

    def _open(self, key: str) -> _Serialized:
        path = self._path(key)
        had_data = os.path.exists(path) and os.path.getsize(path) > 0
        db = _Serialized(path)
        try:
            version = int(db.query("PRAGMA user_version")[0][0])
            populated = had_data and bool(db.query("SELECT 1 FROM sqlite_master LIMIT 1"))
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"database schema v{version} is newer than this service (v{SCHEMA_VERSION})")
            if version < SCHEMA_VERSION:
                if populated:  # never migrate without a byte copy of what was there
                    shutil.copy2(path, f"{path}.bak-v{version}-{_stamp(self._clock)}")
                for target in range(version + 1, SCHEMA_VERSION + 1):
                    db.script(_script_for(
                        target, lambda table: {row[1] for row in db.query(f"PRAGMA table_info({table})")}))
                if version < 5:  # what P7 asks: how many existing settings rows are now owned by the owner
                    owned = int(db.query("SELECT COUNT(*) FROM settings WHERE set_by = 'owner'")[0][0]) if populated else 0
                    self.migrations[key] = {"from": version, "to": SCHEMA_VERSION, "settings_rows_owner": owned}
                    log.info("project %s: schema v%d -> v%d, %d existing settings row(s) became set_by=owner",
                             key, version, SCHEMA_VERSION, owned)
        except BaseException:
            db.close()
            raise
        return db

    def _db(self, project: str) -> _Serialized:
        if project not in self._keys:
            raise UnknownProject(project, self._keys)
        if project in self._broken:
            raise RuntimeError(f"the database of project {project!r} is unusable ({self._broken[project]})")
        return self._dbs[project]

    # ---- settings -------------------------------------------------------------------------------------
    @staticmethod
    def _selection(row: tuple[Any, ...]) -> Selection:
        profile, approaches, facets, dims, level = row[:5]
        return Selection(profile=profile, approaches=frozenset(json.loads(approaches)),
                         facets=frozenset(json.loads(facets)),
                         dims={k: frozenset(v) for k, v in json.loads(dims).items()}, level=level)

    def read_settings(self, project: str) -> StoredSettings | None:
        rows = self._db(project).query(
            "SELECT profile, approaches, facets, dimensions, level, catalogue_version, set_by, discovery_id "
            "FROM settings WHERE id = 1")
        if not rows:
            return None
        row = rows[0]
        return StoredSettings(selection=self._selection(row), catalogue_version=int(row[5]), set_by=str(row[6]),
                              discovery_id=row[7])

    @staticmethod
    def _put_settings(conn: sqlite3.Connection, selection: Selection, catalogue_version: int, at: str, set_by: str,
                      discovery_id: int | None | bool) -> None:
        """Upsert the row. ``discovery_id=False`` keeps the base as it is (an owner's save does not move it)."""
        base_sql = "discovery_id = settings.discovery_id" if discovery_id is False else "discovery_id = excluded.discovery_id"
        conn.execute(
            "INSERT INTO settings (id, profile, approaches, facets, dimensions, level, catalogue_version, "
            "updated_at, set_by, discovery_id) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "profile = excluded.profile, approaches = excluded.approaches, facets = excluded.facets, "
            "dimensions = excluded.dimensions, level = excluded.level, catalogue_version = excluded.catalogue_version, "
            f"updated_at = excluded.updated_at, set_by = excluded.set_by, {base_sql}",  # base_sql is a constant above
            (selection.profile, json.dumps(sorted(selection.approaches)), json.dumps(sorted(selection.facets)),
             json.dumps({k: sorted(v) for k, v in sorted(selection.dims.items())}), selection.level,
             catalogue_version, at, set_by, None if discovery_id is False else discovery_id))

    def save_settings(self, project: str, selection: Selection, catalogue_version: int, at: str,
                      before: dict[str, Any], after: dict[str, Any]) -> None:
        """The owner saves: ``set_by = owner``; the base (``discovery_id``) stays for the later comparison."""
        def work(conn: sqlite3.Connection) -> None:
            self._put_settings(conn, selection, catalogue_version, at, "owner", False)
            self._log(conn, "settings", at, before, after)
        self._db(project).transaction(work)

    def set_catalogue_version(self, project: str, version: int, at: str, before: dict[str, Any],
                              after: dict[str, Any]) -> None:
        def work(conn: sqlite3.Connection) -> None:
            conn.execute("UPDATE settings SET catalogue_version = ?, updated_at = ?, set_by = 'owner' WHERE id = 1",
                         (version, at))
            self._log(conn, "catalogue_upgrade", at, before, after)
        self._db(project).transaction(work)

    def write_settings(self, project: str, selection: Selection, catalogue_version: int, *, set_by: str,
                       discovery_id: int | None, at: str, history: dict[str, Any]) -> None:
        """Replace the values with ``set_by`` and the base ``discovery_id``, and log ``history`` — one transaction."""
        def work(conn: sqlite3.Connection) -> None:
            self._put_settings(conn, selection, catalogue_version, at, set_by, discovery_id)
            self._log(conn, history["kind"], at, history["before"], history["after"], by=history["by"],
                      discovery_id=history.get("discovery_id"), commit=history.get("commit"))
        self._db(project).transaction(work)

    @staticmethod
    def _log(conn: sqlite3.Connection, kind: str, at: str, before: dict[str, Any], after: dict[str, Any], *,
             by: str = "owner", discovery_id: int | None = None, commit: str | None = None) -> None:
        conn.execute("INSERT INTO settings_history (kind, by, at, before, after, discovery_id, \"commit\") "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (kind, by, at, json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False),
                      discovery_id, commit))

    def history(self, project: str) -> list[dict[str, Any]]:
        rows = self._db(project).query(
            "SELECT kind, by, at, before, after, discovery_id, \"commit\" FROM settings_history ORDER BY id")
        return [{"kind": k, "by": by, "at": at, "before": json.loads(b), "after": json.loads(a),
                 "discovery_id": did, "commit": commit} for k, by, at, b, a, did, commit in rows]

    # ---- discovery ------------------------------------------------------------------------------------
    _DISCOVERY_COLS = ("id", "commit_sha", "branch", "catalogue_version", "engine_version", "input_key", "trigger",
                       "status", "proposal", "proposal_hash", "evidence", "stack", "error", "duration_ms",
                       "started_at", "finished_at")

    @staticmethod
    def _record(row: tuple[Any, ...], with_bodies: bool = True) -> DiscoveryRecord:
        (rid, commit, branch, cat, engine, key, trigger, status, proposal, phash, evidence, stack, error, duration,
         started, finished) = row

        def load(text: str | None) -> Any:
            return json.loads(text) if with_bodies and text else None
        return DiscoveryRecord(id=rid, commit=commit, branch=branch, catalogue_version=cat, engine_version=engine or "",
                               input_key=key, trigger=trigger or "", status=status, proposal=json.loads(proposal) if proposal else None,
                               proposal_hash=phash, evidence=load(evidence), stack=load(stack), error=error,
                               duration_ms=int(duration or 0), started_at=started or "", finished_at=finished or "")

    def _select_discovery(self, project: str, where: str, args: tuple[Any, ...], with_bodies: bool = True,
                          tail: str = "") -> list[DiscoveryRecord]:
        cols = ", ".join(self._DISCOVERY_COLS if with_bodies else
                         [c if c not in ("evidence", "stack") else "NULL" for c in self._DISCOVERY_COLS])
        rows = self._db(project).query(f"SELECT {cols} FROM discovery {where} {tail}", args)  # parts are constants
        return [self._record(r, with_bodies) for r in rows]

    def discovery_by_key(self, project: str, input_key: str) -> DiscoveryRecord | None:
        found = self._select_discovery(project, "WHERE input_key = ?", (input_key,))
        return found[0] if found else None

    def latest_discovery(self, project: str, status: str | None = "ok") -> DiscoveryRecord | None:
        where, args = ("WHERE status = ?", (status,)) if status else ("", ())
        found = self._select_discovery(project, where, args, tail="ORDER BY id DESC LIMIT 1")
        return found[0] if found else None

    def list_discoveries(self, project: str, limit: int) -> list[DiscoveryRecord]:
        return self._select_discovery(project, "", (), with_bodies=False, tail=f"ORDER BY id DESC LIMIT {int(limit)}")

    def get_discovery(self, project: str, discovery_id: int) -> DiscoveryRecord | None:
        found = self._select_discovery(project, "WHERE id = ?", (discovery_id,))
        return found[0] if found else None

    @staticmethod
    def _insert_discovery(conn: sqlite3.Connection, r: DiscoveryRecord) -> int:
        try:
            cur = conn.execute(
                "INSERT INTO discovery (commit_sha, branch, catalogue_version, engine_version, input_key, trigger, "
                "status, proposal, proposal_hash, evidence, stack, error, duration_ms, started_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (r.commit, r.branch, r.catalogue_version, r.engine_version, r.input_key, r.trigger, r.status,
                 json.dumps(r.proposal, ensure_ascii=False) if r.proposal is not None else None, r.proposal_hash,
                 json.dumps(r.evidence, ensure_ascii=False) if r.evidence is not None else None,
                 json.dumps(r.stack, ensure_ascii=False) if r.stack is not None else None, r.error, r.duration_ms,
                 r.started_at, r.finished_at))
        except sqlite3.IntegrityError:
            row = conn.execute("SELECT id FROM discovery WHERE input_key = ?", (r.input_key,)).fetchone()
            raise LookupError(f"discovery with this input key already exists: id {row[0] if row else '?'}") from None
        return int(cur.lastrowid or 0)

    def add_discovery(self, project: str, record: DiscoveryRecord) -> int:
        return int(self._db(project).transaction(lambda conn: self._insert_discovery(conn, record)))

    @staticmethod
    def _trim_discovery(conn: sqlite3.Connection, keep: int) -> None:
        """Retention: the newest ``keep`` records stay; so does every record settings or history points at."""
        conn.execute(
            "DELETE FROM discovery WHERE id NOT IN (SELECT id FROM discovery ORDER BY id DESC LIMIT ?) "
            "AND id NOT IN (SELECT discovery_id FROM settings WHERE discovery_id IS NOT NULL) "
            "AND id NOT IN (SELECT discovery_id FROM settings_history WHERE discovery_id IS NOT NULL)", (keep,))
        conn.execute("DELETE FROM structure WHERE discovery_id NOT IN (SELECT id FROM discovery)")

    def _row(self, conn: sqlite3.Connection) -> SettingsRow | None:
        """The settings row with the proposal it took its values from, read inside the caller's transaction."""
        stored = conn.execute(
            "SELECT profile, approaches, facets, dimensions, level, catalogue_version, set_by, discovery_id "
            "FROM settings WHERE id = 1").fetchone()
        if stored is None:
            return None
        base = None
        if stored[7] is not None:
            got = conn.execute("SELECT proposal FROM discovery WHERE id = ?", (stored[7],)).fetchone()
            base = json.loads(got[0]) if got and got[0] else None
        return SettingsRow(selection=self._selection(stored), catalogue_version=int(stored[5]),
                           set_by=str(stored[6]), discovery_id=stored[7], base=base)

    def _apply_rule(self, conn: sqlite3.Connection, record: DiscoveryRecord, rule: WritingRule, at: str) -> SettingsWrite:
        """Run the writing rule for ``record`` (it has its id) on the current row and write what it decides."""
        row = self._row(conn)
        decision = rule(row, record)
        if decision.selection is not None:
            before = _doc(row.selection, row.catalogue_version) if row else _doc(None, None)
            catalogue_version = int(decision.catalogue_version or record.catalogue_version or 0)
            self._put_settings(conn, decision.selection, catalogue_version, at, "discovery", record.id)
            self._log(conn, decision.kind or "discovery-auto", at, before, _doc(decision.selection, catalogue_version),
                      by="discovery", discovery_id=record.id, commit=record.commit)
        elif decision.set_base and row is not None:
            conn.execute("UPDATE settings SET discovery_id = ? WHERE id = 1", (record.id,))
        return decision

    def record_discovery(self, project: str, record: DiscoveryRecord, rule: WritingRule,
                         keep: int) -> tuple[int, SettingsWrite]:
        def work(conn: sqlite3.Connection) -> tuple[int, SettingsWrite]:
            new_id = self._insert_discovery(conn, record)
            decision = self._apply_rule(conn, replace_id(record, new_id), rule, record.finished_at)
            self._trim_discovery(conn, keep)
            return new_id, decision
        result: tuple[int, SettingsWrite] = self._db(project).transaction(work)
        return result

    def reapply_discovery(self, project: str, discovery_id: int, rule: WritingRule, at: str) -> SettingsWrite:
        """A dedup hit: the record already exists, but the settings may not follow it (the head went A -> B -> A).
        Runs the writing rule for it, in one transaction with the read of the row."""
        def work(conn: sqlite3.Connection) -> SettingsWrite:
            found = conn.execute(f"SELECT {', '.join(self._DISCOVERY_COLS)} FROM discovery WHERE id = ?",
                                 (discovery_id,)).fetchone()
            if found is None:
                raise LookupError(f"discovery {discovery_id} does not exist")
            return self._apply_rule(conn, self._record(found), rule, at)
        result: SettingsWrite = self._db(project).transaction(work)
        return result

    def ok_discovery_for_commit(self, project: str, commit: str) -> DiscoveryRecord | None:
        found = self._select_discovery(project, "WHERE status = 'ok' AND commit_sha = ?", (commit,), with_bodies=False,
                                       tail="ORDER BY id DESC LIMIT 1")
        return found[0] if found else None

    def mutate_settings(self, project: str, change: SettingsChange, at: str) -> None:
        """The owner's actions on what discovery found: ``change`` gets the row and the latest successful record read
        INSIDE the write transaction, so a reset racing a new record takes the newest one."""
        def work(conn: sqlite3.Connection) -> None:
            row = self._row(conn)
            got = conn.execute(f"SELECT {', '.join(self._DISCOVERY_COLS)} FROM discovery WHERE status = 'ok' "
                               "ORDER BY id DESC LIMIT 1").fetchone()
            latest = self._record(got) if got is not None else None
            m = change(row, latest)
            self._put_settings(conn, m.selection, m.catalogue_version, at, m.set_by, m.discovery_id)
            self._log(conn, m.history["kind"], at, m.history["before"], m.history["after"], by=m.history["by"],
                      discovery_id=m.history.get("discovery_id"), commit=m.history.get("commit"))
        self._db(project).transaction(work)

    # ---- overrides ------------------------------------------------------------------------------------
    def add_override(self, project: str, override: Override, at: str) -> int:
        def work(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO override (rule_id, action, severity, paths, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (override.rule_id, override.action, override.severity, json.dumps(list(override.paths)),
                 override.reason, at))
            return int(cur.lastrowid or 0)
        return int(self._db(project).transaction(work))

    def delete_override(self, project: str, override_id: int) -> None:
        def work(conn: sqlite3.Connection) -> None:
            if conn.execute("DELETE FROM override WHERE id = ?", (override_id,)).rowcount == 0:
                raise LookupError(f"override {override_id} does not exist")
        self._db(project).transaction(work)

    def list_overrides(self, project: str) -> list[OverrideRow]:
        rows = self._db(project).query(
            "SELECT id, rule_id, action, severity, paths, reason, created_at, review_by FROM override ORDER BY id")
        return [OverrideRow(id=i, rule_id=r, action=a, severity=s, paths=tuple(json.loads(p)), reason=why,
                            created_at=c, review_by=rb) for i, r, a, s, p, why, c, rb in rows]

    # ---- results --------------------------------------------------------------------------------------
    def reset_results(self, project: str, at: str) -> None:
        db = self._db(project)
        db.backup_to(f"{self._path(project)}.bak-reset-{_stamp(self._clock)}")

        def work(conn: sqlite3.Connection) -> None:
            for table in ("finding", "coverage", "recommendation", "run"):
                conn.execute(f"DELETE FROM {table}")  # table names are constants above, never user input
            # the structure points at the run of the evaluators that is gone: an empty key (no digest equals it) makes the next
            # discovery count it again and submit a fresh `discovery-structure` run; the host part and the decisions stay
            conn.execute("UPDATE structure SET bindings_sha = '', run_id = NULL")
            self._log(conn, "reset_results", at, {}, {})
        db.transaction(work)
        raw = os.path.join(self._data_dir, "raw", project)
        if os.path.isdir(raw):
            shutil.rmtree(raw)

    # ---- runs, findings, coverage ------------------------------------------------------------------------
    def add_run(self, project: str, run: NewRun) -> int:
        def work(conn: sqlite3.Connection) -> int:
            conn.execute("INSERT INTO suite (name, tool, format, mapping_ref) VALUES (?, ?, ?, ?) "
                         "ON CONFLICT(name) DO UPDATE SET tool = excluded.tool, format = excluded.format, "
                         "mapping_ref = excluded.mapping_ref", (run.suite, run.tool, run.format, run.mapping_hash))
            cur = conn.execute(
                'INSERT INTO run (suite, branch, "commit", dirty, trigger, tool_version, started_at, received_at, '
                "status, status_reason, catalogue_version, settings_hash, mapping_hash, counts, tests_total, tests_skipped) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run.suite, run.branch, run.commit, int(run.dirty), run.trigger, run.tool_version, run.started_at,
                 run.received_at, run.status, run.status_reason, run.catalogue_version, run.settings_hash,
                 run.mapping_hash, json.dumps(run.counts), run.tests_total, run.tests_skipped))
            run_id = int(cur.lastrowid or 0)
            conn.executemany(
                "INSERT INTO finding (run_id, rule_id, raw_rule, severity, severity_source, path, line, symbol, "
                "message, fingerprint, test_id, outside_profile, value, threshold, unit, excepted_source, excepted_reason) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(run_id, f.rule_id, f.raw_rule, f.severity, f.severity_source, f.path, f.line, f.symbol, f.message,
                  f.fingerprint, f.test_id, int(f.outside_profile), f.value, f.threshold, f.unit, f.excepted_source,
                  f.excepted_reason)
                 for f in run.findings])
            conn.executemany("INSERT INTO coverage (run_id, rule_id, checked_by, state) VALUES (?, ?, ?, ?)",
                             [(run_id, rule, json.dumps([run.suite]), state) for rule, state in run.coverage])
            for rec in run.recommendations:  # one open recommendation per fingerprint
                exists = conn.execute("SELECT 1 FROM recommendation WHERE kind = ? AND fingerprint = ?",
                                      (rec["kind"], rec["fingerprint"])).fetchone()
                if not exists:
                    conn.execute("INSERT INTO recommendation (kind, rule_id, text, created_run, fingerprint) "
                                 "VALUES (?, ?, ?, ?, ?)",
                                 (rec["kind"], rec.get("rule_id"), rec.get("text"), run_id, rec["fingerprint"]))
            return run_id
        return int(self._db(project).transaction(work))

    def set_raw_ref(self, project: str, run_id: int, ref: str) -> None:
        self._db(project).transaction(lambda c: c.execute("UPDATE run SET raw_ref = ? WHERE id = ?", (ref, run_id)))

    def _run_rows(self, project: str, where: str = "", args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        cols = ("id", "suite", "tool", "format", "branch", "commit", "dirty", "trigger", "tool_version", "started_at",
                "received_at", "status", "status_reason", "catalogue_version", "settings_hash", "mapping_hash",
                "counts", "raw_ref", "tests_total", "tests_skipped")
        sql = ("SELECT r.id, r.suite, s.tool, s.format, r.branch, r.\"commit\", r.dirty, r.trigger, r.tool_version, "
               "r.started_at, r.received_at, r.status, r.status_reason, r.catalogue_version, r.settings_hash, "
               "r.mapping_hash, r.counts, r.raw_ref, r.tests_total, r.tests_skipped FROM run r LEFT JOIN suite s ON s.name = r.suite "
               + where + " ORDER BY r.id")
        out = []
        for row in self._db(project).query(sql, args):
            d = dict(zip(cols, row, strict=True))
            d["dirty"] = bool(d["dirty"])
            d["counts"] = json.loads(d["counts"] or "{}")
            out.append(d)
        return out

    def runs(self, project: str, branch: str | None = None, suite: str | None = None) -> list[dict[str, Any]]:
        clauses, args = [], []
        if branch is not None:
            clauses.append("r.branch = ?")
            args.append(branch)
        if suite is not None:
            clauses.append("r.suite = ?")
            args.append(suite)
        return self._run_rows(project, ("WHERE " + " AND ".join(clauses)) if clauses else "", tuple(args))

    def run(self, project: str, run_id: int) -> dict[str, Any] | None:
        rows = self._run_rows(project, "WHERE r.id = ?", (run_id,))
        return rows[0] if rows else None

    def prune_runs(self, project: str, keep: int, main_branch: str | None = None) -> list[str]:
        """Retention: the newest ``keep`` runs of every (branch, suite) stay. So does everything a comparison needs: the
        run that makes the state of a branch (the last non-invalid one of each suite), the run ``new_only`` compares it
        with (``baseline_run``, the same predicate the query uses), and, on the main branch, the baseline that the first
        run of any other branch compares with."""
        def work(conn: sqlite3.Connection) -> list[str]:
            cols = ("id", "suite", "branch", "status", "raw_ref")
            rows = [dict(zip(cols, r, strict=True)) for r in conn.execute(
                "SELECT id, suite, branch, status, raw_ref FROM run ORDER BY id").fetchall()]
            groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for row in rows:
                groups.setdefault((row["branch"], row["suite"]), []).append(row)
            protected: set[int] = set()
            for (branch, _suite), group in groups.items():
                protected.update(r["id"] for r in group[-keep:])
                state = next((r for r in reversed(group) if r["status"] != "invalid"), None)
                if state is not None:
                    protected.add(state["id"])
                    before = baseline_run(group, state["id"])
                    if before is not None:
                        protected.add(before["id"])
                if main_branch is not None and branch == main_branch:
                    main_baseline = baseline_run(group, 1 << 62)
                    if main_baseline is not None:
                        protected.add(main_baseline["id"])
            doomed = [r for r in rows if r["id"] not in protected]
            for r in doomed:
                conn.execute("DELETE FROM finding WHERE run_id = ?", (r["id"],))
                conn.execute("DELETE FROM coverage WHERE run_id = ?", (r["id"],))
                conn.execute("DELETE FROM run WHERE id = ?", (r["id"],))
            return [str(r["raw_ref"]) for r in doomed if r["raw_ref"]]
        result: list[str] = self._db(project).transaction(work)
        return result

    def state_runs(self, project: str, branch: str) -> list[dict[str, Any]]:
        by_suite: dict[str, list[dict[str, Any]]] = {}
        for row in self.runs(project, branch=branch):
            by_suite.setdefault(row["suite"], []).append(row)
        state: list[dict[str, Any]] = []
        for suite in sorted(by_suite):
            for row in reversed(by_suite[suite]):  # newest first
                if row["status"] == "invalid":
                    continue  # an unusable report does not replace the previous state of the suite
                state.append(row)
                break
        return state

    def findings_of(self, project: str, run_ids: list[int]) -> list[dict[str, Any]]:
        if not run_ids:
            return []
        marks = ",".join("?" * len(run_ids))
        cols = ("id", "run_id", "rule_id", "raw_rule", "severity", "severity_source", "path", "line", "symbol",
                "message", "fingerprint", "test_id", "outside_profile", "value", "threshold", "unit", "excepted_source",
                "excepted_reason")
        rows = self._db(project).query(f"SELECT {', '.join(cols)} FROM finding WHERE run_id IN ({marks}) ORDER BY id",
                                       tuple(run_ids))  # marks are '?' only, never user input
        out = []
        for row in rows:
            d = dict(zip(cols, row, strict=True))
            d["outside_profile"] = bool(d["outside_profile"])
            out.append(d)
        return out

    def coverage_of(self, project: str, run_ids: list[int]) -> list[dict[str, Any]]:
        if not run_ids:
            return []
        marks = ",".join("?" * len(run_ids))
        rows = self._db(project).query(
            f"SELECT run_id, rule_id, state FROM coverage WHERE run_id IN ({marks})", tuple(run_ids))
        return [{"run_id": r, "rule_id": rule, "state": state} for r, rule, state in rows]

    def recommendations(self, project: str, kind: str | None = None) -> list[dict[str, Any]]:
        cols = ("id", "kind", "rule_id", "priority", "status", "text", "created_run", "fingerprint")
        rows = self._db(project).query(
            f"SELECT {', '.join(cols)} FROM recommendation" + (" WHERE kind = ?" if kind else "") + " ORDER BY id",
            (kind,) if kind else ())
        return [dict(zip(cols, row, strict=True)) for row in rows]

    def close(self) -> None:
        for db in self._dbs.values():
            db.close()
        self._dbs.clear()

    # ---- structure of a discovery, decisions on the stack (DESIGN 15.4) ----------------------------------
    _STRUCTURE_COLS = ("discovery_id", "engine", "bindings_sha", "graph_sha", "graph_status", "matrix_json",
                       "evaluators_json", "detail_json", "run_id", "host_json", "duration_ms", "computed_at")

    def get_structure(self, project: str, discovery_id: int) -> StructureRecord | None:
        rows = self._db(project).query(f"SELECT {', '.join(self._STRUCTURE_COLS)} FROM structure WHERE discovery_id = ?",
                                       (discovery_id,))
        if not rows:
            return None
        (did, engine, bsha, gsha, gstatus, matrix, evaluators, detail, run_id, host, duration, computed) = rows[0]
        return StructureRecord(discovery_id=did, engine=engine, bindings_sha=bsha, graph_sha=gsha, graph_status=gstatus,
                               matrix=json.loads(matrix), evaluators=json.loads(evaluators),
                               detail=json.loads(detail or "{}"), run_id=run_id, host=json.loads(host) if host else None,
                               duration_ms=int(duration or 0), computed_at=computed)

    def save_structure(self, project: str, record: StructureRecord) -> None:
        def work(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO structure (discovery_id, engine, bindings_sha, graph_sha, graph_status, matrix_json, "
                "evaluators_json, detail_json, run_id, host_json, duration_ms, computed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(discovery_id) DO UPDATE SET engine = excluded.engine, "
                "bindings_sha = excluded.bindings_sha, graph_sha = excluded.graph_sha, graph_status = excluded.graph_status, "
                "matrix_json = excluded.matrix_json, evaluators_json = excluded.evaluators_json, "
                "detail_json = excluded.detail_json, run_id = excluded.run_id, duration_ms = excluded.duration_ms, "
                "computed_at = excluded.computed_at",  # host_json stays: the host part is not the service's to recount
                (record.discovery_id, record.engine, record.bindings_sha, record.graph_sha, record.graph_status,
                 json.dumps(record.matrix, ensure_ascii=False, sort_keys=True),
                 json.dumps(record.evaluators, ensure_ascii=False, sort_keys=True),
                 json.dumps(record.detail, ensure_ascii=False, sort_keys=True), record.run_id,
                 json.dumps(record.host, ensure_ascii=False) if record.host is not None else None,
                 record.duration_ms, record.computed_at))
        self._db(project).transaction(work)

    def set_structure_host(self, project: str, discovery_id: int, host: dict[str, Any]) -> None:
        def work(conn: sqlite3.Connection) -> None:
            if conn.execute("UPDATE structure SET host_json = ? WHERE discovery_id = ?",
                            (json.dumps(host, ensure_ascii=False), discovery_id)).rowcount == 0:
                raise LookupError(f"discovery {discovery_id} has no structure yet")
        self._db(project).transaction(work)

    def stack_decisions(self, project: str) -> list[StackDecision]:
        rows = self._db(project).query(
            "SELECT component_key, status, reason, at, by FROM stack_decision ORDER BY component_key")
        return [StackDecision(component_key=k, status=s, reason=r, at=a, by=b) for k, s, r, a, b in rows]

    def set_stack_decision(self, project: str, decision: StackDecision) -> None:
        self._db(project).transaction(lambda conn: conn.execute(
            "INSERT INTO stack_decision (component_key, status, reason, at, by) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(component_key) DO UPDATE SET status = excluded.status, reason = excluded.reason, "
            "at = excluded.at, by = excluded.by",
            (decision.component_key, decision.status, decision.reason, decision.at, decision.by)))
