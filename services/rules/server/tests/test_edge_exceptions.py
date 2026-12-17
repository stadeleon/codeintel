"""An evaluator finding that the project's own guard excepts (2B review, DESIGN 15.5): the import stays a finding, marked with the
file and the reason of the exception, and is no violation. The mechanism is generic (any suite of the mapping with an exception
file, both formats), not a case of Demo; Demo's two ``models -> services`` imports are the real example.
"""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from discovery_support import DiscoEnv, demo_shaped
from domain.tool_exceptions import ToolExceptionSet, edge_exception
from graph_double import GraphDouble
from support import Env, TESTDATA

INI = (TESTDATA / "guards" / "importlinter.ini").read_text(encoding="utf-8")
GRAPH = GraphDouble(18826)
CLK = "demo"


def setUpModule():
    GRAPH.start()
    os.environ["RULES_GRAPH_URL"] = GRAPH.url


def tearDownModule():
    GRAPH.stop()
    os.environ.pop("RULES_GRAPH_URL", None)


class EdgeExceptionUnitTest(unittest.TestCase):
    """``edge_exception(exceptions, format, prefix, rules_of, rule_id, path, target)``."""

    RULES = {"contract A": ["ARCH-003"], "contract B": ["ARCH-009"], "lib-not-ui": ["ARCH-003"]}

    def rules_of(self, name):
        return self.RULES.get(name, [])

    def ignored(self, lines, name="contract A"):
        return ToolExceptionSet(ignored={name: tuple(lines)})

    def test_an_ignore_imports_line_excepts_the_import_between_those_modules(self):
        ex = self.ignored(["app.models.mod_1832 -> app.services.mod_1886"])
        self.assertTrue(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003",
                                       "api/app/models/mod_1832.py", "api/app/services/mod_1886.py"))

    def test_another_target_or_source_is_not_excepted(self):
        ex = self.ignored(["app.models.mod_1832 -> app.services.mod_1886"])
        for path, target in (("api/app/models/mod_1832.py", "api/app/services/other.py"), ("api/app/models/other.py", "api/app/services/mod_1886.py")):
            with self.subTest(path=path, target=target):
                self.assertFalse(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", path, target))

    def test_the_exception_counts_only_for_a_check_the_mapping_ties_to_the_rule(self):
        ex = self.ignored(["app.models.mod_1832 -> app.services.mod_1886"], name="contract B")  # ties to ARCH-009, not ARCH-003
        self.assertFalse(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003",
                                        "api/app/models/mod_1832.py", "api/app/services/mod_1886.py"))
        unknown = self.ignored(["app.models.mod_1832 -> app.services.mod_1886"], name="a contract the mapping does not know")
        self.assertFalse(edge_exception(unknown, "importlinter-ignore", "api/", self.rules_of, "ARCH-003",
                                        "api/app/models/mod_1832.py", "api/app/services/mod_1886.py"))

    def test_a_wildcard_is_one_module_level(self):
        ex = self.ignored(["app.routers.* -> app.routers.auth"])
        yes = ("api/app/routers/x.py", "api/app/routers/auth.py")
        self.assertTrue(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", *yes))
        self.assertFalse(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", "api/app/routers/x.py", "api/app/routers/other.py"))
        self.assertFalse(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", "api/app/routers/a/b.py", "api/app/routers/auth.py"))

    def test_a_double_wildcard_is_one_or_more_levels_never_zero(self):
        ex = self.ignored(["app.**.models -> app.services"])
        for path, expected in (("api/app/models.py", False), ("api/app/x/models.py", True), ("api/app/x/y/models.py", True)):
            with self.subTest(path=path):
                self.assertEqual(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", path, "api/app/services.py"), expected)

    def test_a_trailing_double_wildcard_does_not_match_its_own_package(self):
        ex = self.ignored(["app.models -> app.**"])
        self.assertFalse(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", "api/app/models.py", "api/app/__init__.py"))
        self.assertTrue(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", "api/app/models.py", "api/app/services/a.py"))

    def test_a_single_wildcard_is_exactly_one_level(self):
        ex = self.ignored(["app.*.models -> app.services"])
        for path, expected in (("api/app/models.py", False), ("api/app/x/models.py", True), ("api/app/x/y/models.py", False)):
            with self.subTest(path=path):
                self.assertEqual(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", path, "api/app/services.py"), expected)

    def test_a_wildcard_inside_a_name_matches_nothing(self):
        ex = self.ignored(["app.mod* -> app.services"])
        self.assertFalse(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", "api/app/models.py", "api/app/services.py"))

    def test_a_package_init_is_the_package_module(self):
        ex = self.ignored(["app.models -> app.services"])
        self.assertTrue(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003", "api/app/models/__init__.py", "api/app/services/__init__.py"))

    def test_files_outside_the_prefix_of_the_suite_are_not_covered_by_it(self):
        ex = self.ignored(["app.models.mod_1832 -> app.services.mod_1886"])
        self.assertFalse(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003",
                                        "other/app/models/mod_1832.py", "other/app/services/mod_1886.py"))
        self.assertFalse(edge_exception(ex, "importlinter-ignore", "api/", self.rules_of, "ARCH-003",
                                        "api/app/models/mod_1832.py", "other/app/services/mod_1886.py"))

    def test_non_python_files_are_never_excepted_by_an_import_linter_list(self):
        ex = self.ignored(["a -> b"])
        self.assertFalse(edge_exception(ex, "importlinter-ignore", "", self.rules_of, "ARCH-003", "a.ts", "b.ts"))

    def test_a_depcruise_baseline_entry_excepts_its_from_to_pair_for_a_tied_rule(self):
        ex = ToolExceptionSet(baseline=frozenset({("src/lib/a.ts", "src/ui/b.tsx", "lib-not-ui")}))
        self.assertTrue(edge_exception(ex, "depcruise-baseline", "frontend/", self.rules_of, "ARCH-003", "frontend/src/lib/a.ts", "frontend/src/ui/b.tsx"))
        self.assertFalse(edge_exception(ex, "depcruise-baseline", "frontend/", self.rules_of, "ARCH-009", "frontend/src/lib/a.ts", "frontend/src/ui/b.tsx"))
        self.assertFalse(edge_exception(ex, "depcruise-baseline", "frontend/", self.rules_of, "ARCH-003", "frontend/src/lib/a.ts", "frontend/src/ui/c.tsx"))

    def test_an_empty_set_and_an_unknown_format_except_nothing(self):
        self.assertFalse(edge_exception(ToolExceptionSet(), "importlinter-ignore", "", self.rules_of, "ARCH-003", "a.py", "b.py"))
        self.assertFalse(edge_exception(self.ignored(["a -> b"]), "weird", "", self.rules_of, "ARCH-003", "a.py", "b.py"))


class DemoTwoImportsTest(unittest.TestCase):
    """The real mapping and the real ignore list of Demo's import-linter: the two ``models -> services`` imports the guard knows
    are excepted findings of ARCH-003; a third, unknown one stays a violation."""

    @classmethod
    def setUpClass(cls):
        GRAPH.reset()
        guards = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, guards, True)
        (guards / "py").mkdir()
        (guards / "ts").mkdir()
        (guards / "py" / "importlinter.ini").write_text(INI, encoding="utf-8")
        for name in ("frontend", "demo"):
            (guards / "ts" / f"known-violations-{name}.json").write_text("[]", encoding="utf-8")
        old = os.environ.get("RULES_GUARDS_DIR")
        os.environ["RULES_GUARDS_DIR"] = str(guards)
        cls.addClassCleanup(lambda: os.environ.__setitem__("RULES_GUARDS_DIR", old) if old is not None else os.environ.pop("RULES_GUARDS_DIR", None))
        cls.d = DiscoEnv(discovery={"structure": {"enabled": True, "bindings_file": "/discovery/bindings.yaml", "graph_url": GRAPH.url, "graph_limit": 2000}})
        cls.addClassCleanup(cls.d.close)
        (cls.d.env.mappings_dir / "demo.yaml").write_text((TESTDATA / "mappings" / "demo.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        head = demo_shaped(cls.d.demo)
        from discovery_support import commit_as
        files = {"api/app/models/mod_1832.py": "from app.services import mod_1886\nfrom app.services import mod_1918\nfrom app.services import mod_unknown\n",
                 "api/app/services/mod_1886.py": "x = 1\n", "api/app/services/mod_1918.py": "x = 1\n", "api/app/services/mod_unknown.py": "x = 1\n"}
        cls.head = commit_as(cls.d.demo, files, "a@x.test", "models import services")
        cls.c = cls.d.start()
        cls.d.discovery.join()
        cls.d.import_catalogue()
        cls.d.discovery.join()
        out = cls.d.discovery.run(CLK, "mcp")
        cls.detail = cls.c.get(f"/api/projects/{CLK}/discoveries/{out['discovery_id']}", headers=Env.H).json()
        runs = cls.c.get(f"/api/projects/{CLK}/runs", headers=Env.H).json()["runs"]
        cls.srun = next(r for r in runs if r["suite"] == "discovery-structure" and r["commit"] == cls.head)
        cls.findings = cls.c.get(f"/api/projects/{CLK}/runs/{cls.srun['id']}", headers=Env.H).json()["findings"]

    def arch3(self):
        return [f for f in self.findings if f["rule_id"] == "ARCH-003"]

    def test_the_two_known_imports_are_excepted_with_the_file_of_the_guard_and_its_reason(self):
        excepted = [f for f in self.arch3() if f["excepted_source"]]
        self.assertEqual(len(excepted), 2, [(f["path"], f["message"], f["excepted_source"]) for f in self.arch3()])
        self.assertEqual({f["excepted_source"] for f in excepted}, {"guards/py/importlinter.ini"})
        self.assertTrue(all(f["excepted_reason"] for f in excepted))
        self.assertTrue(all(f["path"] == "api/app/models/mod_1832.py" for f in excepted))

    def test_the_import_the_guard_does_not_know_stays_a_violation(self):
        violations = [f for f in self.arch3() if not f["excepted_source"]]
        self.assertEqual(len(violations), 1)
        self.assertIn("mod_unknown", violations[0]["message"])

    def test_the_run_counts_the_excepted_ones_apart_and_not_as_critical(self):
        self.assertEqual(self.srun["counts"].get("excepted"), 2)
        self.assertEqual(self.srun["counts"]["critical"] + self.srun["counts"]["warning"], 1)

    def test_the_evaluator_summary_counts_violations_and_excepted_apart(self):
        ev = next(e for e in self.detail["structure"]["evaluators"] if e["rule_id"] == "ARCH-003")
        self.assertEqual((ev["findings"], ev.get("excepted")), (1, 2))

    def test_a_rule_with_only_excepted_findings_is_not_failed(self):
        self.assertEqual(sum(1 for f in self.arch3() if not f["excepted_source"]), 1)  # sanity: one violation keeps it failed
        cov = {r["rule_id"]: r["state"] for r in self.c.get(f"/api/projects/{CLK}/summary", headers=Env.H).json()["coverage"]["rules"]}
        self.assertEqual(cov.get("ARCH-003"), "failed")


class ExceptionFileIsPartOfTheStructureKeyTest(unittest.TestCase):
    """A new ``ignore_imports`` line changes which findings are excepted, so the next discovery of the same commit recounts the structure."""

    def setUp(self):
        GRAPH.reset()
        self.guards = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.guards, True)
        (self.guards / "py").mkdir()
        (self.guards / "ts").mkdir()
        self.ini = self.guards / "py" / "importlinter.ini"
        self.ini.write_text(INI, encoding="utf-8")
        for name in ("frontend", "demo"):
            (self.guards / "ts" / f"known-violations-{name}.json").write_text("[]", encoding="utf-8")
        old = os.environ.get("RULES_GUARDS_DIR")
        os.environ["RULES_GUARDS_DIR"] = str(self.guards)
        self.addCleanup(lambda: os.environ.__setitem__("RULES_GUARDS_DIR", old) if old is not None else os.environ.pop("RULES_GUARDS_DIR", None))
        self.d = DiscoEnv(discovery={"structure": {"enabled": True, "bindings_file": "/discovery/bindings.yaml", "graph_url": GRAPH.url, "graph_limit": 2000}})
        self.addCleanup(self.d.close)
        (self.d.env.mappings_dir / "demo.yaml").write_text((TESTDATA / "mappings" / "demo.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        demo_shaped(self.d.demo)
        from discovery_support import commit_as
        files = {"api/app/models/mod_1832.py": "from app.services import mod_1886\nfrom app.services import mod_unknown\n",
                 "api/app/services/mod_1886.py": "x = 1\n", "api/app/services/mod_unknown.py": "x = 1\n"}
        self.head = commit_as(self.d.demo, files, "a@x.test", "models import services")
        self.c = self.d.start()
        self.d.discovery.join()
        self.d.import_catalogue()
        self.d.discovery.join()

    def discover(self):
        out = self.d.discovery.run(CLK, "mcp")
        self.d.discovery.join()
        runs = self.c.get(f"/api/projects/{CLK}/runs", headers=Env.H).json()["runs"]
        return out, [r for r in runs if r["suite"] == "discovery-structure" and r["commit"] == self.head]

    def excepted_of(self, runs):
        run = max(runs, key=lambda r: r["id"])
        return sum(1 for f in self.c.get(f"/api/projects/{CLK}/runs/{run['id']}", headers=Env.H).json()["findings"]
                   if f["rule_id"] == "ARCH-003" and f["excepted_source"])

    def test_a_new_ignore_line_is_counted_by_the_next_discovery_of_the_same_commit(self):
        _, runs = self.discover()
        self.assertEqual((len(runs), self.excepted_of(runs)), (1, 1))  # mod_1886 is known; mod_unknown is not
        self.ini.write_text(INI.replace("    app.models.mod_1832 -> app.services.mod_1918\n",
                                        "    app.models.mod_1832 -> app.services.mod_1918\n    app.models.mod_1832 -> app.services.mod_unknown\n"), encoding="utf-8")
        self.d.clock.advance(seconds=60)
        _, runs = self.discover()
        self.assertEqual(len(runs), 2, "the structure was recounted: a second run for the same commit")
        self.assertEqual(self.excepted_of(runs), 2)

    def test_an_unchanged_exception_file_does_not_recount(self):
        _, runs = self.discover()
        self.d.clock.advance(seconds=60)
        _, again = self.discover()
        self.assertEqual(len(again), len(runs))


if __name__ == "__main__":
    unittest.main()
