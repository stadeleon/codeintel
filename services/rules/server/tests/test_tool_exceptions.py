"""Exceptions of the guards' own files and ``path_prefix`` (PLAN 2B, Tasks B1-B2, DESIGN 15.5).

A dependency-cruiser baseline (JSON) and the ``ignore_imports`` of an import-linter config are files of the overlay git (mounted
read-only as ``RULES_GUARDS_DIR``). A finding the baseline lists is stored WITH the reason and is in no severity total (its own
counter ``excepted``); an empty baseline excepts nothing; a file that is missing or disagrees with the tool's own counters is a
visible ``mapping.stale`` finding, never silence. An exception is NOT an owner override: ``overrides`` and ``set_by`` stay.
Real fixture of the guard: ``testdata/guards/importlinter.ini`` (the config of Demo's import-linter, 12.11.2026).
"""
import copy
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from adapters.driven.tool_exceptions_files import GuardFiles
from domain.mapping import _canonical, mapping_hash, parse_mapping
from domain.tool_exceptions import ToolExceptionSet, is_excepted, reconcile_ignored
from ports.runs import ToolExceptionsUnavailable
from support import TESTDATA, mcp_tools
from world import MAPPING, World, selection

REPORTS = TESTDATA / "reports" / "demo"
INI = (TESTDATA / "guards" / "importlinter.ini").read_text(encoding="utf-8")
BASELINE_SRC = "guards/ts/known-violations-frontend.json"
INI_SRC = "guards/py/importlinter.ini"
REASON = "відомий виняток 12.11.2026"
VIOLATION = {"type": "dependency", "from": "src/lib/zz_viol.ts", "to": "src/components/ui/alert-dialog.tsx",
             "rule": {"name": "lib-not-ui", "severity": "error"}}


def entry(**over):
    out = copy.deepcopy(VIOLATION)
    out.update(over)
    return out


class GuardFilesTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "ts").mkdir()
        (self.dir / "py").mkdir()
        self.files = GuardFiles(str(self.dir))

    def put(self, rel, text):
        (self.dir / rel).write_text(text, encoding="utf-8")

    def test_a_baseline_entry_is_from_to_and_rule_name(self):
        self.put("ts/b.json", json.dumps([entry()]))
        got = self.files.load("guards/ts/b.json", "depcruise-baseline")
        self.assertEqual(got.baseline, frozenset({("src/lib/zz_viol.ts", "src/components/ui/alert-dialog.tsx", "lib-not-ui")}))

    def test_an_empty_baseline_is_a_valid_empty_set(self):
        self.put("ts/b.json", "[]")
        self.assertEqual(self.files.load("guards/ts/b.json", "depcruise-baseline").baseline, frozenset())

    def test_a_missing_file_is_unavailable_not_empty(self):
        with self.assertRaises(ToolExceptionsUnavailable):
            self.files.load("guards/ts/none.json", "depcruise-baseline")

    def test_broken_json_and_a_non_list_and_an_entry_without_parts_are_unavailable(self):
        for text in ("{", '{"a": 1}', json.dumps([{"from": "a"}]), json.dumps([entry(to=3)])):
            with self.subTest(text=text):
                self.put("ts/b.json", text)
                with self.assertRaises(ToolExceptionsUnavailable):
                    self.files.load("guards/ts/b.json", "depcruise-baseline")

    def test_a_path_outside_guards_is_refused(self):
        for source in ("ts/b.json", "guards/../other.env", "/etc/passwd"):
            with self.subTest(source=source):
                with self.assertRaises(ToolExceptionsUnavailable):
                    self.files.load(source, "depcruise-baseline")

    def test_an_unknown_format_is_unavailable(self):
        self.put("ts/b.json", "[]")
        with self.assertRaises(ToolExceptionsUnavailable):
            self.files.load("guards/ts/b.json", "weird")

    def test_the_real_importlinter_config_gives_the_ignore_lists_per_contract_name(self):
        self.put("py/importlinter.ini", INI)
        got = self.files.load(INI_SRC, "importlinter-ignore")
        self.assertEqual(len(got.ignored["models не знають про services і routers"]), 2)
        self.assertIn("app.routers.* -> app.routers.auth", got.ignored["routers не імпортують один одного (крім auth і maintenance_*)"])
        self.assertNotIn("services не імпортують routers", got.ignored)  # a contract with no list has no entry
        for lines in got.ignored.values():
            self.assertFalse([x for x in lines if x.startswith("#")], "comments are not imports")

    def test_a_broken_ini_is_unavailable(self):
        self.put("py/importlinter.ini", "no section header\n")
        with self.assertRaises(ToolExceptionsUnavailable):
            self.files.load(INI_SRC, "importlinter-ignore")


