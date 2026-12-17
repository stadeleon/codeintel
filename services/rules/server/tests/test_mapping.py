"""Project mapping file: check -> rule (PLAN Task 9, DESIGN 4.2).

Interface:
    domain.mapping.parse_mapping(data: dict, expected_project: str) -> Mapping       (ValueError names the field)
    domain.mapping.match(mapping, suite, name) -> list[rule_id]      unique, in order of the patterns in the file
    domain.mapping.stale_patterns(mapping, suite, seen_names) -> list[pattern]   patterns that matched no seen name
    domain.mapping.unknown_rules(mapping, known_rule_ids) -> list[str]           ids absent from the pinned catalogue
                                                                                 (a warning for project_show, not an error)
    domain.mapping.mapping_hash(mapping) -> sha256 hex of the canonical content (key order does not matter)
    adapters.driven.mappings_yaml.MappingsYaml(mappings_dir).load(key) -> Mapping   (no file -> an empty Mapping)

Mapping: ``.project``, ``.suites[name]`` with ``.tool .format .map .unmapped .kind``, ``.applies_to``.

Pattern language (DESIGN 4.2): a *glob* where only ``*`` (any text) and ``?`` (one character) are special and every
other character is literal -- pytest ids contain brackets and parentheses; or ``/regex/``.  Matching is case-sensitive
and always against the whole name.
"""
import tempfile
import unittest
from pathlib import Path

import yaml

from adapters.driven.mappings_yaml import MappingsYaml
from domain.mapping import mapping_hash, match, parse_mapping, stale_patterns, unknown_rules

BASE = {
    "project": "sample",
    "suites": {
        "web-architecture": {
            "tool": "vitest", "format": "junit", "unmapped": "note",
            "map": {
                "Architecture (ADR-0002, ADR-0010) > rule 1: *": ["ARCH-005"],
                "* > rule 4: another context only through its public*": ["ARCH-008", "ARCH-009"],
                "build graph > overlay": ["ARCH-020"],
            },
        },
        "server-architecture": {
            "tool": "pytest", "format": "junit",
            "map": {
                "test_context_graph_is_acyclic": ["ARCH-010"],
                "test_rule[*]": ["ARCH-011"],
                "/^test_regex_[a-z]+$/": ["ARCH-012"],
                "test_*": ["ARCH-099"],
            },
        },
        "server-pg-boundary": {"tool": "pytest", "format": "junit", "kind": "db-test",
                               "map": {"test_pg_boundary*": ["TEST-009"]}, "unmapped": "error"},
        "helper-boundary": {"tool": "go-test", "format": "go-test-json", "map": {}, "unmapped": "ignore"},
    },
    "applies_to": {"ARCH-005": ["web/src/contexts/*/domain/**"]},
}


def mapping(**over):
    import copy

    d = copy.deepcopy(BASE)
    d.update(over)
    return parse_mapping(d, "sample")


class MatchTest(unittest.TestCase):
    def setUp(self):
        self.m = mapping()

    def test_glob_star_matches_the_rest_of_the_name(self):
        self.assertEqual(match(self.m, "web-architecture", "Architecture (ADR-0002, ADR-0010) > rule 1: layers"),
                         ["ARCH-005"])
        self.assertEqual(match(self.m, "web-architecture", "Architecture (ADR-0002, ADR-0010) > rule 1: "),
                         ["ARCH-005"])

    def test_glob_star_at_the_start(self):
        self.assertEqual(match(self.m, "web-architecture",
                               "Architecture > rule 4: another context only through its public API"),
                         ["ARCH-008", "ARCH-009"])

    def test_one_test_can_map_to_several_rules(self):
        got = match(self.m, "web-architecture", "X > rule 4: another context only through its public")
        self.assertEqual(got, ["ARCH-008", "ARCH-009"])

    def test_a_pattern_without_wildcards_is_an_exact_match(self):
        self.assertEqual(match(self.m, "web-architecture", "build graph > overlay"), ["ARCH-020"])
        self.assertEqual(match(self.m, "web-architecture", "build graph > overlay 2"), [])
        self.assertEqual(match(self.m, "web-architecture", "prefix build graph > overlay"), [])

    def test_brackets_and_parentheses_are_literal_in_a_glob(self):
        self.assertEqual(match(self.m, "server-architecture", "test_rule[a-b]"), ["ARCH-011", "ARCH-099"])
        self.assertEqual(match(self.m, "server-architecture", "test_rule[]"), ["ARCH-011", "ARCH-099"])
        self.assertEqual(match(self.m, "server-architecture", "test_ruleX"), ["ARCH-099"])

    def test_question_mark_is_one_character(self):
        m = mapping(suites={"s": {"tool": "t", "format": "junit", "map": {"test_?": ["X-1"]}}})
        self.assertEqual(match(m, "s", "test_a"), ["X-1"])
        self.assertEqual(match(m, "s", "test_ab"), [])
        self.assertEqual(match(m, "s", "test_"), [])

    def test_regex_between_slashes(self):
        self.assertEqual(match(self.m, "server-architecture", "test_regex_abc"), ["ARCH-012", "ARCH-099"])
        self.assertEqual(match(self.m, "server-architecture", "test_regex_ABC"), ["ARCH-099"])

    def test_matching_is_case_sensitive(self):
        self.assertEqual(match(self.m, "server-architecture", "TEST_CONTEXT_GRAPH_IS_ACYCLIC"), [])

    def test_several_patterns_give_a_union_in_file_order_without_duplicates(self):
        got = match(self.m, "server-architecture", "test_context_graph_is_acyclic")
        self.assertEqual(got, ["ARCH-010", "ARCH-099"])
        m = mapping(suites={"s": {"tool": "t", "format": "junit",
                                  "map": {"a*": ["R-1", "R-2"], "*b": ["R-2", "R-3"]}}})
        self.assertEqual(match(m, "s", "ab"), ["R-1", "R-2", "R-3"])

    def test_no_match_gives_an_empty_list(self):
        self.assertEqual(match(self.m, "web-architecture", "something unrelated"), [])
        self.assertEqual(match(self.m, "helper-boundary", "TestAnything"), [])

    def test_unknown_suite_is_an_error_not_an_empty_list(self):
        with self.assertRaises((KeyError, ValueError)):
            match(self.m, "no-such-suite", "x")

    def test_a_name_with_regex_metacharacters_does_not_break_a_glob(self):
        m = mapping(suites={"s": {"tool": "t", "format": "junit", "map": {"a.b+c(d)*": ["R-1"]}}})
        self.assertEqual(match(m, "s", "a.b+c(d)xyz"), ["R-1"])
        self.assertEqual(match(m, "s", "aXb+c(d)xyz"), [])


