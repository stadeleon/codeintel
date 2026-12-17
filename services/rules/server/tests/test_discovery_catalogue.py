"""Contract of the discovery data in the catalogue (PLAN Task D2, DESIGN 13.3): ``ext.discovery``, markers of every kind.

Catalogue fixture: dev-rules 363c36b (150 rules).  The old 5a0d2d7 has no discovery data and must still import unchanged.
Every error is asserted by the path of the field it names; a marker kind the service does not know is a warning, not an
error.  No I/O beyond reading the fixture; no time.
"""
import copy
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from discovery_support import CAT_DISCOVERY, CAT_NO_DISCOVERY, catalogue_index, content_marker, doc_exists, parse_cat
from domain.catalogue import CatalogueError, parse_catalogue
from support import Repo, git


def parse(data):
    return parse_catalogue(data, doc_exists)


def error_paths(data):
    try:
        parse(data)
    except CatalogueError as exc:
        return [p for p, _ in exc.errors]
    raise AssertionError("the catalogue was accepted")


def kind(marker) -> str:
    return type(marker).__name__


def facet_index(data, facet_id):
    return next(i for i, f in enumerate(data["ext"]["facets"]) if f["id"] == facet_id)


class RealCatalogueTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat, cls.warnings = parse_cat()

    def test_the_catalogue_imports_with_150_rules_and_no_warnings(self):
        self.assertEqual(len(self.cat.rules), 150)
        self.assertEqual(self.warnings, [])

    def test_the_discovery_block_is_read(self):
        d = self.cat.discovery
        self.assertIsNotNone(d)
        self.assertEqual(len(d.checks), 4)
        self.assertEqual(len(d.levels), 3)
        self.assertEqual(d.language_share_min, 0.05)
        self.assertIn("docs/**", d.ignore)
        self.assertIn("**/tests/**", d.content_ignore)
        self.assertEqual([p["profile"] if isinstance(p, dict) else p.profile for p in d.profile_fallback], ["monolith", "none"])

    def test_the_eighteen_values_of_process_and_facets_carry_markers(self):
        process = next(d for d in self.cat.dimensions if d.id == "process")
        values = list(process.values) + list(self.cat.facets)
        self.assertEqual(len(values), 18)
        for v in values:
            with self.subTest(value=v.id):
                self.assertTrue(len(v.markers) >= 1)

    def test_discovery_data_is_not_a_selection_dimension(self):
        self.assertEqual([d.id for d in self.cat.dimensions], ["process"])

    def test_solo_agent_is_blocked_by_unless(self):
        process = next(d for d in self.cat.dimensions if d.id == "process")
        solo = next(v for v in process.values if v.id == "solo-agent")
        self.assertEqual(sorted(solo.unless), ["agent-team", "human-team"])

    def test_polyglot_overrides_the_semantics_to_all_of(self):
        polyglot = next(v for v in self.cat.facets if v.id == "polyglot")
        self.assertEqual(polyglot.markers_semantics, "all-of")
        self.assertEqual([kind(m) for m in polyglot.markers], ["LanguagesMin", "Any"])

    def test_every_marker_kind_is_parsed_into_its_class(self):
        seen = set()

        def walk(m):
            seen.add(kind(m))
            for sub in getattr(m, "markers", ()) or ():
                walk(sub)

        process = next(d for d in self.cat.dimensions if d.id == "process")
        for v in list(process.values) + list(self.cat.facets):
            for m in v.markers:
                walk(m)
        self.assertEqual(seen, {"Glob", "PathMin", "PathDistinct", "Dep", "Content", "LanguagesMin", "AuthorsMin", "Registry",
                                "Overlay", "Any"})

    def test_a_path_with_min_and_a_content_marker_keep_their_numbers(self):
        facet = next(v for v in self.cat.facets if v.id == "multi-tenant")
        self.assertEqual(kind(facet.markers[0]), "Content")
        self.assertEqual(facet.markers[0].min_files, 5)
        agents = next(v for d in self.cat.dimensions for v in d.values if v.id == "agent-team")
        self.assertEqual((kind(agents.markers[0]), agents.markers[0].min), ("PathMin", 2))

    def test_the_old_catalogue_without_discovery_data_imports_unchanged(self):
        cat, warnings = parse_cat(CAT_NO_DISCOVERY)
        self.assertIsNone(cat.discovery)
        self.assertEqual(len(cat.rules), 149)
        self.assertEqual(warnings, [])
        process = next(d for d in cat.dimensions if d.id == "process")
        self.assertTrue(all(len(v.markers) == 0 for v in process.values))


