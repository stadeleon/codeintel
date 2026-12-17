"""Groups of areas (dev-rules 5a0d2d7): the tabs of the catalogue page.

Facts counted independently with grep on ``testdata/catalogue/5a0d2d7/rules/index.yaml`` (149 rules, 13 areas, 4 groups):
  areas   DOC 7 · PROC 22 · ROLE 11 · COMM 6 | GATE 7 · VER 8 · TEST 19 | ARCH 29 · CONF 9 · LANG 5 · UI 5 | SEC 9 · TOOL 12
  groups  process 46 · quality 34 · architecture 48 · security-tools 21
The importer refuses a catalogue whose groups do not partition its areas, naming the field.
"""
import copy
import unittest

import yaml

from domain.catalogue import CatalogueError, parse_catalogue
from support import CATALOGUE_FIXTURE, CATALOGUE_OLD_FIXTURE, CATALOGUE_WHYHOW_FIXTURE, Env, Repo, mcp_call, read_tree
from world import World

AREA_RULES = {"DOC": 7, "PROC": 22, "ROLE": 11, "COMM": 6, "GATE": 7, "VER": 8, "TEST": 19, "ARCH": 29, "CONF": 9, "LANG": 5, "UI": 5,
              "SEC": 9, "TOOL": 12}
GROUP_RULES = {"process": 46, "quality": 34, "architecture": 48, "security-tools": 21}
GROUP_AREAS = {"process": ["PROC", "ROLE", "DOC", "COMM"], "quality": ["TEST", "VER", "GATE"],
               "architecture": ["ARCH", "CONF", "LANG", "UI"], "security-tools": ["SEC", "TOOL"]}


def index(fixture=CATALOGUE_FIXTURE):
    return yaml.safe_load((fixture / "rules" / "index.yaml").read_text(encoding="utf-8"))


def parse(data):
    return parse_catalogue(data, lambda ref: True)[0]


def errors_of(data):
    with_ = None
    try:
        parse(data)
    except CatalogueError as exc:
        with_ = exc.errors
    return with_


def group(data, gid):
    return next(g for g in data["groups"] if g["id"] == gid)


def area(data, aid):
    return next(a for a in data["areas"] if a["id"] == aid)


class SnapshotTest(unittest.TestCase):
    """The expected numbers hold in the snapshot itself (so the tests below compare with the data, not with the code)."""

    def test_the_counts_of_the_snapshot(self):
        data = index()
        by_area, by_group = {}, {}
        for r in data["rules"]:
            by_area[r["ext"]["area"]] = by_area.get(r["ext"]["area"], 0) + 1
            by_group[r["ext"]["group"]] = by_group.get(r["ext"]["group"], 0) + 1
        self.assertEqual(by_area, AREA_RULES)
        self.assertEqual(by_group, GROUP_RULES)
        self.assertEqual(sum(AREA_RULES.values()), 149)
        self.assertEqual({g["id"]: g["areas"] for g in data["groups"]}, GROUP_AREAS)
        self.assertEqual({a["id"]: a["rule_count"] for a in data["areas"]}, AREA_RULES)