class MatchingTest(unittest.TestCase):
    def test_a_finding_is_excepted_only_by_the_same_from_to_and_rule(self):
        known = ToolExceptionSet(baseline=frozenset({("a.ts", "b.ts", "r")}))
        self.assertTrue(is_excepted(known, "a.ts", "b.ts", "r"))
        for args in (("x.ts", "b.ts", "r"), ("a.ts", "x.ts", "r"), ("a.ts", "b.ts", "other"), (None, "b.ts", "r"),
                     ("a.ts", None, "r")):
            with self.subTest(args=args):
                self.assertFalse(is_excepted(known, *args))

    def test_an_empty_set_excepts_nothing(self):
        self.assertFalse(is_excepted(ToolExceptionSet(), "a.ts", "b.ts", "r"))

    def test_the_listing_is_sorted_and_the_same_for_the_same_content(self):
        a = ToolExceptionSet(baseline=frozenset({("b", "c", "r2"), ("a", "c", "r1")}), ignored={"k": ("x -> y",)})
        b = ToolExceptionSet(baseline=frozenset({("a", "c", "r1"), ("b", "c", "r2")}), ignored={"k": ("x -> y",)})
        self.assertEqual(a.listing(), b.listing())
        self.assertEqual(a.listing()[0], "r1: a -> c")

    def test_reconcile_equal_counts_of_plain_lines_agree(self):
        known = ToolExceptionSet(ignored={"c": ("a -> b", "c -> d")})
        self.assertEqual(reconcile_ignored(known, {"c": 2}, ["c"]), [])

    def test_reconcile_a_different_number_of_plain_lines_is_a_problem(self):
        known = ToolExceptionSet(ignored={"c": ("a -> b", "c -> d")})
        problems = reconcile_ignored(known, {"c": 3}, ["c"])
        self.assertEqual(len(problems), 1)
        self.assertIn("'c'", problems[0])

    def test_reconcile_wildcards_expand_so_the_tool_may_see_more_but_never_fewer_than_the_plain_lines(self):
        known = ToolExceptionSet(ignored={"c": ("a.* -> b", "x -> y")})
        self.assertEqual(reconcile_ignored(known, {"c": 40}, ["c"]), [])
        self.assertEqual(len(reconcile_ignored(known, {"c": 0}, ["c"])), 1)

    def test_reconcile_the_tool_ignoring_what_the_file_does_not_list_is_a_problem(self):
        self.assertEqual(len(reconcile_ignored(ToolExceptionSet(), {"c": 2}, ["c"])), 1)

    def test_reconcile_a_listed_contract_the_report_does_not_have_is_a_problem(self):
        known = ToolExceptionSet(ignored={"gone": ("a -> b",)})
        problems = reconcile_ignored(known, {}, ["c"])
        self.assertEqual(len(problems), 1)
        self.assertIn("gone", problems[0])


def mapping_with(**suites):
    m = copy.deepcopy(MAPPING)
    m["suites"].update(suites)
    return m


DC_SUITE = {"tool": "dependency-cruiser", "format": "depcruise-json", "path_prefix": "frontend/", "unmapped": "note",
            "exceptions": {"source": BASELINE_SRC, "format": "depcruise-baseline", "reason": REASON},
            "map": {"lib-not-ui": ["ARCH-003"], "hooks-not-pages": ["ARCH-003"]}}