class StaleTest(unittest.TestCase):
    def setUp(self):
        self.m = mapping()

    def test_a_pattern_that_found_no_test_is_stale(self):
        seen = ["Architecture (ADR-0002, ADR-0010) > rule 1: a", "build graph > overlay"]
        self.assertEqual(stale_patterns(self.m, "web-architecture", seen),
                         ["* > rule 4: another context only through its public*"])

    def test_no_stale_patterns_when_every_pattern_matched(self):
        seen = ["Architecture (ADR-0002, ADR-0010) > rule 1: a", "z > rule 4: another context only through its public",
                "build graph > overlay"]
        self.assertEqual(stale_patterns(self.m, "web-architecture", seen), [])

    def test_with_no_seen_names_every_pattern_is_stale(self):
        self.assertEqual(len(stale_patterns(self.m, "web-architecture", [])), 3)

    def test_a_suite_without_patterns_has_nothing_stale(self):
        self.assertEqual(stale_patterns(self.m, "helper-boundary", ["TestX"]), [])

    def test_regex_patterns_are_checked_too(self):
        self.assertEqual(stale_patterns(self.m, "server-architecture",
                                        ["test_context_graph_is_acyclic", "test_rule[x]"]), ["/^test_regex_[a-z]+$/"])


class UnmappedPolicyAndKindTest(unittest.TestCase):
    def test_unmapped_policy_is_read_and_defaults_to_note(self):
        m = mapping()
        self.assertEqual(m.suites["web-architecture"].unmapped, "note")
        self.assertEqual(m.suites["server-architecture"].unmapped, "note")
        self.assertEqual(m.suites["server-pg-boundary"].unmapped, "error")
        self.assertEqual(m.suites["helper-boundary"].unmapped, "ignore")

    def test_kind_db_test_marks_a_suite_on_a_real_database(self):
        m = mapping()
        self.assertEqual(m.suites["server-pg-boundary"].kind, "db-test")
        self.assertIsNone(m.suites["web-architecture"].kind)

    def test_tool_and_format_are_kept(self):
        s = mapping().suites["helper-boundary"]
        self.assertEqual((s.tool, s.format), ("go-test", "go-test-json"))

    def test_applies_to_is_kept(self):
        self.assertEqual(list(mapping().applies_to["ARCH-005"]), ["web/src/contexts/*/domain/**"])


