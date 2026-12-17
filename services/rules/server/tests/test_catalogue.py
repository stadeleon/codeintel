"""Catalogue domain: parsing, validation, hashing, version diff (PLAN Task 4, DESIGN 3.1, 12 A1).

Expectations are taken from the REAL index of dev-rules at 1bf2b6f (``testdata/catalogue/1bf2b6f``) and were counted
independently of the implementation with a throw-away script over ``rules/index.yaml``.

Interface under test (``domain.catalogue``):
    parse_catalogue(data: dict, doc_exists: Callable[[str], bool]) -> (Catalogue, warnings)
    CatalogueError.errors: list[(path, message)]            (all problems at once, not the first only)
    rule_hash(rule) -> sha256 hex of the canonical JSON of the rule;  Rule.hash == rule_hash(rule)
    diff(old, new) -> {added, removed, severity_changed, level_changed, changed}   (collections of rule ids)
Collections of profiles / approaches / facets / dimensions / rules may be tuples or dicts keyed by id: the tests read
them through ``ids()`` / ``by_id()``.
"""
import copy
import unittest
from collections import Counter
from pathlib import Path

import yaml

from domain.catalogue import CatalogueError, diff, parse_catalogue, rule_hash
from support import CATALOGUE_FIXTURE

LEVELS = ("baseline", "standard", "strict")
SEV_RANK = {"note": 0, "warning": 1, "critical": 2}


def load_index():
    return yaml.safe_load((CATALOGUE_FIXTURE / "rules" / "index.yaml").read_text(encoding="utf-8"))


def doc_exists(ref: str) -> bool:
    return (CATALOGUE_FIXTURE / ref.split("#")[0]).is_file()


def items(coll):
    return list(coll.values()) if isinstance(coll, dict) else list(coll)


def ids(coll):
    return list(coll) if isinstance(coll, dict) else [x.id for x in coll]


def by_id(coll):
    return coll if isinstance(coll, dict) else {x.id: x for x in coll}


def rule_index(data, rule_id):
    return next(i for i, r in enumerate(data["rules"]) if r["id"] == rule_id)


def parse(data):
    return parse_catalogue(data, doc_exists)


def error_paths(data):
    try:
        parse(data)
    except CatalogueError as e:
        return [p for p, _ in e.errors]
    return None


class RealIndexTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = load_index()
        cls.cat, cls.warnings = parse(cls.data)
        cls.rules = items(cls.cat.rules)

    def test_counts_and_levels(self):
        self.assertEqual(len(self.rules), 149)
        self.assertEqual(self.cat.schema, 1)
        self.assertEqual(list(self.cat.levels), ["baseline", "standard", "strict"])
        self.assertEqual(Counter(r.level for r in self.rules), {"baseline": 47, "standard": 80, "strict": 22})

    def test_no_warnings_on_the_real_catalogue(self):
        self.assertEqual(list(self.warnings), [])

    def test_profiles_and_extends(self):
        self.assertEqual(ids(self.cat.profiles), ["none", "monolith", "modular-monolith", "microservices-ready"])
        p = by_id(self.cat.profiles)
        self.assertEqual(p["microservices-ready"].extends, "modular-monolith")
        for other in ("none", "monolith", "modular-monolith"):
            self.assertFalse(p[other].extends)

    def test_approaches_carry_layers_and_markers(self):
        a = by_id(self.cat.approaches)
        self.assertEqual(sorted(a), ["ddd", "event-driven", "hexagonal", "layered"])
        self.assertIn("adapters/driven", a["hexagonal"].layers)
        self.assertEqual(sorted(a["layered"].layers), ["application", "domain", "infrastructure", "presentation"])
        self.assertTrue(a["hexagonal"].markers)
        self.assertTrue(a["layered"].markers)

    def test_process_dimension(self):
        dims = by_id(self.cat.dimensions)
        self.assertIn("process", dims)
        self.assertEqual(dims["process"].semantics, "any-of")
        self.assertEqual(sorted(ids(dims["process"].values)),
                         ["agent-team", "human-team", "solo-agent", "spec-driven"])

    def test_facets(self):
        self.assertEqual(len(ids(self.cat.facets)), 14)
        self.assertIn("persistent-data", ids(self.cat.facets))
        self.assertIn("web-bundle", ids(self.cat.facets))

    def test_only_sec008_is_optional(self):
        self.assertEqual([r.id for r in self.rules if r.optional], ["SEC-008"])

    def test_check_kind_distribution(self):
        kinds = Counter(k for r in self.rules for k in r.check_kinds)
        self.assertEqual(dict(kinds), {"arch-test": 25, "build-graph": 3, "db-test": 2, "hook": 10, "lint": 5,
                                       "manual": 23, "measurement": 6, "review": 86, "script": 11, "test": 26})

    def test_check_kind_sets(self):
        sets = Counter(frozenset(r.check_kinds) for r in self.rules)
        expected = {
            ("review",): 55, ("manual",): 20, ("arch-test",): 17, ("review", "test"): 12, ("test",): 6,
            ("review", "script"): 5, ("arch-test", "review"): 4, ("hook", "review"): 4, ("hook",): 3,
            ("arch-test", "build-graph"): 2, ("hook", "manual"): 2, ("lint", "review"): 2, ("measurement",): 2,
            ("measurement", "test"): 2, ("arch-test", "db-test"): 1, ("arch-test", "lint"): 1,
            ("build-graph", "test"): 1, ("db-test", "test"): 1, ("hook", "script", "test"): 1,
            ("lint", "script"): 1, ("lint", "test"): 1, ("manual", "review"): 1, ("measurement", "review"): 1,
            ("measurement", "review", "script"): 1, ("review", "script", "test"): 1, ("script",): 1,
            ("script", "test"): 1,
        }
        self.assertEqual({tuple(sorted(k)): v for k, v in sets.items()}, expected)
        human_only = sum(1 for r in self.rules if set(r.check_kinds) <= {"review", "manual"})
        self.assertEqual(human_only, 76)

    def test_severity_is_a_per_level_map_that_never_decreases(self):
        for r in self.rules:
            keys = [lv for lv in LEVELS if lv in r.severity]
            self.assertEqual(keys, list(LEVELS[LEVELS.index(r.level):]), r.id)
            ranks = [SEV_RANK[r.severity[lv]] for lv in keys]
            self.assertEqual(ranks, sorted(ranks), r.id)

    def test_severity_distribution_by_level(self):
        for level, expected in (("baseline", {"critical": 4, "note": 5, "warning": 38}),
                                ("standard", {"critical": 27, "note": 11, "warning": 89}),
                                ("strict", {"critical": 76, "note": 11, "warning": 62})):
            got = Counter(r.severity[level] for r in self.rules if LEVELS.index(r.level) <= LEVELS.index(level))
            self.assertEqual(dict(got), expected, level)

    def test_a_rule_keeps_ext_fields_as_they_are(self):
        r = by_id(self.cat.rules)["DOC-001"] if isinstance(self.cat.rules, dict) else next(
            x for x in self.rules if x.id == "DOC-001")
        self.assertEqual(r.ext["area"], "DOC")
        self.assertIn("таблицю джерел правди", r.ext["statement"].lower())
        self.assertEqual(r.doc, "rules/01-DOC.md#DOC-001")

    def test_rule_dimensions_and_facets_are_read_from_ext(self):
        r = next(x for x in self.rules if x.id == "PROC-001")
        self.assertEqual(tuple(r.dims["process"]), ("spec-driven",))
        s = next(x for x in self.rules if x.id == "SEC-008")
        self.assertEqual(tuple(s.facets), ("ml-models",))

    def test_catalogue_extra_keeps_areas_and_rule_count(self):
        extra = self.cat.extra
        self.assertEqual(extra["rule_count"], 149)
        self.assertEqual(len(extra["areas"]), 13)


class HashTest(unittest.TestCase):
    def setUp(self):
        self.data = load_index()

    def hashes(self, data):
        cat, _ = parse(data)
        return {r.id: r.hash for r in items(cat.rules)}

    def test_hash_is_sha256_hex_and_equals_rule_hash(self):
        cat, _ = parse(self.data)
        for r in items(cat.rules)[:20]:
            self.assertRegex(r.hash, r"^[0-9a-f]{64}$")
            self.assertEqual(r.hash, rule_hash(r))

    def test_hash_is_stable_across_parses_and_key_order(self):
        reordered = copy.deepcopy(self.data)
        reordered["rules"] = [dict(reversed(list(r.items()))) for r in reordered["rules"]]
        self.assertEqual(self.hashes(self.data), self.hashes(reordered))

    def test_hash_changes_with_severity_and_text_but_only_for_that_rule(self):
        base = self.hashes(self.data)
        d = copy.deepcopy(self.data)
        i = rule_index(d, "TEST-012")
        d["rules"][i]["ext"]["statement"] += " (edited)"
        changed = self.hashes(d)
        self.assertNotEqual(base["TEST-012"], changed["TEST-012"])
        self.assertEqual({k for k in base if base[k] != changed[k]}, {"TEST-012"})
        d2 = copy.deepcopy(self.data)
        j = rule_index(d2, "DOC-001")
        d2["rules"][j]["severity"]["strict"] = "critical"
        self.assertNotEqual(base["DOC-001"], self.hashes(d2)["DOC-001"])


