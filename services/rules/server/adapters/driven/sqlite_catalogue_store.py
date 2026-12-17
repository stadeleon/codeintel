"""catalogue.db — the append-only store of imported catalogue versions.

Tables: ``versions``, ``rules`` (one row per rule and version), ``version_meta`` (profiles, approaches, dimensions,
facets, areas, removed ids and the raw index of that version). Triggers refuse UPDATE and DELETE, so a stored version
can never change. The file is created by the first import, never earlier.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from typing import Any

from ports.catalogue import NewVersion, StoredVersion

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS versions (id INTEGER PRIMARY KEY AUTOINCREMENT, sha TEXT NOT NULL UNIQUE, "
    "imported_at TEXT NOT NULL, rule_count INTEGER NOT NULL, levels TEXT NOT NULL, kinds TEXT NOT NULL, "
    "warnings TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rules (version_id INTEGER NOT NULL REFERENCES versions(id), rule_id TEXT NOT NULL, "
    "hash TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY (version_id, rule_id))",
    "CREATE TABLE IF NOT EXISTS version_meta (version_id INTEGER NOT NULL REFERENCES versions(id), "
    "key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (version_id, key))",
    *(f"CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()}_refused BEFORE {op} ON {t} "
      f"BEGIN SELECT RAISE(ABORT, 'catalogue.db is append-only'); END"
      for t in ("versions", "rules", "version_meta") for op in ("UPDATE", "DELETE")),
)


class SqliteCatalogueStore:
    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        with open(path, "ab"):  # an empty file until the first import: no schema, no versions
            pass

    def _read(self) -> sqlite3.Connection | None:
        if not os.path.exists(self._path):
            return None
        conn = sqlite3.connect(f"file:{self._path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def _meta(self, conn: sqlite3.Connection, version_id: int, key: str) -> Any:
        row = conn.execute("SELECT value FROM version_meta WHERE version_id = ? AND key = ?",
                           (version_id, key)).fetchone()
        return json.loads(row["value"]) if row else None

    def _stored(self, conn: sqlite3.Connection, row: sqlite3.Row) -> StoredVersion:
        return StoredVersion(id=row["id"], sha=row["sha"], imported_at=row["imported_at"],
                             rule_count=row["rule_count"], levels=json.loads(row["levels"]),
                             removed=tuple(self._meta(conn, row["id"], "removed") or ()),
                             warnings=tuple(json.loads(row["warnings"])), kinds=json.loads(row["kinds"]))

    def find(self, sha: str) -> StoredVersion | None:
        conn = self._read()
        if conn is None:
            return None
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'versions'").fetchone():
                return None
            row = conn.execute("SELECT * FROM versions WHERE sha = ?", (sha,)).fetchone()
            return self._stored(conn, row) if row else None
        finally:
            conn.close()

    def latest_index(self) -> dict[str, Any] | None:
        conn = self._read()
        if conn is None:
            return None
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'versions'").fetchone():
                return None
            row = conn.execute("SELECT id FROM versions ORDER BY id DESC LIMIT 1").fetchone()
            if row is None:
                return None
            index = self._meta(conn, row["id"], "index")
            return index if isinstance(index, dict) else None
        finally:
            conn.close()

    def latest_version_id(self) -> int | None:
        conn = self._read()
        if conn is None:
            return None
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'versions'").fetchone():
                return None
            row = conn.execute("SELECT id FROM versions ORDER BY id DESC LIMIT 1").fetchone()
            return int(row["id"]) if row else None
        finally:
            conn.close()

    def index_of(self, version_id: int) -> dict[str, Any] | None:
        """The raw index of one stored version (to be parsed again), or None when there is no such version."""
        conn = self._read()
        if conn is None:
            return None
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'versions'").fetchone():
                return None
            index = self._meta(conn, version_id, "index")
            return index if isinstance(index, dict) else None
        finally:
            conn.close()

    def versions(self) -> list[StoredVersion]:
        conn = self._read()
        if conn is None:
            return []
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'versions'").fetchone():
                return []
            return [self._stored(conn, r) for r in conn.execute("SELECT * FROM versions ORDER BY id")]
        finally:
            conn.close()

    def rules_of(self, version_id: int) -> list[dict[str, Any]]:
        """Stored bodies of every rule of a version, in catalogue order."""
        conn = self._read()
        if conn is None:
            return []
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'versions'").fetchone():
                return []
            index = self._meta(conn, version_id, "index")
            order = [r["id"] for r in (index or {}).get("rules", [])] if isinstance(index, dict) else []
            bodies = {r["rule_id"]: json.loads(r["body"]) for r in conn.execute(
                "SELECT rule_id, body FROM rules WHERE version_id = ?", (version_id,))}
            return [bodies[i] for i in order if i in bodies]
        finally:
            conn.close()

    def rule_history(self, rule_id: str) -> list[dict[str, Any]]:
        """The rule in every version that has it: version id, commit SHA and content hash, oldest first."""
        conn = self._read()
        if conn is None:
            return []
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'versions'").fetchone():
                return []
            rows = conn.execute("SELECT v.id AS version, v.sha AS sha, r.hash AS hash FROM rules r "
                                "JOIN versions v ON v.id = r.version_id WHERE r.rule_id = ? ORDER BY v.id",
                                (rule_id,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def version_count(self) -> int:
        conn = self._read()
        if conn is None:
            return 0
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'versions'").fetchone():
                return 0
            return int(conn.execute("SELECT count(*) FROM versions").fetchone()[0])
        finally:
            conn.close()

    def add(self, version: NewVersion) -> int:
        with self._lock:
            conn = sqlite3.connect(self._path, isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for statement in _SCHEMA:
                        conn.execute(statement)
                    cur = conn.execute(
                        "INSERT INTO versions (sha, imported_at, rule_count, levels, kinds, warnings) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (version.sha, version.imported_at, version.rule_count, json.dumps(version.levels),
                         json.dumps(version.kinds), json.dumps(version.warnings, ensure_ascii=False)))
                    version_id = int(cur.lastrowid or 0)
                    conn.executemany(
                        "INSERT INTO rules (version_id, rule_id, hash, body) VALUES (?, ?, ?, ?)",
                        [(version_id, rid, digest, json.dumps(body, ensure_ascii=False, sort_keys=True))
                         for rid, digest, body in version.rules])
                    conn.executemany(
                        "INSERT INTO version_meta (version_id, key, value) VALUES (?, ?, ?)",
                        [(version_id, key, json.dumps(value, ensure_ascii=False, sort_keys=True))
                         for key, value in version.meta.items()])
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                return version_id
            finally:
                conn.close()