IL_SUITE = {"tool": "import-linter", "format": "import-linter-text", "path_prefix": "api/", "unmapped": "note",
            "exceptions": {"source": INI_SRC, "format": "importlinter-ignore", "reason": REASON},
            "map": {"services не імпортують routers": ["ARCH-003"]}}


class ExceptionsWorldCase(unittest.TestCase):
    """A real service whose guard files are a throw-away folder (``RULES_GUARDS_DIR``)."""

    def world(self, *, baseline=None, ini=None, suites=None):
        guards = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, guards, True)
        (guards / "ts").mkdir()
        (guards / "py").mkdir()
        if baseline is not None:
            (guards / "ts/known-violations-frontend.json").write_text(baseline, encoding="utf-8")
        if ini is not None:
            (guards / "py/importlinter.ini").write_text(ini, encoding="utf-8")
        old = os.environ.get("RULES_GUARDS_DIR")
        os.environ["RULES_GUARDS_DIR"] = str(guards)
        self.addCleanup(lambda: os.environ.__setitem__("RULES_GUARDS_DIR", old) if old is not None
                        else os.environ.pop("RULES_GUARDS_DIR", None))
        w = World(mapping=mapping_with(dc=DC_SUITE, il=IL_SUITE, **(suites or {})), settings=False)
        self.addCleanup(w.close)
        w.settings.save("sample", selection("standard", approaches=("layered",)), w.version)
        return w

    def post_dc(self, w, report="depcruise-frontend-violation.json"):
        r = w.post_run((REPORTS / report).read_bytes(), suite="dc", format="depcruise-json", tool="dependency-cruiser",
                       filename="r.json")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def post_il(self, w, report="importlinter-green.log"):
        r = w.post_run((REPORTS / report).read_bytes(), suite="il", format="import-linter-text", tool="import-linter",
                       filename="r.log")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class BaselineIngestTest(ExceptionsWorldCase):
    def test_a_finding_the_baseline_lists_is_excepted_with_the_reason_and_counted_in_no_severity(self):
        w = self.world(baseline=json.dumps([entry()]))
        out = self.post_dc(w)
        self.assertEqual(out["status"], "ok")
        self.assertEqual((out["counts"]["critical"], out["counts"]["warning"], out["counts"].get("excepted")), (0, 0, 1))
        f = w.findings()[0]
        self.assertEqual((f["rule_id"], f["path"], f["excepted_source"], f["excepted_reason"]),
                         ("ARCH-003", "frontend/src/lib/zz_viol.ts", BASELINE_SRC, REASON))

    def test_a_violation_not_in_the_baseline_stays_a_critical_finding(self):
        w = self.world(baseline=json.dumps([entry(to="src/components/ui/other.tsx")]))
        out = self.post_dc(w)
        self.assertEqual((out["counts"]["critical"], out["counts"].get("excepted", 0)), (1, 0))
        self.assertIsNone(w.findings()[0]["excepted_source"])

    def test_the_rule_name_is_part_of_the_match(self):
        w = self.world(baseline=json.dumps([entry(rule={"name": "hooks-not-pages", "severity": "error"})]))
        self.assertEqual(self.post_dc(w)["counts"]["critical"], 1)

    def test_an_empty_baseline_excepts_nothing(self):
        w = self.world(baseline="[]")
        out = self.post_dc(w)
        self.assertEqual((out["counts"]["critical"], out["counts"].get("excepted", 0)), (1, 0))

    def test_a_run_without_exceptions_has_the_old_counters_exactly(self):
        w = self.world(baseline="[]")
        out = self.post_dc(w, "depcruise-frontend-green.json")
        self.assertEqual(out["counts"], {"critical": 0, "warning": 0, "note": 0, "unmapped": 0, "outside_profile": 0})

    def test_the_exception_is_by_the_path_as_the_report_names_it_not_by_the_prefixed_path(self):
        w = self.world(baseline=json.dumps([entry(**{"from": "frontend/src/lib/zz_viol.ts"})]))  # a prefixed path would not match
        self.assertEqual(self.post_dc(w)["counts"]["critical"], 1)

    def test_a_rule_with_only_excepted_findings_is_not_failed_in_the_coverage(self):
        w = self.world(baseline=json.dumps([entry()]))
        self.post_dc(w)
        cov = {r["rule_id"]: r for r in w.client.get("/api/projects/sample/summary", headers=w.H).json()["coverage"]["rules"]}
        self.assertEqual(cov["ARCH-003"]["state"], "passed")

    def test_the_summary_counts_exclude_the_excepted_finding(self):
        w = self.world(baseline=json.dumps([entry()]))
        self.post_dc(w)
        counts = w.client.get("/api/projects/sample/summary", headers=w.H).json()["counts"]
        self.assertEqual((counts["critical"], counts["warning"]), (0, 0))

    def test_a_missing_baseline_file_is_a_visible_stale_finding_and_the_violation_is_not_excepted(self):
        w = self.world(baseline=None)
        out = self.post_dc(w)
        rows = w.findings()
        self.assertIn("mapping.stale", {f["raw_rule"] for f in rows})
        self.assertTrue(any("known-violations-frontend.json" in f["message"] for f in rows if f["raw_rule"] == "mapping.stale"))
        self.assertEqual(out["counts"]["critical"], 1)

    def test_a_broken_baseline_file_is_a_visible_stale_finding(self):
        w = self.world(baseline="{")
        self.post_dc(w)
        self.assertIn("mapping.stale", {f["raw_rule"] for f in w.findings()})

    def test_the_path_prefix_turns_the_report_path_into_a_repository_path(self):
        w = self.world(baseline="[]")
        self.post_dc(w)
        self.assertEqual([f["path"] for f in w.findings() if f["rule_id"]], ["frontend/src/lib/zz_viol.ts"])