class ObjectMarkersInProfilesAndApproachesTest(unittest.TestCase):
    """The object grammar (``any``, ``all``, ``{path, min}``) is allowed in profiles and approaches, not only strings."""

    @classmethod
    def setUpClass(cls):
        cls.cat, _ = parse_cat()

    def profile(self, pid):
        return next(p for p in self.cat.profiles if p.id == pid)

    def approach(self, aid):
        return next(a for a in self.cat.approaches if a.id == aid)

    def test_layered_is_one_any_group_of_two_all_groups(self):
        (top,) = self.approach("layered").markers
        self.assertEqual(kind(top), "Any")
        self.assertEqual([kind(m) for m in top.items], ["All", "All"])
        routes_group = top.items[1]
        self.assertEqual(kind(routes_group.items[0]), "Any")  # routers/ or routes/
        self.assertEqual(len(routes_group.items[0].items), 2)

    def test_services_monorepo_is_any_of_five_counts_and_three_pairs(self):
        (top,) = self.profile("services-monorepo").markers
        self.assertEqual([kind(m) for m in top.items], ["PathMin"] * 5 + ["All"] * 3)
        self.assertTrue(all(m.min == 2 for m in top.items[:5]))

    def test_plain_string_markers_are_still_globs(self):
        self.assertEqual([kind(m) for m in self.profile("modular-monolith").markers], ["Glob"] * 3)
        self.assertEqual([kind(m) for m in self.approach("hexagonal").markers], ["Glob"] * 4)

    def test_empty_markers_stay_empty(self):
        self.assertEqual(self.profile("none").markers, ())
        self.assertEqual(self.profile("monolith").markers, ())

    def test_microservices_ready_still_extends_modular_monolith_and_services_monorepo_does_not(self):
        self.assertEqual(self.profile("microservices-ready").extends, "modular-monolith")
        self.assertIsNone(self.profile("services-monorepo").extends)

    def test_arch_030_applies_to_the_new_profile_only(self):
        rule = next(r for r in self.cat.rules if r.id == "ARCH-030")
        self.assertEqual(rule.profiles, ("services-monorepo",))


class SensitiveDataRegexTest(unittest.TestCase):
    """The second ``sensitive-data`` marker: msisdn and phone numbers in models count, a microphone does not.  The regex is read
    from the catalogue, then run by the real ``git grep -E`` (what the adapter runs) in a throw-away repository."""

    @classmethod
    def setUpClass(cls):
        cls.marker = content_marker("sensitive-data", 1)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.repo = Repo(Path(cls.tmp.name) / "r", "main")
        cls.sha = cls.repo.commit({
            "app/models/subscriber.py": "msisdn = Column(String)\n",
            "app/models/contact.py": "phone_number = Column(String)\n",
            "app/models/mic.py": "microphone = Column(String)\n",
            "app/models/sms.py": "class SMS: pass\n",
            "app/schemas/p.py": "phoneNumber: str\n",
            "app/other/helper.py": "msisdn = 1\n",
        })

    def grep(self, *, include=None):
        specs = [f":(glob){g}" for g in (include or self.marker["in"])]
        out = subprocess.run(["git", "-c", "safe.directory=*", f"--git-dir={self.repo.path}/.git", "grep", "-l", "-E", "-I", "-e",
                              self.marker["content"], self.sha, "--", *specs], capture_output=True, text=True)
        return sorted(line.split(":", 1)[1] for line in out.stdout.splitlines())

    def test_msisdn_and_phone_number_in_models_match(self):
        hits = self.grep()
        self.assertIn("app/models/subscriber.py", hits)
        self.assertIn("app/models/contact.py", hits)

    def test_microphone_does_not_match(self):
        self.assertNotIn("app/models/mic.py", self.grep())

    def test_a_file_outside_the_listed_directories_does_not_count(self):
        self.assertNotIn("app/other/helper.py", self.grep())

    def test_at_least_two_files_are_required(self):
        self.assertEqual(self.marker["min_files"], 2)

    def test_the_regex_compiles_for_python_too(self):
        rx = re.compile(self.marker["content"])
        self.assertTrue(rx.search("msisdn = 1") and rx.search("phone_number") and rx.search("SMS"))
        self.assertIsNone(rx.search("microphone"))