class ScalarSeverityTest(unittest.TestCase):
    def test_scalar_severity_is_expanded_from_the_rule_level(self):
        d = load_index()
        i = rule_index(d, "TEST-012")  # level standard
        d["rules"][i]["severity"] = "warning"
        cat, _ = parse(d)
        r = next(x for x in items(cat.rules) if x.id == "TEST-012")
        self.assertEqual(dict(r.severity), {"standard": "warning", "strict": "warning"})
        j = rule_index(d, "DOC-001")  # level baseline
        d["rules"][j]["severity"] = "critical"
        cat, _ = parse(d)
        r = next(x for x in items(cat.rules) if x.id == "DOC-001")
        self.assertEqual(dict(r.severity), {"baseline": "critical", "standard": "critical", "strict": "critical"})


class ValidationTest(unittest.TestCase):
    """One broken variant per validation rule; each names the offending field path."""

    def setUp(self):
        self.d = load_index()

    def assert_error(self, expected_prefix, data=None):
        paths = error_paths(self.d if data is None else data)
        self.assertIsNotNone(paths, "invalid catalogue was accepted")
        self.assertTrue(any(p == expected_prefix or p.startswith(expected_prefix) for p in paths),
                        f"expected a path starting with {expected_prefix!r}, got {paths}")

    def test_valid_variant_is_accepted(self):
        self.assertIsNone(error_paths(self.d))

    def test_duplicate_id(self):
        self.d["rules"][7]["id"] = self.d["rules"][5]["id"]
        self.assert_error("rules[7].id")

    def test_unknown_profile_in_rule(self):
        i = next(i for i, r in enumerate(self.d["rules"]) if r["profiles"])
        self.d["rules"][i]["profiles"] = ["no-such-profile"]
        self.assert_error(f"rules[{i}].profiles")

    def test_unknown_approach_in_rule(self):
        i = next(i for i, r in enumerate(self.d["rules"]) if r["approaches"])
        self.d["rules"][i]["approaches"] = ["no-such-approach"]
        self.assert_error(f"rules[{i}].approaches")

    def test_unknown_facet_in_rule(self):
        i = rule_index(self.d, "SEC-008")
        self.d["rules"][i]["ext"]["facets"] = ["no-such-facet"]
        self.assert_error(f"rules[{i}].ext.facets")

    def test_unknown_process_value_in_rule(self):
        i = rule_index(self.d, "PROC-001")
        self.d["rules"][i]["ext"]["process"] = ["no-such-process"]
        self.assert_error(f"rules[{i}].ext.process")

    def test_unknown_level_in_rule(self):
        self.d["rules"][3]["level"] = "paranoid"
        self.assert_error("rules[3].level")

    def test_extends_cycle(self):
        for p in self.d["profiles"]:
            if p["id"] == "modular-monolith":
                p["extends"] = "microservices-ready"
        self.assert_error("profiles[")

    def test_extends_unknown_profile(self):
        i = next(i for i, p in enumerate(self.d["profiles"]) if p["id"] == "monolith")
        self.d["profiles"][i]["extends"] = "ghost"
        self.assert_error(f"profiles[{i}].extends")

    def test_severity_key_below_rule_level(self):
        i = rule_index(self.d, "TEST-012")  # standard
        self.d["rules"][i]["severity"] = {"baseline": "warning", "standard": "warning", "strict": "warning"}
        self.assert_error(f"rules[{i}].severity.baseline")

    def test_severity_decreases_with_level(self):
        i = rule_index(self.d, "DOC-001")  # baseline
        self.d["rules"][i]["severity"] = {"baseline": "critical", "standard": "warning", "strict": "warning"}
        self.assert_error(f"rules[{i}].severity")

    def test_unknown_severity_value(self):
        i = rule_index(self.d, "DOC-001")
        self.d["rules"][i]["severity"] = {"baseline": "fatal", "standard": "fatal", "strict": "fatal"}
        self.assert_error(f"rules[{i}].severity")

    def test_optional_must_be_boolean(self):
        i = rule_index(self.d, "SEC-008")
        self.d["rules"][i]["ext"]["optional"] = "yes"
        self.assert_error(f"rules[{i}].ext.optional")

    def test_semantics_must_be_any_of_or_all_of(self):
        self.d["ext"]["process_semantics"] = "some-of"
        self.assert_error("ext.process_semantics")

    def test_facet_semantics_must_be_any_of_or_all_of(self):
        self.d["ext"]["facet_semantics"] = "some-of"
        self.assert_error("ext.facet_semantics")

    def test_missing_doc_file(self):
        i = rule_index(self.d, "DOC-001")
        self.d["rules"][i]["doc"] = "rules/99-NOPE.md#DOC-001"
        self.assert_error(f"rules[{i}].doc")

    def test_missing_remediation_file(self):
        i = rule_index(self.d, "DOC-001")
        self.d["rules"][i]["remediation"] = "rules/99-NOPE.md#DOC-001"
        self.assert_error(f"rules[{i}].remediation")

    def test_unknown_top_level_key(self):
        self.d["bogus"] = 1
        self.assert_error("bogus")

    def test_schema_version(self):
        self.d["schema"] = 2
        self.assert_error("schema")

    def test_rule_count_must_match(self):
        self.d["rule_count"] = 150
        self.assert_error("rule_count")

    def test_levels_must_be_the_known_ordered_list(self):
        self.d["levels"] = ["standard", "baseline", "strict"]
        self.assert_error("levels")

    def test_all_problems_are_reported_at_once(self):
        self.d["schema"] = 2
        self.d["bogus"] = 1
        i = rule_index(self.d, "SEC-008")
        self.d["rules"][i]["ext"]["optional"] = "yes"
        paths = error_paths(self.d)
        self.assertGreaterEqual(len(paths), 3, paths)

    def test_error_carries_a_message(self):
        self.d["schema"] = 2
        with self.assertRaises(CatalogueError) as cm:
            parse(self.d)
        self.assertTrue(all(isinstance(m, str) and m for _, m in cm.exception.errors))

    def test_unknown_check_kind_is_a_warning_not_an_error(self):
        i = rule_index(self.d, "DOC-001")
        self.d["rules"][i]["check"]["kinds"] = ["review", "telepathy"]
        cat, warnings = parse(self.d)
        self.assertEqual(len(items(cat.rules)), 149)
        self.assertTrue(any("telepathy" in str(w) and f"rules[{i}]" in str(w) for w in warnings), warnings)

    def test_old_scalar_severity_form_is_allowed(self):
        i = rule_index(self.d, "DOC-001")
        self.d["rules"][i]["severity"] = "warning"
        self.assertIsNone(error_paths(self.d))