class IgnoreImportsIngestTest(ExceptionsWorldCase):
    def test_the_real_config_agrees_with_the_counters_of_the_real_green_log(self):
        w = self.world(ini=INI)
        out = self.post_il(w)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(w.findings(), [], "ignore_imports of the real config (2 plain, a wildcard list) must agree with 2 and 40")

    def test_a_different_number_of_plain_ignore_lines_is_a_stale_finding(self):
        w = self.world(ini=INI.replace("    app.models.mod_1832 -> app.services.mod_1918\n", ""))
        self.post_il(w)
        stale = [f for f in w.findings() if f["raw_rule"] == "mapping.stale"]
        self.assertEqual(len(stale), 1)
        self.assertIn("models не знають про services і routers", stale[0]["message"])

    def test_a_contract_the_tool_ignores_imports_in_but_the_file_does_not_list_is_stale(self):
        text = INI.replace("ignore_imports =\n    app.models.mod_1832 -> app.services.mod_1886\n    app.models.mod_1832 -> app.services.mod_1918\n", "")
        w = self.world(ini=text)
        self.post_il(w)
        self.assertTrue([f for f in w.findings() if f["raw_rule"] == "mapping.stale"])

    def test_a_missing_ini_is_stale_and_the_run_is_still_ok(self):
        w = self.world(ini=None)
        out = self.post_il(w)
        self.assertEqual(out["status"], "ok")
        self.assertIn("mapping.stale", {f["raw_rule"] for f in w.findings()})

    def test_a_broken_contract_finding_is_not_excepted_by_ignore_imports_and_stands_on_the_package(self):
        w = self.world(ini=INI)
        out = self.post_il(w, "importlinter-broken.log")
        self.assertEqual(out["counts"]["critical"], 1)
        self.assertEqual([f["path"] for f in w.findings() if f["rule_id"]], ["api"])