class ValidationTest(unittest.TestCase):
    def bad(self, expect_in_message, **over):
        import copy

        d = copy.deepcopy(BASE)
        d.update(over)
        with self.assertRaises(ValueError) as cm:
            parse_mapping(d, "sample")
        self.assertIn(expect_in_message, str(cm.exception))

    def test_project_must_match_the_file_name(self):
        with self.assertRaises(ValueError) as cm:
            parse_mapping(dict(BASE, project="demo"), "sample")
        self.assertIn("project", str(cm.exception))

    def test_project_is_required(self):
        d = {k: v for k, v in BASE.items() if k != "project"}
        with self.assertRaises(ValueError):
            parse_mapping(d, "sample")

    def test_unmapped_value_is_validated(self):
        self.bad("unmapped", suites={"s": {"tool": "t", "format": "junit", "map": {}, "unmapped": "shout"}})

    def test_format_is_validated(self):
        self.bad("format", suites={"s": {"tool": "t", "format": "csv", "map": {}}})

    def test_kind_is_validated(self):
        self.bad("kind", suites={"s": {"tool": "t", "format": "junit", "map": {}, "kind": "magic"}})

    def test_broken_regex_is_an_error_naming_the_pattern(self):
        self.bad("(", suites={"s": {"tool": "t", "format": "junit", "map": {"/(/": ["R-1"]}}})

    def test_rule_list_must_be_a_list_of_strings(self):
        self.bad("map", suites={"s": {"tool": "t", "format": "junit", "map": {"a": "R-1"}}})
        self.bad("map", suites={"s": {"tool": "t", "format": "junit", "map": {"a": [1]}}})

    def test_unknown_top_level_key_is_refused(self):
        self.bad("bogus", bogus=1)

    def test_a_suite_needs_tool_and_format(self):
        self.bad("suites", suites={"s": {"map": {}}})

    def test_an_error_names_the_suite(self):
        self.bad("web-x", suites={"web-x": {"tool": "t", "format": "nope", "map": {}}})


class UnknownRulesTest(unittest.TestCase):
    def test_unknown_rule_ids_are_reported_not_raised(self):
        m = mapping()
        known = {"ARCH-005", "ARCH-008", "ARCH-009", "ARCH-010", "ARCH-011", "ARCH-012", "TEST-009"}
        got = unknown_rules(m, known)
        self.assertEqual(set(got), {"ARCH-020", "ARCH-099"})

    def test_everything_known_gives_an_empty_list(self):
        m = mapping()
        ids = {r for s in m.suites.values() for rules in s.map.values() for r in rules} | set(m.applies_to)
        self.assertEqual(list(unknown_rules(m, ids)), [])

    def test_applies_to_rule_ids_are_checked_too(self):
        m = mapping(applies_to={"GHOST-1": ["x/**"]})
        self.assertIn("GHOST-1", unknown_rules(m, {"ARCH-005"}))


class HashTest(unittest.TestCase):
    def test_hash_is_stable_and_ignores_key_order(self):
        a = mapping()
        b = parse_mapping(dict(reversed(list(BASE.items()))), "sample")
        self.assertEqual(mapping_hash(a), mapping_hash(b))
        self.assertRegex(mapping_hash(a), r"^[0-9a-f]{64}$")

    def test_a_changed_pattern_rule_or_policy_changes_the_hash(self):
        import copy

        base = mapping_hash(mapping())
        variants = []
        d = copy.deepcopy(BASE)
        d["suites"]["web-architecture"]["map"]["build graph > overlay"] = ["ARCH-021"]
        variants.append(d)
        d = copy.deepcopy(BASE)
        d["suites"]["web-architecture"]["map"]["build graph > overlay 2"] = ["ARCH-020"]
        variants.append(d)
        d = copy.deepcopy(BASE)
        d["suites"]["web-architecture"]["unmapped"] = "error"
        variants.append(d)
        d = copy.deepcopy(BASE)
        d["applies_to"]["ARCH-005"] = ["server/**"]
        variants.append(d)
        hashes = {mapping_hash(parse_mapping(v, "sample")) for v in variants}
        self.assertEqual(len(hashes), 4)
        self.assertNotIn(base, hashes)


class FileLoadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, key, data):
        (self.dir / f"{key}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")

    def test_load_reads_the_file_of_the_project(self):
        self.write("sample", BASE)
        m = MappingsYaml(str(self.dir)).load("sample")
        self.assertEqual(m.project, "sample")
        self.assertEqual(match(m, "web-architecture", "build graph > overlay"), ["ARCH-020"])

    def test_a_project_without_a_file_has_an_empty_mapping(self):
        m = MappingsYaml(str(self.dir)).load("demo")
        self.assertEqual(m.project, "demo")
        self.assertEqual(dict(m.suites), {})

    def test_a_file_of_another_project_is_refused(self):
        self.write("demo", BASE)  # says project: sample
        with self.assertRaises(ValueError) as cm:
            MappingsYaml(str(self.dir)).load("demo")
        self.assertIn("project", str(cm.exception))

    def test_a_changed_file_changes_the_hash(self):
        self.write("sample", BASE)
        h1 = mapping_hash(MappingsYaml(str(self.dir)).load("sample"))
        import copy

        d = copy.deepcopy(BASE)
        d["suites"]["web-architecture"]["map"]["new pattern"] = ["ARCH-030"]
        self.write("sample", d)
        self.assertNotEqual(h1, mapping_hash(MappingsYaml(str(self.dir)).load("sample")))

    def test_broken_yaml_is_a_value_error(self):
        (self.dir / "sample.yaml").write_text("project: [unclosed", encoding="utf-8")
        with self.assertRaises(ValueError):
            MappingsYaml(str(self.dir)).load("sample")


if __name__ == "__main__":
    unittest.main()