class ContractErrorsTest(unittest.TestCase):
    """Every broken field is named by its path (``ext.facets[3].markers[1].min`` style)."""

    def setUp(self):
        self.data = catalogue_index()

    def test_min_must_be_an_integer_of_at_least_one(self):
        i = facet_index(self.data, "i18n")
        self.data["ext"]["facets"][i]["markers"][1]["min"] = 0
        self.assertIn(f"ext.facets[{i}].markers[1].min", error_paths(self.data))

    def test_min_must_not_be_a_string(self):
        i = facet_index(self.data, "i18n")
        self.data["ext"]["facets"][i]["markers"][1]["min"] = "two"
        self.assertIn(f"ext.facets[{i}].markers[1].min", error_paths(self.data))

    def test_an_unknown_check_in_a_level_rule(self):
        self.data["ext"]["discovery"]["levels"][0]["all"][0]["check"] = "no-such-check"
        self.assertIn("ext.discovery.levels[0].all[0].check", error_paths(self.data))

    def test_an_unknown_profile_in_profile_fallback(self):
        self.data["ext"]["discovery"]["profile_fallback"][0]["profile"] = "no-such-profile"
        self.assertIn("ext.discovery.profile_fallback[0].profile", error_paths(self.data))

    def test_an_unknown_process_value_in_unless(self):
        i = next(i for i, v in enumerate(self.data["ext"]["process"]) if v["id"] == "solo-agent")
        self.data["ext"]["process"][i]["unless"] = ["no-such-team"]
        self.assertTrue(any(p.startswith(f"ext.process[{i}].unless") for p in error_paths(self.data)))

    def test_a_content_regex_that_does_not_compile(self):
        i = facet_index(self.data, "multi-tenant")
        self.data["ext"]["facets"][i]["markers"][0]["content"] = "(unclosed"
        self.assertIn(f"ext.facets[{i}].markers[0].content", error_paths(self.data))

    def test_an_unknown_level_in_the_rules(self):
        self.data["ext"]["discovery"]["levels"][0]["level"] = "paranoid"
        self.assertTrue(any(p.startswith("ext.discovery.levels[0]") for p in error_paths(self.data)))

    def test_several_problems_are_reported_at_once(self):
        i = facet_index(self.data, "i18n")
        self.data["ext"]["facets"][i]["markers"][1]["min"] = 0
        self.data["ext"]["discovery"]["profile_fallback"][0]["profile"] = "no-such-profile"
        paths = error_paths(self.data)
        self.assertIn(f"ext.facets[{i}].markers[1].min", paths)
        self.assertIn("ext.discovery.profile_fallback[0].profile", paths)


class UnknownMarkerKindTest(unittest.TestCase):
    def test_an_unknown_kind_is_a_warning_and_the_import_succeeds(self):
        data = catalogue_index()
        i = facet_index(data, "ui")
        data["ext"]["facets"][i]["markers"].append({"telepathy": "yes"})
        cat, warnings = parse(data)
        self.assertEqual(len(cat.rules), 150)
        idx = len(data["ext"]["facets"][i]["markers"]) - 1
        self.assertTrue(any(f"ext.facets[{i}].markers[{idx}]" in w for w in warnings), warnings)

    def test_the_unknown_marker_is_kept_as_one_that_never_fires(self):
        data = catalogue_index()
        i = facet_index(data, "ui")
        data["ext"]["facets"][i]["markers"] = [{"telepathy": "yes"}]
        cat, _ = parse(data)
        ui = next(v for v in cat.facets if v.id == "ui")
        self.assertEqual(len(ui.markers), 1)
        from discovery_support import facts_json, propose

        result = propose(facts_json(["web/src/a.tsx"]))  # real catalogue: `ui` fires by `**/*.tsx`
        self.assertIn("ui", result.proposal["facets"])
        from domain.discovery.propose import propose as run
        from discovery_support import facts_of

        self.assertNotIn("ui", run(facts_of(facts_json(["web/src/a.tsx"])), cat).proposal["facets"])


if __name__ == "__main__":
    unittest.main()