class DiffTest(unittest.TestCase):
    def setUp(self):
        self.old_data = load_index()
        self.old, _ = parse(self.old_data)

    def new_catalogue(self, mutate):
        d = copy.deepcopy(self.old_data)
        mutate(d)
        d["rule_count"] = len(d["rules"])
        cat, _ = parse(d)
        return cat

    def test_identical_versions_have_an_empty_diff(self):
        out = diff(self.old, self.old)
        for key in ("added", "removed", "severity_changed", "level_changed", "changed"):
            self.assertEqual(set(out[key]), set(), key)

    def test_added_and_removed(self):
        def mutate(d):
            clone = copy.deepcopy(d["rules"][rule_index(d, "DOC-002")])
            clone["id"] = "DOC-900"
            d["rules"].append(clone)
            del d["rules"][rule_index(d, "DOC-003")]
        out = diff(self.old, self.new_catalogue(mutate))
        self.assertEqual(set(out["added"]), {"DOC-900"})
        self.assertEqual(set(out["removed"]), {"DOC-003"})
        self.assertEqual(set(out["severity_changed"]) | set(out["level_changed"]) | set(out["changed"]), set())

    def test_severity_changed(self):
        def mutate(d):
            d["rules"][rule_index(d, "TEST-012")]["severity"] = {"standard": "critical", "strict": "critical"}
        out = diff(self.old, self.new_catalogue(mutate))
        self.assertEqual(set(out["severity_changed"]), {"TEST-012"})
        self.assertEqual(set(out["added"]) | set(out["removed"]), set())

    def test_level_changed(self):
        def mutate(d):
            r = d["rules"][rule_index(d, "DOC-001")]
            r["level"] = "standard"
            del r["severity"]["baseline"]
        out = diff(self.old, self.new_catalogue(mutate))
        self.assertIn("DOC-001", set(out["level_changed"]))
        self.assertEqual(set(out["added"]) | set(out["removed"]), set())

    def test_changed_text_only(self):
        def mutate(d):
            d["rules"][rule_index(d, "DOC-004")]["title"] = "A new title"
        out = diff(self.old, self.new_catalogue(mutate))
        self.assertEqual(set(out["changed"]), {"DOC-004"})
        self.assertEqual(set(out["severity_changed"]) | set(out["level_changed"]), set())

    def test_diff_is_pure(self):
        hashes_before = {r.id: r.hash for r in items(self.old.rules)}
        diff(self.old, self.old)
        self.assertEqual({r.id: r.hash for r in items(self.old.rules)}, hashes_before)


if __name__ == "__main__":
    unittest.main()
