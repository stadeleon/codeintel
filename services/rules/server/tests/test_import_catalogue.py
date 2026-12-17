"""Catalogue import with versions (PLAN Task 5, DESIGN 3.1 "Імпорт").

Driven through the real HTTP route on a real app and a real temporary git repository holding a copy of the dev-rules
index at 1bf2b6f (``support.Env``).  Contract:

    POST /api/catalogue/import  {"sha": "<40 hex>", "dirty": false}
      200 {"version_id", "created": bool, "counts": {"rules": N, "levels": {...}, "removed": N}, "warnings": [...]}
      409  dirty tree (``dirty: true``) or HEAD of the catalogue repo != sha;        nothing is written
      422  malformed body or a catalogue that fails validation; the body names the field path; nothing is written
    ``/data/catalogue.db`` is append-only: tables ``versions``, ``rules``, ``version_meta`` (PLAN Task 5).
"""
import copy
import json
import sqlite3
import unittest

import yaml

from support import Env, git

ZERO_SHA = "0" * 40


def rows(db_path, sql, *args):
    if not db_path.exists():
        return []
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


class ImportCatalogueTest(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.c = self.env.start()
        self.db = self.env.data_dir / "catalogue.db"
        self.repo = self.env.catalogue_repo

    def tearDown(self):
        self.env.close()

    def post(self, sha=None, dirty=False, body=None):
        payload = body if body is not None else {"sha": sha or self.repo.head(), "dirty": dirty}
        return self.c.post("/api/catalogue/import", headers=self.env.H, json=payload)

    def version_count(self):
        try:
            return rows(self.db, "SELECT COUNT(*) FROM versions")[0][0]
        except sqlite3.OperationalError:  # no schema yet == nothing written
            return 0

    def rule_count(self):
        try:
            return rows(self.db, "SELECT COUNT(*) FROM rules")[0][0]
        except sqlite3.OperationalError:
            return 0

    def index_data(self):
        return yaml.safe_load((self.repo.path / "rules" / "index.yaml").read_text(encoding="utf-8"))

    def commit_index(self, data, message="edit"):
        text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        return self.repo.commit({"rules/index.yaml": text}, message)

    # ---- the first import ----------------------------------------------------
    def test_first_import_creates_a_version_with_the_sha(self):
        r = self.post()
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertIs(body["created"], True)
        self.assertEqual(body["counts"]["rules"], 149)
        self.assertEqual(body["counts"]["levels"], {"baseline": 47, "standard": 80, "strict": 22})
        self.assertEqual(body["counts"]["removed"], 0)
        self.assertEqual(body["warnings"], [])
        ver = rows(self.db, "SELECT id, sha, imported_at, rule_count, levels FROM versions")
        self.assertEqual(len(ver), 1)
        self.assertEqual(ver[0][1], self.env.catalogue_sha)
        self.assertEqual(ver[0][3], 149)
        self.assertEqual(json.loads(ver[0][4]), {"baseline": 47, "standard": 80, "strict": 22})
        self.assertTrue(ver[0][2].startswith("2026-11-29T12:00:00"), ver[0][2])  # time comes from the clock port
        self.assertEqual(body["version_id"], ver[0][0])

    def test_rules_are_stored_with_hash_and_body(self):
        self.post()
        r = rows(self.db, "SELECT rule_id, hash, body FROM rules WHERE rule_id = 'DOC-001'")
        self.assertEqual(len(r), 1)
        self.assertRegex(r[0][1], r"^[0-9a-f]{64}$")
        self.assertEqual(json.loads(r[0][2])["id"], "DOC-001")
        self.assertEqual(self.rule_count(), 149)

    def test_meta_keeps_profiles_approaches_dimensions_facets_and_areas(self):
        self.post()
        keys = {k for (k,) in rows(self.db, "SELECT key FROM version_meta")}
        for expected in ("profiles", "approaches", "dimensions", "facets", "areas"):
            self.assertIn(expected, keys)

    def test_import_never_writes_to_the_catalogue_repository(self):
        head = self.repo.head()
        self.post()
        self.assertEqual(git(self.repo.path, "status", "--porcelain"), "")
        self.assertEqual(self.repo.head(), head)

    # ---- idempotency ---------------------------------------------------------
    def test_repeat_import_of_the_same_sha_changes_nothing(self):
        first = self.post().json()
        before = self.env.sha256_of(self.db)
        again = self.post()
        self.assertEqual(again.status_code, 200)
        self.assertIs(again.json()["created"], False)
        self.assertEqual(again.json()["version_id"], first["version_id"])
        self.assertEqual(self.env.sha256_of(self.db), before, "catalogue.db must be byte-identical after a repeat")
        self.assertEqual(self.version_count(), 1)

    # ---- refusals ------------------------------------------------------------
    def test_dirty_tree_is_409_and_writes_nothing(self):
        r = self.post(dirty=True)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.version_count(), 0)
        self.assertEqual(self.rule_count(), 0)

    def test_head_that_differs_from_the_requested_sha_is_refused(self):
        old = self.repo.head()
        self.repo.commit({"NOTE.md": "second commit"}, "second")
        r = self.post(sha=old)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.version_count(), 0)

    def test_unknown_sha_is_refused(self):
        r = self.post(sha=ZERO_SHA)
        self.assertIn(r.status_code, (409, 422))
        self.assertEqual(self.version_count(), 0)

    def test_malformed_body_is_422(self):
        for body in ({"sha": "zzz", "dirty": False}, {"dirty": False}, {"sha": 5, "dirty": False}, []):
            with self.subTest(body=body):
                r = self.post(body=body)
                self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.version_count(), 0)

    def test_invalid_field_is_422_with_the_field_path_and_writes_nothing(self):
        data = self.index_data()
        data["rules"][12]["severity"] = {"baseline": "warning", "standard": "critical", "strict": "note"}
        self.commit_index(data)
        r = self.post()
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("rules[12].severity", r.text)
        self.assertEqual(self.version_count(), 0)
        self.assertEqual(self.rule_count(), 0)

    def test_missing_doc_file_is_422(self):
        data = self.index_data()
        data["rules"][3]["doc"] = "rules/99-NOPE.md#X"
        self.commit_index(data)
        r = self.post()
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("rules[3].doc", r.text)

    def test_an_invalid_import_does_not_damage_an_earlier_version(self):
        self.post()
        before = rows(self.db, "SELECT rule_id, hash, body FROM rules ORDER BY rule_id")
        data = self.index_data()
        data["schema"] = 2
        self.commit_index(data)
        self.assertEqual(self.post().status_code, 422)
        self.assertEqual(rows(self.db, "SELECT rule_id, hash, body FROM rules ORDER BY rule_id"), before)
        self.assertEqual(self.version_count(), 1)

    # ---- a second commit -----------------------------------------------------
    def test_second_commit_without_a_rule_is_a_new_version_and_the_old_one_is_untouched(self):
        first = self.post().json()
        old_rows = rows(self.db, "SELECT rule_id, hash, body FROM rules WHERE version_id = ? ORDER BY rule_id",
                        first["version_id"])
        data = self.index_data()
        data["rules"] = [r for r in data["rules"] if r["id"] != "DOC-003"]
        data["rule_count"] = 148
        self.commit_index(data, "drop DOC-003")
        second = self.post()
        self.assertEqual(second.status_code, 200, second.text)
        body = second.json()
        self.assertIs(body["created"], True)
        self.assertNotEqual(body["version_id"], first["version_id"])
        self.assertEqual(body["counts"]["rules"], 148)
        self.assertEqual(body["counts"]["removed"], 1)
        self.assertEqual(self.version_count(), 2)
        new_ids = {rid for (rid,) in rows(self.db, "SELECT rule_id FROM rules WHERE version_id = ?",
                                          body["version_id"])}
        self.assertNotIn("DOC-003", new_ids)
        self.assertEqual(len(new_ids), 148)
        self.assertEqual(rows(self.db, "SELECT rule_id, hash, body FROM rules WHERE version_id = ? ORDER BY rule_id",
                              first["version_id"]), old_rows)

    def test_repeat_of_the_second_sha_is_idempotent_too(self):
        self.post()
        data = copy.deepcopy(self.index_data())
        data["rules"] = data["rules"][:-1]
        data["rule_count"] = 148
        self.commit_index(data)
        self.post()
        before = self.env.sha256_of(self.db)
        self.assertIs(self.post().json()["created"], False)
        self.assertEqual(self.env.sha256_of(self.db), before)


class ImportWithoutCatalogueTest(unittest.TestCase):
    def test_missing_catalogue_repository_is_a_clear_refusal_not_a_crash(self):
        env = Env(with_catalogue_repo=False)
        try:
            c = env.start(raise_server_exceptions=False)
            r = c.post("/api/catalogue/import", headers=env.H, json={"sha": ZERO_SHA, "dirty": False})
            self.assertIn(r.status_code, (409, 422, 503), r.text)
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