class ValidationTest(unittest.TestCase):
    def setUp(self):
        self.data = index()

    def test_the_real_catalogue_is_valid(self):
        self.assertEqual(len(parse(self.data).rules), 149)
        self.assertEqual([g["id"] for g in parse(self.data).extra["groups"]], list(GROUP_AREAS))

    def test_an_area_in_no_group_is_refused_and_named(self):
        group(self.data, "security-tools")["areas"].remove("SEC")
        errors = errors_of(self.data)
        self.assertEqual([(p, m) for p, m in errors if "SEC" in m], [("areas", "area 'SEC' belongs to no group")])

    def test_an_area_in_two_groups_is_refused_with_the_field_and_both_groups(self):
        group(self.data, "process")["areas"].append("TEST")
        errors = errors_of(self.data)
        hit = [(p, m) for p, m in errors if "TEST" in m and p.startswith("groups[")]
        self.assertEqual(len(hit), 1, errors)
        path, message = hit[0]
        self.assertEqual(path, "groups[1].areas", "the second group that claims the area is the one named")
        self.assertIn("'process'", message, "the group that already owns it")
        self.assertIn("exactly one group", message)

    def test_an_unknown_area_in_a_group_is_refused_and_named(self):
        group(self.data, "quality")["areas"].append("ZZZ")
        errors = errors_of(self.data)
        self.assertEqual([(p, m) for p, m in errors if "ZZZ" in m], [("groups[1].areas", "unknown area 'ZZZ'")])

    def test_an_area_whose_own_group_disagrees_with_the_list_is_refused(self):
        area(self.data, "SEC")["group"] = "quality"
        errors = errors_of(self.data)
        self.assertTrue(any(p == "areas" and "SEC" in m and "quality" in m and "security-tools" in m for p, m in errors), errors)

    def test_a_rule_of_an_unknown_area_is_refused_with_the_rule_named(self):
        self.data["rules"][0]["ext"]["area"] = "NOPE"
        errors = errors_of(self.data)
        self.assertTrue(any(p.startswith("rules.") and p.endswith("ext.area") and "NOPE" in m for p, m in errors), errors)

    def test_a_rules_group_must_equal_the_group_of_its_area(self):
        rule = next(r for r in self.data["rules"] if r["ext"]["area"] == "SEC")  # SEC is in "security-tools"
        rule["ext"]["group"] = "quality"
        errors = errors_of(self.data)
        hit = [(p, m) for p, m in errors if p == f"rules.{rule['id']}.ext.group"]
        self.assertEqual(len(hit), 1, errors)
        self.assertIn("'quality'", hit[0][1])
        self.assertIn("'SEC'", hit[0][1])
        self.assertIn("'security-tools'", hit[0][1])

    def test_a_rules_group_that_agrees_with_its_area_or_is_absent_is_fine(self):
        for rule in self.data["rules"]:
            self.assertEqual(rule["ext"].get("group"), next(g["id"] for g in self.data["groups"] if rule["ext"]["area"] in g["areas"]),
                             "the snapshot states the group of every rule")
        self.assertEqual(len(parse(self.data).rules), 149)
        for rule in self.data["rules"]:
            rule["ext"].pop("group", None)
        self.assertEqual(len(parse(self.data).rules), 149, "no ext.group at all: nothing to disagree")

    def test_every_rule_that_disagrees_is_named_not_just_the_first(self):
        sec = [r for r in self.data["rules"] if r["ext"]["area"] == "SEC"][:3]
        for r in sec:
            r["ext"]["group"] = "process"
        names = {p for p, _ in errors_of(self.data) if p.endswith("ext.group")}
        self.assertEqual(names, {f"rules.{r['id']}.ext.group" for r in sec})

    def test_a_group_title_must_be_a_non_empty_string(self):
        for bad in ("", "   ", None, 5, ["Process"], {"uk": "x"}):
            with self.subTest(title=bad):
                data = copy.deepcopy(self.data)
                group(data, "quality")["title"] = bad
                self.assertIn("groups[1].title", [p for p, _ in errors_of(data)])
        data = copy.deepcopy(self.data)
        del group(data, "quality")["title"]
        self.assertIn("groups[1].title", [p for p, _ in errors_of(data)], "a missing title too")

    def test_an_areas_group_must_be_a_string(self):
        for bad in (5, ["quality"], {"id": "quality"}, True):
            with self.subTest(group=bad):
                data = copy.deepcopy(self.data)
                area(data, "TEST")["group"] = bad
                errors = errors_of(data)
                self.assertIn("areas[5].group", [p for p, _ in errors], errors)

    def test_the_group_id_all_is_reserved_for_the_tab_of_every_group(self):
        data = copy.deepcopy(self.data)
        group(data, "process")["id"] = "all"
        for a in data["areas"]:
            if a.get("group") == "process":
                a["group"] = "all"
        for r in data["rules"]:
            if r["ext"].get("group") == "process":
                r["ext"]["group"] = "all"
        errors = errors_of(data)
        hit = [(p, m) for p, m in errors if p == "groups[0].id"]
        self.assertEqual(len(hit), 1, errors)
        self.assertIn("reserved", hit[0][1])
        self.assertIn("'all'", hit[0][1])

    def test_a_group_named_like_all_is_not_confused_with_one_that_only_contains_it(self):
        data = copy.deepcopy(self.data)
        for old, new in (("security-tools", "all-tools"),):
            group(data, old)["id"] = new
            for a in data["areas"]:
                if a.get("group") == old:
                    a["group"] = new
            for r in data["rules"]:
                if r["ext"].get("group") == old:
                    r["ext"]["group"] = new
        self.assertIsNone(errors_of(data))

    def test_structural_mistakes_name_their_field(self):
        cases = {
            "groups": (lambda d: d.update(groups="not a list"), "groups"),
            "groups[0].id": (lambda d: d["groups"][0].update(id=""), "groups[0].id"),
            "duplicate group": (lambda d: d["groups"].append(copy.deepcopy(d["groups"][0])), "groups[4].id"),
            "groups[0].areas": (lambda d: d["groups"][0].update(areas="PROC"), "groups[0].areas"),
            "duplicate area": (lambda d: d["areas"].append(copy.deepcopy(d["areas"][0])), "areas[13].id"),
            "area without id": (lambda d: d["areas"].append({"title": "x"}), "areas[13]"),
        }
        for name, (mutate, field) in cases.items():
            with self.subTest(case=name):
                data = copy.deepcopy(self.data)
                mutate(data)
                errors = errors_of(data)
                self.assertIsNotNone(errors)
                self.assertIn(field, [p for p, _ in errors], errors)

    def test_a_catalogue_without_groups_is_valid_and_has_no_groups(self):
        data = copy.deepcopy(self.data)
        del data["groups"]
        cat = parse(data)
        self.assertNotIn("groups", cat.extra)
        self.assertEqual(len(cat.rules), 149)

    def test_the_older_snapshots_without_groups_still_import(self):
        for fixture in (CATALOGUE_OLD_FIXTURE, CATALOGUE_WHYHOW_FIXTURE):
            with self.subTest(fixture=fixture.name):
                self.assertEqual(len(parse(index(fixture)).rules), 149)


class OverHttpTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def listing(self, path="/api/catalogue"):
        r = self.w.client.get(path, headers=self.w.H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_listing_carries_groups_areas_and_the_group_of_every_rule(self):
        out = self.listing()
        self.assertEqual({g["id"]: g["areas"] for g in out["groups"]}, GROUP_AREAS)
        self.assertEqual([g["title"] for g in out["groups"]], [g["title"] for g in index()["groups"]])
        self.assertEqual({a["id"]: (a["rule_count"], a["group"]) for a in out["areas"]},
                         {a: (n, next(g for g, ar in GROUP_AREAS.items() if a in ar)) for a, n in AREA_RULES.items()})
        self.assertTrue(all(a["title"] and a["file"].startswith("rules/") for a in out["areas"]))
        by_id = {r["id"]: r for r in out["rules"]}
        self.assertEqual((by_id["TEST-004"]["group"], by_id["TEST-004"]["area"]), ("quality", "TEST"))
        self.assertEqual(by_id["ARCH-027"]["group"], "architecture")
        self.assertEqual(by_id["SEC-008"]["group"], "security-tools")
        counts = {}
        for r in out["rules"]:
            counts[r["group"]] = counts.get(r["group"], 0) + 1
        self.assertEqual(counts, GROUP_RULES)

    def test_the_rule_count_of_an_area_is_what_the_rules_say(self):
        out = self.listing()
        per_area = {}
        for r in out["rules"]:
            per_area[r["area"]] = per_area.get(r["area"], 0) + 1
        self.assertEqual({a["id"]: a["rule_count"] for a in out["areas"]}, per_area)

    def test_a_version_listing_has_them_too(self):
        out = self.listing(f"/api/catalogue/versions/{self.w.version}")
        self.assertEqual({g["id"] for g in out["groups"]}, set(GROUP_AREAS))
        self.assertEqual(len(out["areas"]), 13)

    def test_catalogue_info_of_mcp_has_groups_and_areas(self):
        out = mcp_call(self.w.client, "catalogue_info", {})
        self.assertEqual({g["id"]: g["areas"] for g in out["groups"]}, GROUP_AREAS)
        self.assertEqual({a["id"] for a in out["areas"]}, set(AREA_RULES))
        self.assertIn("versions", out)
        self.assertIn("kinds", out)

    def test_the_rule_card_names_its_group(self):
        card = self.w.client.get("/api/catalogue/rules/ARCH-027", headers=self.w.H).json()
        self.assertEqual(card["group"], "architecture")

    def test_a_catalogue_that_breaks_the_groups_is_refused_with_the_field_and_nothing_is_stored(self):
        data = index()
        group(data, "process")["areas"].append("TEST")
        sha = self.w.env.catalogue_repo.commit({"rules/index.yaml": yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}, "bad groups")
        r = self.w.client.post("/api/catalogue/import", headers=self.w.H, json={"sha": sha, "dirty": False})
        self.assertEqual(r.status_code, 422, r.text)
        errs = r.json()["errors"]
        self.assertTrue(any(e["path"].startswith("groups[") and "TEST" in e["message"] for e in errs), errs)
        self.assertEqual(len(self.listing()["versions"]), 1, "the last good version stays the only one")

    def test_an_area_in_no_group_is_refused_over_http(self):
        data = index()
        group(data, "security-tools")["areas"].remove("TOOL")
        sha = self.w.env.catalogue_repo.commit({"rules/index.yaml": yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}, "orphan")
        r = self.w.client.post("/api/catalogue/import", headers=self.w.H, json={"sha": sha, "dirty": False})
        self.assertEqual(r.status_code, 422)
        self.assertTrue(any(e["path"] == "areas" and "TOOL" in e["message"] for e in r.json()["errors"]))


class WithoutGroupsTest(unittest.TestCase):
    """A catalogue that has no groups: the page shows one tab and reads the areas off the rules."""

    def setUp(self):
        self.env = Env(with_catalogue_repo=False)
        self.addCleanup(self.env.close)
        self.repo = Repo(self.env.catalogue_dir, "main")
        files = read_tree(CATALOGUE_OLD_FIXTURE)
        self.repo.commit(files, "catalogue without groups")
        self.env.catalogue_repo = self.repo
        self.env.project_repo("sample")
        self.client = self.env.start()
        self.env.import_catalogue()

    def test_the_listing_has_no_groups_and_the_rules_still_say_their_area(self):
        out = self.client.get("/api/catalogue", headers=Env.H).json()
        self.assertEqual(out["groups"], [])
        self.assertEqual(len(out["rules"]), 149)
        self.assertTrue(all(r["area"] for r in out["rules"]))
        self.assertTrue(all(r["group"] is None for r in out["rules"]))

    def test_catalogue_info_has_empty_groups(self):
        out = mcp_call(self.client, "catalogue_info", {})
        self.assertEqual(out["groups"], [])


if __name__ == "__main__":
    unittest.main()
