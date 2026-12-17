"""``why`` and ``how``: the optional rationale and check-recipe paragraphs of a rule (dev-rules b8d532e).

Expected values are read from the snapshot ``testdata/catalogue/b8d532e`` (and the previous one, 1bf2b6f, which has no
such fields at all), not from the code under test.  Facts counted independently with grep on both snapshots:
149 rules, 149 ``why`` and 149 ``how`` in b8d532e, none in 1bf2b6f; levels 47/80/22 in both.
"""
import copy
import unittest

import yaml

from domain.catalogue import CatalogueError, parse_catalogue
from support import CATALOGUE_FIXTURE, CATALOGUE_OLD_FIXTURE, CATALOGUE_WHYHOW_FIXTURE
from world import World, import_modified_catalogue
from support import mcp_call


def index(fixture):
    return yaml.safe_load((fixture / "rules" / "index.yaml").read_text(encoding="utf-8"))


def parse(data, fixture=CATALOGUE_WHYHOW_FIXTURE):
    return parse_catalogue(data, lambda ref: (fixture / ref.split("#")[0]).is_file())[0]


def rule(cat, rule_id):
    return next(r for r in cat.rules if r.id == rule_id)


def entry(data, rule_id):
    return next(r for r in data["rules"] if r["id"] == rule_id)


class ParserTest(unittest.TestCase):
    def setUp(self):
        self.new, self.old = index(CATALOGUE_WHYHOW_FIXTURE), index(CATALOGUE_OLD_FIXTURE)

    def test_the_snapshots_are_what_the_tests_assume(self):
        self.assertEqual((len(self.new["rules"]), sum("why" in r for r in self.new["rules"]), sum("how" in r for r in self.new["rules"])), (149, 149, 149))
        self.assertEqual((len(self.old["rules"]), sum("why" in r or "how" in r for r in self.old["rules"])), (149, 0))

    def test_why_and_how_are_read_as_given(self):
        cat = parse(self.new)
        for rid in ("TEST-004", "DOC-001", "SEC-008"):
            with self.subTest(rule=rid):
                src = entry(self.new, rid)
                self.assertEqual((rule(cat, rid).why, rule(cat, rid).how), (src["why"], src["how"]))
        self.assertIn("`AGENTS.md`", rule(cat, "DOC-001").how)

    def test_both_are_optional_a_catalogue_without_them_parses(self):
        cat = parse(self.old, CATALOGUE_OLD_FIXTURE)
        self.assertEqual(len(cat.rules), 149)
        self.assertTrue(all(r.why is None and r.how is None for r in cat.rules))

    def test_one_of_the_two_may_be_missing_and_an_empty_string_is_absent(self):
        data = copy.deepcopy(self.new)
        del entry(data, "TEST-004")["how"]
        entry(data, "DOC-001")["why"] = ""
        cat = parse(data)
        self.assertEqual((rule(cat, "TEST-004").how, rule(cat, "DOC-001").why), (None, None))
        self.assertIsNotNone(rule(cat, "TEST-004").why)
        self.assertIsNotNone(rule(cat, "DOC-001").how)

    def test_a_non_string_fails_and_names_the_field(self):
        for field, bad in (("why", 5), ("how", ["a", "b"]), ("why", {"x": 1}), ("how", True)):
            with self.subTest(field=field, bad=bad):
                data = copy.deepcopy(self.new)
                entry(data, "TEST-004")[field] = bad
                with self.assertRaises(CatalogueError) as cm:
                    parse(data)
                hits = [(p, m) for p, m in cm.exception.errors if p.endswith(f".{field}")]
                self.assertEqual(len(hits), 1, cm.exception.errors)
                self.assertIn("string", hits[0][1])
                position = next(i for i, r in enumerate(self.new["rules"]) if r["id"] == "TEST-004")
                self.assertIn(f"[{position}]", hits[0][0], "the path names the rule's position")

    def test_the_hash_of_a_rule_without_them_is_the_old_hash(self):
        old = parse(self.old, CATALOGUE_OLD_FIXTURE)
        stripped = copy.deepcopy(self.new)
        for r in stripped["rules"]:
            r.pop("why", None)
            r.pop("how", None)
        again = parse(stripped)
        self.assertEqual({r.id: r.hash for r in again.rules}, {r.id: r.hash for r in old.rules})

    def test_the_hash_changes_when_the_text_is_added_or_edited(self):
        old = parse(self.old, CATALOGUE_OLD_FIXTURE)
        new = parse(self.new)
        self.assertTrue(all(rule(new, r.id).hash != r.hash for r in old.rules), "every rule gained text, so every hash moved")
        edited = copy.deepcopy(self.new)
        entry(edited, "TEST-004")["why"] += " (edited)"
        cat = parse(edited)
        changed = [r.id for r in cat.rules if r.hash != rule(new, r.id).hash]
        self.assertEqual(changed, ["TEST-004"], "an edit of one text moves only that rule's hash")

    def test_why_and_how_are_separate_in_the_hash(self):
        a, b = copy.deepcopy(self.new), copy.deepcopy(self.new)
        entry(a, "TEST-004")["why"], entry(a, "TEST-004")["how"] = "X", "Y"
        entry(b, "TEST-004")["why"], entry(b, "TEST-004")["how"] = "Y", "X"
        self.assertNotEqual(rule(parse(a), "TEST-004").hash, rule(parse(b), "TEST-004").hash)


class ApiAndMcpTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.src = index(CATALOGUE_FIXTURE)

    def card(self, rid, **q):
        r = self.w.client.get(f"/api/catalogue/rules/{rid}", headers=self.w.H, params=q)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_rule_api_carries_the_texts(self):
        for rid in ("TEST-004", "SEC-008", "DOC-001"):
            with self.subTest(rule=rid):
                card = self.card(rid)
                self.assertEqual((card["why"], card["how"]), (entry(self.src, rid)["why"], entry(self.src, rid)["how"]))

    def test_rule_get_of_mcp_carries_the_same_texts(self):
        out = mcp_call(self.w.client, "rule_get", {"id": "DOC-001"})
        self.assertEqual((out["why"], out["how"]), (entry(self.src, "DOC-001")["why"], entry(self.src, "DOC-001")["how"]))

    def test_a_rule_without_them_has_null_not_a_missing_key_or_an_empty_string(self):
        def strip(data):
            r = entry(data, "DOC-007")
            r.pop("why"), r.pop("how")
        import_modified_catalogue(self.w, strip)
        card = self.card("DOC-007")
        self.assertIn("why", card)
        self.assertIn("how", card)
        self.assertIsNone(card["why"])
        self.assertIsNone(card["how"])
        out = mcp_call(self.w.client, "rule_get", {"id": "DOC-007"})
        self.assertEqual((out["why"], out["how"]), (None, None))
        self.assertIsNotNone(self.card("DOC-006")["why"], "the neighbour still has its text")

    def test_a_new_catalogue_version_marks_the_changed_text_and_keeps_the_old_one_readable(self):
        original = entry(self.src, "TEST-004")["why"]
        import_modified_catalogue(self.w, lambda d: entry(d, "TEST-004").update(why=original + " Додано речення."))
        latest = self.card("TEST-004")
        first = mcp_call(self.w.client, "rule_get", {"id": "TEST-004", "version": self.w.version})
        self.assertEqual(first["why"], original)
        self.assertEqual(latest["why"], original + " Додано речення.")
        hashes = [h["hash"] for h in latest["history"]]
        self.assertEqual(len(hashes), 2)
        self.assertNotEqual(hashes[0], hashes[1], "the history marks the version in which the text changed")
        other = self.card("TEST-018")
        self.assertEqual(len({h["hash"] for h in other["history"]}), 1, "an untouched rule shows no change")

    def test_the_catalogue_listing_stays_light(self):
        rows = self.w.client.get("/api/catalogue", headers=self.w.H).json()["rules"]
        self.assertEqual(len(rows), 149)
        self.assertTrue(all("why" not in r and "how" not in r for r in rows), "long texts are fetched per rule, not for 149 rows")

    def test_a_bad_text_in_a_new_version_is_refused_with_the_field_and_changes_nothing(self):
        path = self.w.env.catalogue_repo.path / "rules" / "index.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        entry(data, "TEST-004")["why"] = 5
        sha = self.w.env.catalogue_repo.commit({"rules/index.yaml": yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}, "bad")
        r = self.w.client.post("/api/catalogue/import", headers=self.w.H, json={"sha": sha, "dirty": False})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertTrue(any(e["path"].endswith(".why") for e in r.json()["errors"]), r.text)
        self.assertEqual(len(self.w.client.get("/api/catalogue", headers=self.w.H).json()["versions"]), 1)


if __name__ == "__main__":
    unittest.main()
