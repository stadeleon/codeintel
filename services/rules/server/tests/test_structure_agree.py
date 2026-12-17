"""The recommendations and the "not evaluated" list of the structure block agree with the coverage the other suites give
(2B review): a rule a suite of the branch already checks gets no `adopt-check`; every other non-human rule without an evaluator does.
The Sample mapping and the REAL reports of its architecture suites are used.
"""
import os
import unittest
from pathlib import Path

from discovery_support import DiscoEnv
from graph_double import GraphDouble
from support import TESTDATA, Env
from test_structure_api import stack_files

AVA = "sample"
GRAPH = GraphDouble(18825)
CFG = {"enabled": True, "bindings_file": "/discovery/bindings.yaml", "graph_url": GRAPH.url, "graph_limit": 2000}
SUITES = (("web-architecture", "vitest", "vitest-web-green.xml"), ("server-architecture", "pytest", "pytest-server-architecture.xml"))


def setUpModule():
    GRAPH.start()
    os.environ["RULES_GRAPH_URL"] = GRAPH.url


def tearDownModule():
    GRAPH.stop()
    os.environ.pop("RULES_GRAPH_URL", None)


class AgreementTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        GRAPH.reset()
        cls.d = DiscoEnv(discovery={"structure": dict(CFG)})
        cls.addClassCleanup(cls.d.close)
        (cls.d.env.mappings_dir / "sample.yaml").write_text((TESTDATA / "mappings" / "sample.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        cls.head = cls.d.sample.commit(stack_files(), "sample")
        cls.c = cls.d.start()
        cls.d.discovery.join()
        cls.d.import_catalogue()
        cls.d.discovery.join()
        cls.did = cls.d.discovery.run(AVA, "mcp")["discovery_id"]
        import json
        for suite, tool, name in SUITES:
            meta = {"suite": suite, "tool": tool, "format": "junit", "branch": "dev", "commit": cls.head, "dirty": False, "trigger": "agent"}
            r = cls.c.post(f"/api/projects/{AVA}/runs", headers=Env.H, data={"meta": json.dumps(meta)},
                           files={"report": (name, (TESTDATA / "reports" / "sample" / name).read_bytes(), "application/octet-stream")})
            assert r.status_code == 200, r.text
        cls.detail = cls.c.get(f"/api/projects/{AVA}/discoveries/{cls.did}", headers=Env.H).json()
        cls.summary = cls.c.get(f"/api/projects/{AVA}/summary", headers=Env.H).json()

    def coverage(self):
        return {r["rule_id"]: r["state"] for r in self.summary["coverage"]["rules"]}

    def adopt(self):
        return {r["rule_id"] for r in self.detail["structure"]["recommendations"] if r["kind"] == "adopt-check"}

    def test_the_real_suites_check_some_rules_so_the_scenario_is_not_vacuous(self):
        checked = {r for r, s in self.coverage().items() if s in ("passed", "failed")}
        self.assertTrue(checked & {e["rule_id"] for e in self.detail["structure"]["evaluators"] if e["state"] == "not-bound"})

    def test_no_adopt_check_for_a_rule_a_suite_of_the_branch_already_checks(self):
        cov = self.coverage()
        already = {r for r in self.adopt() if cov.get(r) in ("passed", "failed")}
        self.assertEqual(already, set())

    def test_the_adopt_check_rules_are_exactly_the_unchecked_non_human_unbound_rules_the_page_lists_as_not_evaluated(self):
        cov = self.coverage()
        listed = {e["rule_id"] for e in self.detail["structure"]["evaluators"]
                  if e["state"] == "not-bound" and not e.get("human_only") and cov.get(e["rule_id"]) not in ("passed", "failed")}
        self.assertTrue(listed)
        self.assertEqual(self.adopt(), listed)


if __name__ == "__main__":
    unittest.main()
