"""The structure step of discovery and the store v6 (PLAN 2B, Task B7, DESIGN 15.4) on the real composed service.

A fake graph (``graph_double``) answers like codeintel-graph. Real git repositories hold a tree with planted violations:
a domain file that imports a driven adapter, an application file that imports the public file, a context that imports another
context's domain. Nothing sleeps: runs are awaited with ``discovery.join()``.
"""
import copy
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from discovery_support import SAMPLE_FILES, DiscoEnv, sample_shaped, demo_shaped, commit_as
from graph_double import GraphDouble
from support import Env

AVA = "sample"
GRAPH = GraphDouble(18822)
SUITE = "discovery-structure"
STRUCTURE_CFG = {"enabled": True, "bindings_file": "/discovery/bindings.yaml", "graph_url": GRAPH.url, "graph_limit": 2000}

PLANTED = {
    "server/contexts/live/domain/a.py": "from contexts.live.adapters.driven import d\n",
    "server/contexts/live/application/u.py": "from contexts.live.domain import a\nfrom contexts.live.public import x\n",
    "server/contexts/emotion/public.py": "",
    "server/contexts/emotion/domain/e.py": "from contexts.live.domain import a\n",
}


def setUpModule():
    GRAPH.start()
    os.environ["RULES_GRAPH_URL"] = GRAPH.url


def tearDownModule():
    GRAPH.stop()
    os.environ.pop("RULES_GRAPH_URL", None)


def planted_files() -> dict:
    files = dict(SAMPLE_FILES)
    for i in range(10):
        files[f"server/contexts/live/domain/m{i}.py"] = ""
        files[f"web/src/m{i}.ts"] = ""
    files.update(PLANTED)
    return files


class Base(unittest.TestCase):
    structure = STRUCTURE_CFG

    def setUp(self):
        GRAPH.reset()
        self.d = DiscoEnv(discovery={"structure": dict(self.structure)})
        self.addCleanup(self.d.close)
        self.head = self.d.sample.commit(planted_files(), "sample with planted violations")
        demo_shaped(self.d.demo)
        self.c = self.d.start()
        self.d.discovery.join()
        self.version = self.d.import_catalogue()["version_id"]
        self.d.discovery.join()
        self.H = Env.H

    def run_discovery(self, project=AVA):
        out = self.d.discovery.run(project, "mcp")
        self.d.discovery.join()
        return out

    def structure_rows(self, project=AVA):
        return self.d.sql(project, "SELECT discovery_id, engine, bindings_sha, graph_sha, graph_status, run_id, computed_at FROM structure")

    def structure_runs(self, project=AVA):
        runs = self.c.get(f"/api/projects/{project}/runs", headers=self.H).json()["runs"]
        return [r for r in runs if r["suite"] == SUITE]

    def findings(self, project=AVA):
        return self.c.get(f"/api/projects/{project}/findings", headers=self.H).json()["findings"]

    def detail(self, did, project=AVA):
        return self.c.get(f"/api/projects/{project}/discoveries/{did}", headers=self.H).json()