class NotAnOverrideTest(ExceptionsWorldCase):
    def test_settings_and_overrides_are_byte_equal_before_and_after_an_excepted_run(self):
        w = self.world(baseline=json.dumps([entry()]))
        before = w.client.get("/api/projects/sample/settings", headers=w.H).json()
        self.post_dc(w)
        after = w.client.get("/api/projects/sample/settings", headers=w.H).json()
        self.assertEqual(json.dumps(before, sort_keys=True), json.dumps(after, sort_keys=True))
        self.assertEqual(after.get("overrides", []), [])
        self.assertEqual(after["set_by"], before["set_by"])

    def test_no_mcp_tool_changes_or_lists_exceptions(self):
        w = self.world(baseline="[]")
        for t in mcp_tools(w.client):
            self.assertNotIn("exception", t["name"].lower())


class PathPrefixTest(ExceptionsWorldCase):
    def test_sarif_paths_get_the_prefix_of_the_suite(self):
        suite = {"tool": "golangci-lint", "format": "sarif", "path_prefix": "gateway/", "unmapped": "note",
                 "map": {"depguard": ["ARCH-003"]}}
        w = self.world(baseline="[]", suites={"go": suite})
        r = w.post_run((REPORTS / "golangci-depguard-violation.sarif").read_bytes(), suite="go", format="sarif",
                       tool="golangci-lint", filename="r.sarif")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([f["path"] for f in w.findings()], ["gateway/internal/handler/zz_viol.go"])

    def test_without_a_prefix_the_path_is_what_the_tool_said(self):
        suite = {"tool": "golangci-lint", "format": "sarif", "unmapped": "note", "map": {"depguard": ["ARCH-003"]}}
        w = self.world(baseline="[]", suites={"go": suite})
        w.post_run((REPORTS / "golangci-depguard-violation.sarif").read_bytes(), suite="go", format="sarif",
                   tool="golangci-lint", filename="r.sarif")
        self.assertEqual([f["path"] for f in w.findings()], ["internal/handler/zz_viol.go"])


class MappingSchemaTest(unittest.TestCase):
    def parse(self, **suite_over):
        suite = {"tool": "t", "format": "depcruise-json", "map": {}}
        suite.update(suite_over)
        return parse_mapping({"project": "sample", "suites": {"s": suite}}, "sample")

    def test_the_new_formats_and_keys_parse(self):
        m = self.parse(path_prefix="frontend/", exceptions={"source": BASELINE_SRC, "format": "depcruise-baseline", "reason": REASON})
        s = m.suites["s"]
        self.assertEqual((s.path_prefix, s.exceptions.source, s.exceptions.format), ("frontend/", BASELINE_SRC, "depcruise-baseline"))

    def test_a_bad_path_prefix_or_exception_is_an_error_naming_the_field(self):
        cases = [({"path_prefix": "/abs"}, "path_prefix"), ({"path_prefix": "a/../b"}, "path_prefix"),
                 ({"exceptions": {"source": "elsewhere/x.json", "format": "depcruise-baseline", "reason": "r"}}, "exceptions.source"),
                 ({"exceptions": {"source": "guards/../x", "format": "depcruise-baseline", "reason": "r"}}, "exceptions.source"),
                 ({"exceptions": {"source": BASELINE_SRC, "format": "weird", "reason": "r"}}, "exceptions.format"),
                 ({"exceptions": {"source": BASELINE_SRC, "format": "depcruise-baseline", "reason": " "}}, "exceptions.reason"),
                 ({"exceptions": {"source": BASELINE_SRC, "format": "depcruise-baseline", "reason": "r", "extra": 1}}, "exceptions.extra")]
        for over, field in cases:
            with self.subTest(over=over):
                with self.assertRaises(ValueError) as cm:
                    self.parse(**over)
                self.assertIn(field, str(cm.exception))

    def test_the_hash_of_a_mapping_without_the_new_fields_has_no_new_keys_and_a_prefix_changes_it(self):
        a = self.parse()
        self.assertNotIn("path_prefix", json.dumps(_canonical(a)))
        self.assertNotIn("exceptions", json.dumps(_canonical(a)))
        self.assertNotEqual(mapping_hash(a), mapping_hash(self.parse(path_prefix="x/")))


if __name__ == "__main__":
    unittest.main()