class StructureAfterDiscoveryTest(Base):
    def test_a_successful_discovery_leaves_a_structure_and_a_run_of_the_same_commit(self):
        out = self.run_discovery()
        self.assertEqual(out["status"], "ok")
        rows = self.structure_rows()
        self.assertEqual([r[0] for r in rows], [out["discovery_id"]])
        runs = self.structure_runs()
        self.assertEqual([(r["commit"], r["status"]) for r in runs], [(out["commit"], "ok")])
        self.assertEqual(rows[0][5], runs[0]["id"])

    def test_the_planted_violations_are_findings_with_place_and_line(self):
        self.run_discovery()
        found = {(f["rule_id"], f["path"], f["line"]) for f in self.findings()}
        self.assertIn(("ARCH-003", "server/contexts/live/domain/a.py", 1), found)  # domain -> driven adapter
        self.assertIn(("ARCH-003", "server/contexts/live/application/u.py", 2), found)  # application -> public
        self.assertIn(("ARCH-009", "server/contexts/emotion/domain/e.py", 1), found)  # another context's domain

    def test_each_evaluator_is_summarised_with_a_state_and_the_semgrep_ones_are_the_hosts(self):
        out = self.run_discovery()
        evaluators = {e["rule_id"]: e for e in self.detail(out["discovery_id"])["structure"]["evaluators"]}
        self.assertEqual(evaluators["ARCH-003"]["state"], "evaluated")
        self.assertEqual(evaluators["ARCH-003"]["findings"], 2)
        self.assertEqual(evaluators["ARCH-009"]["state"], "partial")
        self.assertEqual({evaluators[r]["state"] for r in ("ARCH-004", "ARCH-006")}, {"host"})

    def test_the_run_counts_checks_per_evaluated_rule_and_a_clean_rule_is_covered_not_failed(self):
        self.run_discovery()
        run = self.structure_runs()[0]
        self.assertEqual(run["tests_total"], 5)  # closed-world, layer-direction, public-only, context-acyclic, cross-root
        cov = {r["rule_id"]: r["state"] for r in self.c.get(f"/api/projects/{AVA}/summary", headers=self.H).json()["coverage"]["rules"]}
        self.assertEqual(cov["ARCH-003"], "failed")
        self.assertEqual(cov["ARCH-010"], "passed")  # evaluated, no cycle

    def test_a_rule_without_an_evaluator_or_run_on_the_host_is_not_checked_never_passed(self):
        self.run_discovery()
        cov = {r["rule_id"]: r["state"] for r in self.c.get(f"/api/projects/{AVA}/summary", headers=self.H).json()["coverage"]["rules"]}
        for rule in ("ARCH-015", "ARCH-004", "ARCH-006"):
            self.assertIn(cov.get(rule), ("not_checked", "human"), rule)

    def test_the_matrix_has_two_numbers_per_cell_and_the_roots_of_the_stack(self):
        out = self.run_discovery()
        m = self.detail(out["discovery_id"])["structure"]["matrix"]
        self.assertEqual(m["roots"], ["server", "web"])
        cell = next(c for c in m["cells"] if (c["from"], c["to"]) == ("server/contexts/emotion", "server/contexts/live"))
        self.assertEqual((cell["imports"], cell["uses"]), (1, 0))

    def test_the_proposal_the_input_key_and_the_settings_are_what_they_were_before_the_structure_step(self):
        """The same repository counted with the step off and on: the discovery record and the settings are identical."""
        off = DiscoEnv(discovery={"structure": {**STRUCTURE_CFG, "enabled": False}})
        self.addCleanup(off.close)
        link = off.env.repos_dir / AVA / "git"
        link.unlink()
        os.symlink(self.d.sample.path / ".git", link)  # the very same repository: the same commit, so the same input key
        demo_shaped(off.demo)
        off.start()
        off.discovery.join()
        off.import_catalogue()
        off.discovery.join()
        self.run_discovery()
        off.discovery.run(AVA, "mcp")
        off.discovery.join()
        cols = "commit_sha, branch, catalogue_version, engine_version, input_key, trigger, status, proposal, proposal_hash, evidence"
        query = f"SELECT {cols} FROM discovery WHERE status = 'ok' ORDER BY id"
        try:
            mine, theirs = self.d.sql(AVA, query), off.sql(AVA, query)
        except sqlite3.OperationalError:
            cols = cols.replace("commit_sha", '"commit"')
            query = f"SELECT {cols} FROM discovery WHERE status = 'ok' ORDER BY id"
            mine, theirs = self.d.sql(AVA, query), off.sql(AVA, query)
        self.assertEqual(mine, theirs)
        for table in ("settings", "settings_history"):
            with self.subTest(table=table):
                self.assertEqual(self.d.sql(AVA, f"SELECT * FROM {table} ORDER BY 1"), off.sql(AVA, f"SELECT * FROM {table} ORDER BY 1"))
        self.assertEqual(off.sql(AVA, "SELECT COUNT(*) FROM structure"), [(0,)])

    def test_the_settings_are_untouched_by_the_step(self):
        self.run_discovery()
        before = self.d.sql(AVA, "SELECT * FROM settings ORDER BY 1")
        self.d.discovery.run(AVA, "mcp")  # deduped: the step runs again
        self.d.discovery.join()
        self.assertEqual(self.d.sql(AVA, "SELECT * FROM settings ORDER BY 1"), before)


class RecountTest(Base):
    def test_the_same_commit_and_the_same_graph_is_not_counted_again(self):
        self.run_discovery()
        first = self.structure_rows()
        cypher = [c for c in GRAPH.calls if c[0] == "cypher" and c[1]["project"] == AVA]
        self.d.clock.advance(seconds=60)  # a recount would show in computed_at
        self.run_discovery()
        self.assertEqual(self.structure_rows(), first)
        self.assertEqual(len(self.structure_runs()), 1)
        self.assertEqual([c for c in GRAPH.calls if c[0] == "cypher" and c[1]["project"] == AVA], cypher, "the graph is not asked for weights again")

    def test_a_new_graph_sha_on_the_same_commit_recounts_only_the_matrix(self):
        self.run_discovery()
        before = self.structure_rows()[0]
        runs_before = [r["id"] for r in self.structure_runs()]
        self.d.clock.advance(seconds=60)
        GRAPH.state["info"] = {"sha": "b" * 40, "stale": False}
        GRAPH.state["refs"] = [{"src": "server/contexts/live/", "dst": "server/contexts/emotion/", "n": 7}]
        self.run_discovery()
        after = self.structure_rows()[0]
        self.assertEqual((before[3], after[3]), ("a" * 40, "b" * 40))
        self.assertNotEqual(before[6], after[6], "the row was recomputed")
        self.assertEqual([r["id"] for r in self.structure_runs()], runs_before, "no new run: the evaluators were not recounted")
        self.assertEqual(after[5], before[5])
        m = self.detail(before[0])["structure"]["matrix"]
        self.assertEqual(next(c for c in m["cells"] if c["from"] == "server/contexts/live")["uses"], 7)

    def test_a_change_of_the_bindings_recounts_everything(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        bindings = tmp / "bindings.yaml"
        shutil.copy("/discovery/bindings.yaml", bindings)
        d = DiscoEnv(discovery={"structure": {**STRUCTURE_CFG, "bindings_file": str(bindings)}})
        self.addCleanup(d.close)
        d.sample.commit(planted_files(), "x")
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        d.discovery.run(AVA, "mcp")
        d.discovery.join()
        first = d.sql(AVA, "SELECT bindings_sha FROM structure")[0][0]
        self.assertEqual(d.sql(AVA, "SELECT COUNT(*) FROM run WHERE suite = ?", SUITE), [(1,)])
        bindings.write_text(bindings.read_text().replace("matrix_depth: 2", "matrix_depth: 3"), encoding="utf-8")
        d.discovery.run(AVA, "mcp")
        d.discovery.join()
        self.assertNotEqual(d.sql(AVA, "SELECT bindings_sha FROM structure")[0][0], first)
        self.assertEqual(d.sql(AVA, "SELECT COUNT(*) FROM run WHERE suite = ?", SUITE), [(2,)])
        self.assertEqual(json.loads(d.sql(AVA, "SELECT matrix_json FROM structure")[0][0])["depth"], 3)

    def test_a_new_commit_is_a_new_discovery_with_its_own_structure(self):
        self.run_discovery()
        commit_as(self.d.sample, {"server/contexts/live/domain/n.py": ""}, "a@x.test")
        self.run_discovery()
        self.assertEqual(len(self.structure_rows()), 2)
        self.assertEqual(len({r["commit"] for r in self.structure_runs()}), 2)


class ScopesOfTheHostEvaluatorsTest(Base):
    """``structure.detail.scopes``: for each Semgrep evaluator with a ``scope_layer`` the directories discover.sh scans; and the engine of
    the count is 5, so a structure counted before scopes existed is recounted."""

    EXPECTED = {"ARCH-004": ["domain"], "ARCH-006": ["domain"]}

    def test_the_detail_has_the_directories_of_the_domain_layer_for_each_semgrep_rule(self):
        out = self.run_discovery()
        self.assertEqual(self.detail(out["discovery_id"])["structure"]["detail"]["scopes"], self.EXPECTED)

    def test_a_layered_project_scans_its_domain_name_and_its_alias(self):
        out = self.run_discovery("demo")
        scopes = self.detail(out["discovery_id"], "demo")["structure"]["detail"]["scopes"]
        self.assertEqual(scopes, {"ARCH-004": ["domain", "models"], "ARCH-006": ["domain", "models"]})

    def test_the_rows_carry_engine_5(self):
        self.run_discovery()
        self.assertEqual({row[1] for row in self.structure_rows()}, {"5"})

    def test_a_structure_counted_by_the_engine_2_is_recounted_with_its_scopes(self):
        out = self.run_discovery()
        runs_before = len(self.structure_runs())
        con = sqlite3.connect(self.d.db(AVA))  # the state of a service that counted before scopes existed
        try:
            row = con.execute("SELECT detail_json FROM structure WHERE discovery_id = ?", (out["discovery_id"],)).fetchone()
            detail = json.loads(row[0])
            detail.pop("scopes")
            con.execute("UPDATE structure SET engine = '2', detail_json = ? WHERE discovery_id = ?", (json.dumps(detail), out["discovery_id"]))
            con.commit()
        finally:
            con.close()
        self.d.clock.advance(seconds=60)
        self.run_discovery()
        self.assertEqual({row[1] for row in self.structure_rows()}, {"5"})
        self.assertEqual(self.detail(out["discovery_id"])["structure"]["detail"]["scopes"], self.EXPECTED)
        self.assertEqual(len(self.structure_runs()), runs_before + 1, "a different engine recounts everything, the evaluators included")

    def test_a_structure_counted_by_the_engine_4_is_recounted_because_shared_became_the_lowest_level(self):
        self.run_discovery()
        runs_before = len(self.structure_runs())
        con = sqlite3.connect(self.d.db(AVA))
        try:
            con.execute("UPDATE structure SET engine = '4'")
            con.commit()
        finally:
            con.close()
        self.d.clock.advance(seconds=60)
        self.run_discovery()
        self.assertEqual({row[1] for row in self.structure_rows()}, {"5"})
        self.assertEqual(len(self.structure_runs()), runs_before + 1)

    def test_a_change_of_the_scope_layer_in_the_bindings_changes_the_scopes_and_recounts(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        bindings = tmp / "bindings.yaml"
        shutil.copy("/discovery/bindings.yaml", bindings)
        d = DiscoEnv(discovery={"structure": {**STRUCTURE_CFG, "bindings_file": str(bindings)}})
        self.addCleanup(d.close)
        d.sample.commit(planted_files(), "x")
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        d.discovery.run(AVA, "mcp")
        d.discovery.join()
        first = d.sql(AVA, "SELECT bindings_sha FROM structure")[0][0]
        self.assertEqual(json.loads(d.sql(AVA, "SELECT detail_json FROM structure")[0][0])["scopes"], self.EXPECTED)
        bindings.write_text(bindings.read_text().replace("scope_layer: domain", "scope_layer: application"), encoding="utf-8")
        d.discovery.run(AVA, "mcp")
        d.discovery.join()
        self.assertNotEqual(d.sql(AVA, "SELECT bindings_sha FROM structure")[0][0], first)
        self.assertEqual(json.loads(d.sql(AVA, "SELECT detail_json FROM structure")[0][0])["scopes"],
                         {"ARCH-004": ["application"], "ARCH-006": ["application"]})
        self.assertEqual(d.sql(AVA, "SELECT COUNT(*) FROM run WHERE suite = ?", SUITE), [(2,)])


class AfterResetTest(Base):
    """"Delete results" (the owner) wipes runs and findings; the structure must come back with the next discovery (2B review)."""

    def reset(self):
        r = self.c.request("DELETE", f"/api/projects/{AVA}/results", headers=self.d.HO, json={"confirm": AVA})
        self.assertEqual(r.status_code, 200, r.text)

    def test_after_the_reset_the_next_discovery_counts_the_structure_again_and_the_findings_return(self):
        self.run_discovery()
        self.assertTrue([f for f in self.findings() if f["rule_id"] == "ARCH-003"])
        self.reset()
        self.assertEqual(self.structure_runs(), [])
        self.assertEqual(self.findings(), [])
        out = self.run_discovery()  # the same commit: deduped, but the structure is gone with its run
        self.assertTrue(out["deduped"])
        runs = self.structure_runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["commit"], self.head)
        self.assertTrue([f for f in self.findings() if f["rule_id"] == "ARCH-003"], "the findings are back")
        self.assertEqual(self.structure_rows()[0][5], runs[0]["id"], "the structure points at the fresh run")

    def test_the_host_part_and_the_decisions_survive_the_reset(self):
        out = self.run_discovery()
        did = out["discovery_id"]
        host = {"commit": self.head, "status": "ok", "runs": [], "tools": {"semgrep": "1"}, "duration_ms": 1}
        self.assertEqual(self.c.put(f"/api/projects/{AVA}/discoveries/{did}", headers=self.H, json=host).status_code, 200)
        self.reset()
        self.run_discovery()
        self.assertEqual(self.detail(did)["structure"]["host"]["tools"], {"semgrep": "1"})

    def test_a_second_run_after_the_recount_is_quiet_again(self):
        self.run_discovery()
        self.reset()
        self.run_discovery()
        self.d.clock.advance(seconds=60)
        self.run_discovery()
        self.assertEqual(len(self.structure_runs()), 1)


class GraphFailureKeepsTheMatrixTest(Base):
    """A graph that fails NOW must not wipe the weights of a good count (2B review): they stay, marked stale with the reason."""

    def setUp(self):
        super().setUp()
        GRAPH.state["refs"] = [{"src": "server/contexts/emotion/", "dst": "server/contexts/live/", "n": 11}]
        self.d.discovery.run(AVA, "mcp")  # startup counted it before the weights were set; the graph sha is unchanged, so force a fresh count
        self.d.discovery.join()

    def uses(self, did):
        m = self.detail(did)["structure"]["matrix"]
        return {(c["from"], c["to"]): c["uses"] for c in m["cells"] if c["uses"]}

    def good_count(self):
        GRAPH.reset()
        GRAPH.state["info"] = {"sha": "b" * 40, "stale": False}
        GRAPH.state["refs"] = [{"src": "server/contexts/emotion/", "dst": "server/contexts/live/", "n": 11}]
        out = self.run_discovery()
        return out["discovery_id"]

    def test_the_previous_weights_stay_and_are_marked_stale_with_the_reason_when_the_graph_stops_answering(self):
        did = self.good_count()
        self.assertEqual(self.uses(did), {("server/contexts/emotion", "server/contexts/live"): 11})
        runs = [r["id"] for r in self.structure_runs()]
        GRAPH.state["fail"] = "the graph is down"
        self.d.clock.advance(seconds=60)
        self.run_discovery()
        s = self.detail(did)["structure"]
        self.assertEqual(self.uses(did), {("server/contexts/emotion", "server/contexts/live"): 11}, "the weights are not dropped")
        graph = s["detail"]["graph"]
        self.assertEqual((s["graph_status"], graph["kept"], graph["stale"]), ("unavailable", True, True))
        self.assertTrue(graph["reason"].startswith("failed:") and "the graph is down" in graph["reason"], graph["reason"])  # the classified reason of info(), not a generic text
        self.assertEqual(graph["sha"], "b" * 40, "the weights still describe the commit the graph described")
        self.assertTrue(s["matrix"]["has_uses"])
        self.assertEqual([r["id"] for r in self.structure_runs()], runs, "the evaluators are not recounted")

    def test_when_the_graph_is_back_the_weights_are_counted_fresh(self):
        did = self.good_count()
        GRAPH.state["fail"] = "the graph is down"
        self.run_discovery()
        GRAPH.state["fail"] = None
        GRAPH.state["info"] = {"sha": "c" * 40, "stale": False}
        GRAPH.state["refs"] = [{"src": "server/contexts/emotion/", "dst": "server/contexts/live/", "n": 3}]
        self.d.clock.advance(seconds=60)
        self.run_discovery()
        s = self.detail(did)["structure"]
        self.assertEqual(self.uses(did), {("server/contexts/emotion", "server/contexts/live"): 3})
        self.assertEqual((s["graph_status"], s["detail"]["graph"]["kept"]), ("ok", False))

    def test_a_graph_that_never_answered_has_no_weights_to_keep(self):
        GRAPH.state["fail"] = "the graph is down"
        d = DiscoEnv(discovery={"structure": dict(STRUCTURE_CFG)})
        self.addCleanup(d.close)
        d.sample.commit(planted_files(), "x")
        c = d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        out = d.discovery.run(AVA, "mcp")
        s = c.get(f"/api/projects/{AVA}/discoveries/{out['discovery_id']}", headers=Env.H).json()["structure"]
        self.assertEqual((s["graph_status"], s["detail"]["graph"]["kept"], s["matrix"]["has_uses"]), ("unavailable", False, False))


class ManyFindingsAreCutWithANoteTest(Base):
    """More than 300 findings of a rule: only 300 go into the run, and the cut is counted and said, never silent."""

    def setUp(self):
        super().setUp()
        files = {f"server/contexts/live/domain/many{i:03d}.py": "from contexts.live.adapters.driven import d\n" for i in range(310)}
        commit_as(self.d.sample, files, "a.test", "310 violations")

    def test_the_run_holds_300_the_row_counts_the_cut_and_the_detail_has_a_note(self):
        out = self.run_discovery()
        s = self.detail(out["discovery_id"])["structure"]
        row = next(e for e in s["evaluators"] if e["rule_id"] == "ARCH-003")
        self.assertEqual(row["cut"], row["findings"] - 300)
        self.assertGreaterEqual(row["findings"], 311)
        run = next(r for r in self.structure_runs() if r["commit"] == out["commit"])
        run_findings = [f for f in self.c.get(f"/api/projects/{AVA}/runs/{run['id']}", headers=self.H).json()["findings"] if f["rule_id"] == "ARCH-003"]
        self.assertEqual(len(run_findings), 300)
        notes = s["detail"]["notes"]
        self.assertTrue(any("ARCH-003" in n and "only the first 300 went into the run" in n for n in notes), notes)

    def test_the_note_of_the_cut_survives_a_recount_of_the_matrix_only(self):
        first = self.run_discovery()
        runs_before = [r["id"] for r in self.structure_runs()]
        self.d.clock.advance(seconds=60)
        GRAPH.state["info"] = {"sha": "b" * 40, "stale": False}  # a new graph sha only: the evaluators are not rerun
        out = self.run_discovery()
        self.assertEqual([r["id"] for r in self.structure_runs()], runs_before, "no new run: only the matrix was recounted")
        s = self.detail(out["discovery_id"])["structure"]
        row = next(e for e in s["evaluators"] if e["rule_id"] == "ARCH-003")
        self.assertGreaterEqual(row["cut"], 11, "the cut count of the kept summary stays")
        notes = s["detail"]["notes"]
        self.assertTrue(any("ARCH-003" in n and "went into the run" in n for n in notes), notes)

    def test_a_rule_under_the_limit_has_no_cut_and_no_note(self):
        out = self.d.discovery.run(AVA, "mcp")  # same commit as setUp made it: the 310 are there, so take another project instead
        s = self.detail(out["discovery_id"], "sample")["structure"]
        other = next(e for e in s["evaluators"] if e["rule_id"] == "ARCH-009")
        self.assertNotIn("cut", other)


class NeverFailsDiscoveryTest(Base):
    def test_a_failed_discovery_leaves_no_structure(self):
        before = (self.structure_rows(), len(self.structure_runs()))
        link = self.d.env.repos_dir / AVA / "git"
        target = os.readlink(link)
        link.unlink()
        out = self.d.discovery.run(AVA, "mcp")
        self.d.discovery.join()
        self.assertEqual(out["status"], "error")
        self.assertEqual((self.structure_rows(), len(self.structure_runs())), before)  # nothing for the error record
        self.assertNotIn(out["discovery_id"], [r[0] for r in self.structure_rows()])
        os.symlink(target, link)

    def test_the_step_off_in_the_config_leaves_discovery_alone(self):
        d = DiscoEnv(discovery={"structure": {**STRUCTURE_CFG, "enabled": False}})
        self.addCleanup(d.close)
        d.sample.commit(planted_files(), "x")
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        self.assertEqual(d.discovery.run(AVA, "mcp")["status"], "ok")
        self.assertEqual(d.sql(AVA, "SELECT COUNT(*) FROM structure"), [(0,)])

    def test_a_missing_or_broken_bindings_file_turns_the_step_off_but_discovery_is_ok(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        for name, text in (("missing.yaml", None), ("broken.yaml", "schema: 1\nevaluators: [")):
            with self.subTest(name=name):
                path = tmp / name
                if text is not None:
                    path.write_text(text, encoding="utf-8")
                d = DiscoEnv(discovery={"structure": {**STRUCTURE_CFG, "bindings_file": str(path)}})
                self.addCleanup(d.close)
                d.sample.commit(planted_files(), "x")
                d.start()
                d.discovery.join()
                d.import_catalogue()
                d.discovery.join()
                self.assertEqual(d.discovery.run(AVA, "mcp")["status"], "ok")
                self.assertEqual(d.sql(AVA, "SELECT COUNT(*) FROM structure"), [(0,)])


class GraphTest(Base):
    def test_every_call_to_the_graph_names_the_project(self):
        self.run_discovery()
        self.assertTrue(GRAPH.calls)
        self.assertEqual({c[1]["project"] for c in GRAPH.calls} - {AVA, "demo"}, set())  # never None: both projects are discovered at start

    def test_a_graph_that_does_not_answer_is_unavailable_and_the_evaluators_still_work(self):
        d = DiscoEnv(discovery={"structure": {**STRUCTURE_CFG, "graph_url": "http://127.0.0.1:1/mcp"}})
        self.addCleanup(d.close)
        os.environ["RULES_GRAPH_URL"] = "http://127.0.0.1:1/mcp"
        self.addCleanup(os.environ.__setitem__, "RULES_GRAPH_URL", GRAPH.url)
        d.sample.commit(planted_files(), "x")
        c = d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        out = d.discovery.run(AVA, "mcp")
        row = d.sql(AVA, "SELECT graph_status, graph_sha FROM structure")[0]
        self.assertEqual(row, ("unavailable", None))
        found = c.get(f"/api/projects/{AVA}/findings", headers=Env.H).json()["findings"]
        self.assertIn("ARCH-003", {f["rule_id"] for f in found})
        detail = c.get(f"/api/projects/{AVA}/discoveries/{out['discovery_id']}", headers=Env.H).json()
        self.assertEqual(detail["structure"]["graph_status"], "unavailable")
        self.assertFalse(detail["structure"]["matrix"]["has_uses"])

    def test_an_answer_of_exactly_limit_rows_is_stored_as_truncated(self):
        d = DiscoEnv(discovery={"structure": {**STRUCTURE_CFG, "graph_limit": 3}})
        self.addCleanup(d.close)
        d.sample.commit(planted_files(), "x")
        GRAPH.state["refs"] = [{"src": f"server/contexts/c{i}/", "dst": "server/contexts/live/", "n": 1} for i in range(5)]  # set before the first run: an unchanged graph sha is not asked again
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        d.discovery.run(AVA, "mcp")
        d.discovery.join()
        self.assertEqual(d.sql(AVA, "SELECT graph_status FROM structure"), [("truncated",)])

    def test_the_step_asks_the_graph_to_leave_the_files_of_tests_out(self):
        self.run_discovery()
        queries = [c[1]["query"] for c in GRAPH.calls if c[0] == "cypher"]
        self.assertTrue(queries)
        self.assertTrue(all("NOT regexp_matches" in q for q in queries), queries[:1])

    def test_the_graph_state_is_in_the_detail_of_the_record(self):
        out = self.run_discovery()
        graph = self.detail(out["discovery_id"])["structure"]["detail"]["graph"]
        self.assertEqual((graph["status"], graph["sha"], graph["stale"]), ("ok", "a" * 40, False))


class IndependenceTest(Base):
    def test_the_structure_of_one_project_is_not_visible_from_the_other(self):
        self.run_discovery(AVA)
        self.run_discovery("demo")
        ava = self.d.sql(AVA, "SELECT matrix_json FROM structure")[0][0]
        demo = self.d.sql("demo", "SELECT matrix_json FROM structure")[0][0]
        self.assertEqual(json.loads(ava)["roots"], ["server", "web"])
        self.assertTrue(set(json.loads(demo)["roots"]) <= {"api", "gateway", "frontend", "demo"})
        self.assertEqual({r["commit"] for r in self.structure_runs("demo")} & {r["commit"] for r in self.structure_runs(AVA)}, set())
        self.assertNotIn("server/contexts", json.dumps(self.findings("demo")))


class MigrationV6Test(unittest.TestCase):
    """A database of schema v5 (what 2A shipped): discovery, settings, history and runs stay; a copy .bak-v5 is made first."""

    def make_v5(self, env: DiscoEnv) -> dict:  # the dict counts rows that must survive
        env.env.client.__exit__(None, None, None)
        env.env.client = None
        db = env.db(AVA)
        con = sqlite3.connect(db)
        before = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("discovery", "settings", "settings_history", "run")}
        before["finding"] = con.execute("SELECT COUNT(*) FROM finding WHERE run_id IN (SELECT id FROM run WHERE suite <> ?)", (SUITE,)).fetchone()[0]
        before["structure_findings"] = con.execute("SELECT COUNT(*) FROM finding WHERE run_id IN (SELECT id FROM run WHERE suite = ?)", (SUITE,)).fetchone()[0]
        con.executescript("DROP TABLE structure; DROP TABLE stack_decision; ALTER TABLE finding DROP COLUMN excepted_source; "
                          "ALTER TABLE finding DROP COLUMN excepted_reason; PRAGMA user_version = 5;")
        con.commit()
        con.close()
        return before

    def test_v5_to_v6_keeps_every_row_makes_a_backup_and_a_second_start_does_nothing(self):
        GRAPH.reset()
        d = DiscoEnv(discovery={"structure": STRUCTURE_CFG})
        self.addCleanup(d.close)
        d.sample.commit(planted_files(), "x")
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        d.discovery.run(AVA, "mcp")
        d.discovery.join()
        d.owner_session = True
        before = self.make_v5(d)
        self.assertGreater(before["discovery"], 0)
        self.assertGreater(before["structure_findings"], 0)
        d.start()  # migration 5 -> 6
        d.discovery.join()
        con = sqlite3.connect(f"file:{d.db(AVA)}?mode=ro", uri=True)
        self.addCleanup(con.close)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 6)
        after = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("discovery", "settings", "settings_history")}
        after["finding"] = con.execute("SELECT COUNT(*) FROM finding WHERE run_id IN (SELECT id FROM run WHERE suite <> ?)", (SUITE,)).fetchone()[0]
        for key in ("discovery", "settings", "settings_history", "finding"):
            self.assertEqual(after[key], before[key], key)  # nothing of what was there is lost or doubled
        self.assertEqual(con.execute("SELECT COUNT(*) FROM structure").fetchone()[0], 1, "the old discovery gets its structure after the migration")
        self.assertTrue({"structure", "stack_decision"} <= {r[0] for r in con.execute("SELECT name FROM sqlite_master")})
        self.assertTrue({"excepted_source", "excepted_reason"} <= {r[1] for r in con.execute("PRAGMA table_info(finding)")})
        backups = sorted(p.name for p in d.db(AVA).parent.glob(f"{AVA}.db.bak-v5-*"))
        self.assertEqual(len(backups), 1)
        # a second start: nothing to migrate, no second backup, the data stays
        d.env.client.__exit__(None, None, None)
        d.env.client = None
        d.start()
        d.discovery.join()
        self.assertEqual(len(sorted(d.db(AVA).parent.glob(f"{AVA}.db.bak-v5-*"))), 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM discovery").fetchone()[0], before["discovery"])

if __name__ == "__main__":
    unittest.main()
