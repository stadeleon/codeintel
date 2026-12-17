"""MCP and HTTP of the structure of discovery (PLAN 2B, Task B8, DESIGN 15.8-15.9) on the real service, no stand-ins.

* ``discover_status`` carries ``structure``: ``graph_sha``, ``graph_status``, ``mismatch``, ``evaluators``, ``not_evaluated``, ``host``;
* ``PUT .../discoveries/{id}`` is the host part (``discover.sh``): the agent key may send it, and it can change NOTHING but that part;
* ``POST .../stack/{key}/decision`` is the owner's: an agent key is refused, a rejection needs a reason, and the proposal of discovery
  (a function of the commit) does not change.
The fake graph answers like codeintel-graph; nothing sleeps.
"""
import hashlib
import json
import os
import sqlite3
import unittest

from discovery_support import DiscoEnv, demo_shaped, commit_as
from graph_double import GraphDouble
from support import Env, mcp_call, mcp_tools
from test_structure_discover import planted_files

AVA = "sample"
GRAPH = GraphDouble(18823)
CFG = {"enabled": True, "bindings_file": "/discovery/bindings.yaml", "graph_url": GRAPH.url, "graph_limit": 2000}
UNGUARDED = {"discovery", "run", "finding", "coverage", "recommendation", "suite", "sqlite_sequence", "structure"}


def setUpModule():
    GRAPH.start()
    os.environ["RULES_GRAPH_URL"] = GRAPH.url


def tearDownModule():
    GRAPH.stop()
    os.environ.pop("RULES_GRAPH_URL", None)


def stack_files() -> dict:
    files = planted_files()
    files["web/package.json"] = json.dumps({"name": "w", "dependencies": {"react": "19.0.0"}, "devDependencies": {"vite": "6.0.0"}})
    files["server/pyproject.toml"] = "[project]\nname='s'\ndependencies=['fastapi==0.115.0']\n"
    return files


def guarded(path) -> str:
    """SHA-256 of every table the agent may not change (settings, history, overrides, decisions on the stack, ...)."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        h = hashlib.sha256()
        for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall():
            if name in UNGUARDED:
                continue
            for row in con.execute(f'SELECT * FROM "{name}" ORDER BY 1').fetchall():
                h.update(json.dumps(row, default=str, ensure_ascii=False).encode())
        return h.hexdigest()
    finally:
        con.close()


class Base(unittest.TestCase):
    def setUp(self):
        GRAPH.reset()
        self.d = DiscoEnv(discovery={"structure": dict(CFG)})
        self.addCleanup(self.d.close)
        self.head = self.d.sample.commit(stack_files(), "sample with a stack and planted violations")
        demo_shaped(self.d.demo)
        GRAPH.state["info"] = {"sha": "a" * 40, "stale": False}
        self.c = self.d.start()
        self.d.discovery.join()
        self.version = self.d.import_catalogue()["version_id"]
        self.d.discovery.join()
        self.agent = Env.H
        out = self.d.discovery.run(AVA, "mcp")
        self.d.discovery.join()
        self.did = out["discovery_id"]

    def get(self, path, **kw):
        return self.c.get(path, headers=self.agent, **kw)

    def tool(self, name, args=None, **kw):
        return mcp_call(self.c, name, args or {}, **kw)

    def detail(self):
        return self.get(f"/api/projects/{AVA}/discoveries/{self.did}").json()

    def structure_run(self):
        runs = self.get(f"/api/projects/{AVA}/runs").json()["runs"]
        return next(r for r in runs if r["suite"] == "discovery-structure" and r["commit"] == self.head)

    def host_body(self, **over):
        body = {"commit": self.head, "status": "ok", "runs": [self.structure_run()["id"]], "tools": {"semgrep": "1.183.0"},
                "duration_ms": 1200}
        body.update(over)
        return body

    def put(self, body, headers=None, did=None, project=AVA):
        return self.c.put(f"/api/projects/{project}/discoveries/{did or self.did}", headers=headers or self.agent, json=body)


class DiscoverStatusStructureTest(Base):
    def test_the_agent_gets_the_documented_structure_block_without_the_heavy_parts(self):
        s = self.tool("discover_status", {"project": AVA})["structure"]
        self.assertLessEqual({"graph_sha", "graph_status", "mismatch", "evaluators", "not_evaluated", "host"}, set(s))
        for heavy in ("matrix", "detail", "recommendations"):
            self.assertNotIn(heavy, s, "the full structure is for the page, the agent gets counts")

    def test_the_graph_that_describes_another_commit_is_a_mismatch_and_the_same_commit_is_not(self):
        self.assertEqual(self.tool("discover_status", {"project": AVA})["structure"]["mismatch"], True)  # the graph says aaaa...
        d = DiscoEnv(discovery={"structure": dict(CFG)})
        self.addCleanup(d.close)
        head = d.sample.commit(stack_files(), "x")
        GRAPH.state["info"] = {"sha": head, "stale": False}
        c = d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        d.discovery.run(AVA, "mcp")
        d.discovery.join()
        got = mcp_call(c, "discover_status", {"project": AVA})["structure"]
        self.assertEqual((got["mismatch"], got["graph_sha"], got["graph_status"]), (False, head, "ok"))

    def test_evaluators_list_the_evaluated_and_the_unbound_rules_each_with_a_state(self):
        s = self.tool("discover_status", {"project": AVA})["structure"]
        by = {e["rule_id"]: e for e in s["evaluators"]}
        self.assertEqual(by["ARCH-003"]["state"], "evaluated")
        self.assertEqual(by["ARCH-015"]["state"], "not-bound")
        self.assertEqual(by["ARCH-015"]["reason"], "no evaluator for this rule in bindings.yaml")

    def test_not_evaluated_is_not_bound_partial_and_host_and_never_an_evaluated_rule(self):
        s = self.tool("discover_status", {"project": AVA})["structure"]
        missing = {r["rule_id"]: r["state"] for r in s["not_evaluated"]}
        self.assertEqual(missing["ARCH-015"], "not-bound")
        self.assertEqual(missing["ARCH-009"], "partial")
        self.assertEqual(missing["ARCH-004"], "host")
        self.assertNotIn("ARCH-003", missing)
        self.assertNotIn("ARCH-010", missing)
        self.assertEqual(len(s["not_evaluated"]), len({r["rule_id"] for r in s["not_evaluated"]}))

    def test_a_rule_nobody_evaluates_is_not_counted_as_done_in_the_findings_and_coverage(self):
        cov = {r["rule_id"]: r["state"] for r in self.get(f"/api/projects/{AVA}/summary").json()["coverage"]["rules"]}
        for rule in ("ARCH-015", "ARCH-004", "ARCH-006"):
            self.assertNotEqual(cov.get(rule), "passed", rule)

    def test_there_is_no_host_part_before_the_host_sent_one(self):
        self.assertIsNone(self.tool("discover_status", {"project": AVA})["structure"]["host"])

    def test_a_discovery_without_a_structure_has_no_block_not_an_empty_one(self):
        d = DiscoEnv(discovery={"structure": {**CFG, "enabled": False}})
        self.addCleanup(d.close)
        d.sample.commit(stack_files(), "x")
        c = d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        d.discovery.run(AVA, "mcp")
        d.discovery.join()
        self.assertIsNone(mcp_call(c, "discover_status", {"project": AVA}).get("structure"))

    def test_the_ten_tools_are_the_same_ten(self):
        self.assertEqual(len(mcp_tools(self.c)), 10)


class DetailTest(Base):
    def test_the_page_gets_the_matrix_the_detail_the_recommendations_and_the_stack_decisions(self):
        s = self.detail()["structure"]
        self.assertEqual(s["matrix"]["roots"], ["server", "web"])
        self.assertEqual(s["detail"]["roots"], ["server", "web"])
        self.assertEqual(self.detail()["stack_decisions"], {})
        kinds = {r["kind"] for r in s["recommendations"]}
        self.assertLessEqual({"fix", "confirm-stack"}, kinds)

    def test_recommendations_are_computed_on_every_read_in_a_stable_order_and_hold_no_state(self):
        first = self.detail()["structure"]["recommendations"]
        self.assertEqual(self.detail()["structure"]["recommendations"], first)
        prios = [r["priority"] for r in first]
        self.assertEqual(prios, sorted(prios))
        self.assertEqual(first[0]["kind"], "fix")

    def test_a_rule_without_a_check_that_a_machine_could_have_gets_an_adopt_check_recommendation(self):
        """DESIGN 15.3: a rule with no evaluator is "not evaluated" with a recommendation `adopt-check`."""
        rules = {r["rule_id"] for r in self.detail()["structure"]["recommendations"] if r["kind"] == "adopt-check"}
        self.assertIn("ARCH-015", rules)

    def test_a_recommendation_to_adopt_a_check_is_not_made_for_a_rule_only_a_human_can_check(self):
        rules = {r["rule_id"] for r in self.detail()["structure"]["recommendations"] if r["kind"] == "adopt-check"}
        humans = {e["rule_id"] for e in self.detail()["structure"]["evaluators"] if e.get("human_only")}
        self.assertTrue(humans)
        self.assertEqual(rules & humans, set())


class PutHostTest(Base):
    def test_the_agent_key_may_send_the_host_part_and_the_get_shows_it(self):
        r = self.put(self.host_body())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["changed"])
        host = self.detail()["structure"]["host"]
        self.assertEqual((host["status"], host["tools"], host["runs"], host["duration_ms"]),
                         ("ok", {"semgrep": "1.183.0"}, [self.structure_run()["id"]], 1200))
        self.assertEqual(self.tool("discover_status", {"project": AVA})["structure"]["host"]["status"], "ok")

    def test_the_same_body_again_changes_nothing(self):
        first = self.put(self.host_body()).json()
        again = self.put(self.host_body()).json()
        self.assertEqual((again["changed"], again["host"]["received_at"]), (False, first["host"]["received_at"]))

    def test_a_different_body_replaces_it_and_keeps_the_earlier_one_in_the_history(self):
        self.put(self.host_body())
        self.d.clock.advance(seconds=30)
        r = self.put(self.host_body(status="partial", duration_ms=5)).json()
        self.assertTrue(r["changed"])
        self.assertEqual(r["host"]["status"], "partial")
        self.assertEqual([h["status"] for h in r["host"]["history"]], ["ok"])

    def test_another_commit_is_409_and_nothing_is_stored(self):
        r = self.put(self.host_body(commit="f" * 40))
        self.assertEqual(r.status_code, 409)
        self.assertIsNone(self.detail()["structure"]["host"])

    def test_a_run_that_does_not_exist_or_is_of_another_commit_is_422(self):
        self.assertEqual(self.put(self.host_body(runs=[99999])).status_code, 422)
        commit_as(self.d.sample, {"server/contexts/live/domain/n.py": ""}, "a@x.test")
        second = self.d.discovery.run(AVA, "mcp")
        self.d.discovery.join()
        self.assertEqual(self.put(self.host_body(), did=second["discovery_id"]).status_code, 409)  # the commit of the body is the first one
        self.assertEqual(self.put(self.host_body(commit=second["commit"]), did=second["discovery_id"]).status_code, 422)  # the run is of the first commit

    def test_malformed_bodies_are_422_with_the_field_named(self):
        for body, field in (([], "body"), (self.host_body(status="done"), "status"), (self.host_body(runs="1"), "runs"),
                            (self.host_body(runs=[True]), "runs"), (self.host_body(tools=[]), "tools"),
                            (self.host_body(tools={"a": 1}), "tools"), (self.host_body(duration_ms=-1), "duration_ms"),
                            (self.host_body(duration_ms=True), "duration_ms")):
            with self.subTest(field=field, body=str(body)[:60]):
                r = self.put(body)
                self.assertEqual(r.status_code, 422, r.text)
                self.assertIn(field, r.text)

    def test_an_unknown_discovery_and_an_unknown_project_are_404(self):
        self.assertEqual(self.put(self.host_body(), did=9999).status_code, 404)
        self.assertEqual(self.put(self.host_body(), project="ghost").status_code, 404)

    def test_a_foreign_origin_is_403_and_nothing_is_stored(self):
        r = self.put(self.host_body(), headers={**self.agent, "Origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertIsNone(self.detail()["structure"]["host"])

    def test_without_any_key_it_is_403(self):
        self.assertEqual(self.put(self.host_body(), headers={"X-Other": "1"}).status_code, 403)

    def test_the_settings_history_and_decisions_are_byte_identical_before_and_after(self):
        db = self.d.db(AVA)
        before = guarded(db)
        proposal = self.d.sql(AVA, "SELECT proposal_hash, proposal FROM discovery ORDER BY id")
        for body in (self.host_body(), self.host_body(status="error"), self.host_body(commit="f" * 40), self.host_body(runs=[99999])):
            self.put(body)
        self.assertEqual(guarded(db), before)
        self.assertEqual(self.d.sql(AVA, "SELECT proposal_hash, proposal FROM discovery ORDER BY id"), proposal)

    def test_the_put_changes_only_the_host_column_of_the_structure_row(self):
        cols = "discovery_id, engine, bindings_sha, graph_sha, graph_status, matrix_json, evaluators_json, detail_json, run_id"
        before = self.d.sql(AVA, f"SELECT {cols} FROM structure")
        self.put(self.host_body())
        self.assertEqual(self.d.sql(AVA, f"SELECT {cols} FROM structure"), before)

    def test_a_real_semgrep_run_of_the_host_arrives_with_the_put_and_the_get_shows_both_parts(self):
        """discovery -> the structure step -> a run of the suite discovery-semgrep through the ordinary route -> PUT -> GET."""
        sarif = (os.path.join(os.path.dirname(__file__), "testdata", "reports", "semgrep", "findings.sarif"))
        meta = {"suite": "discovery-semgrep", "tool": "semgrep", "format": "sarif", "branch": "dev", "commit": self.head,
                "dirty": False, "trigger": "agent", "tool_version": "1.183.0"}
        with open(sarif, "rb") as fh:
            r = self.c.post(f"/api/projects/{AVA}/runs", headers=self.agent, data={"meta": json.dumps(meta)},
                            files={"report": ("r.sarif", fh.read(), "application/octet-stream")})
        self.assertEqual(r.status_code, 200, r.text)
        semgrep_run = r.json()["run_id"]
        put = self.put(self.host_body(runs=[self.structure_run()["id"], semgrep_run]))
        self.assertEqual(put.status_code, 200, put.text)
        got = self.detail()
        self.assertEqual(got["structure"]["host"]["runs"], sorted([self.structure_run()["id"], semgrep_run]))
        self.assertTrue(got["structure"]["evaluators"])  # the structure part is still there next to the host part
        self.assertEqual(got["structure"]["run_id"], self.structure_run()["id"])


class StackDecisionTest(Base):
    KEY = "web:npm:react"

    def decide(self, key, body, headers=None):
        return self.c.post(f"/api/projects/{AVA}/stack/{key}/decision", headers=headers or self.d.HO, json=body)

    def test_the_agent_key_is_403_and_the_owner_session_is_200(self):
        self.assertEqual(self.decide(self.KEY, {"status": "confirmed"}, headers=self.agent).status_code, 403)
        self.assertEqual(self.d.sql(AVA, "SELECT COUNT(*) FROM stack_decision"), [(0,)])
        r = self.decide(self.KEY, {"status": "confirmed"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["component_key"], r.json()["status"]), (self.KEY, "confirmed"))

    def test_a_forged_owner_cookie_with_the_agent_key_is_403(self):
        r = self.decide(self.KEY, {"status": "confirmed"}, headers={**self.agent, "Cookie": "codeintel_owner=forged"})
        self.assertEqual(r.status_code, 403)

    def test_marking_a_component_wrong_needs_a_reason(self):
        for body in ({"status": "rejected"}, {"status": "rejected", "reason": "   "}):
            with self.subTest(body=body):
                self.assertEqual(self.decide(self.KEY, body).status_code, 422)
        r = self.decide(self.KEY, {"status": "rejected", "reason": "a dev dependency, not a framework"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.detail()["stack_decisions"][self.KEY]["status"], "rejected")
        self.assertEqual(self.detail()["stack_decisions"][self.KEY]["reason"], "a dev dependency, not a framework")

    def test_a_bad_status_or_body_is_422_and_a_component_not_in_the_stack_is_404(self):
        self.assertEqual(self.decide(self.KEY, {"status": "maybe"}).status_code, 422)
        self.assertEqual(self.decide(self.KEY, []).status_code, 422)
        self.assertEqual(self.decide(self.KEY, {"status": "confirmed", "reason": 5}).status_code, 422)
        self.assertEqual(self.decide("web:npm:ghost", {"status": "confirmed"}).status_code, 404)
        self.assertEqual(self.d.sql(AVA, "SELECT COUNT(*) FROM stack_decision"), [(0,)])

    def test_a_foreign_origin_is_refused_even_for_the_owner(self):
        r = self.decide(self.KEY, {"status": "confirmed"}, headers={**self.d.HO, "Origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_a_decision_is_replaced_by_the_next_one(self):
        self.decide(self.KEY, {"status": "rejected", "reason": "no"})
        self.decide(self.KEY, {"status": "confirmed"})
        self.assertEqual(self.detail()["stack_decisions"][self.KEY]["status"], "confirmed")
        self.assertEqual(self.d.sql(AVA, "SELECT COUNT(*) FROM stack_decision"), [(1,)])

    def test_a_decision_drops_the_recommendation_to_confirm_that_component_only(self):
        def left():
            return next(r["text"] for r in self.detail()["structure"]["recommendations"] if r["kind"] == "confirm-stack" and r["root"] == "web")
        self.assertIn("2", left())
        self.decide(self.KEY, {"status": "confirmed"})
        self.assertIn("1", left())
        self.decide("web:npm:vite", {"status": "confirmed"})
        self.assertFalse([r for r in self.detail()["structure"]["recommendations"] if r["kind"] == "confirm-stack" and r["root"] == "web"])

    def test_the_proposal_and_its_hash_of_the_next_discovery_do_not_change(self):
        before = self.d.sql(AVA, "SELECT proposal_hash, proposal FROM discovery WHERE status = 'ok' ORDER BY id DESC")[0]
        self.decide(self.KEY, {"status": "rejected", "reason": "no"})
        settings = guarded(self.d.db(AVA))
        commit_as(self.d.sample, {"docs/notes.md": "# a\n"}, "a@x.test")  # a doc: ignored by discovery, a new commit all the same
        out = self.d.discovery.run(AVA, "mcp")
        self.d.discovery.join()
        self.assertFalse(out["deduped"])
        after = self.d.sql(AVA, "SELECT proposal_hash, proposal FROM discovery WHERE status = 'ok' ORDER BY id DESC")[0]
        self.assertEqual(after, before)
        self.assertEqual(self.d.sql(AVA, "SELECT COUNT(*) FROM stack_decision"), [(1,)])
        self.assertNotEqual(settings, "")

    def test_the_decisions_of_one_project_do_not_reach_another(self):
        self.decide(self.KEY, {"status": "confirmed"})
        self.assertEqual(self.d.sql("demo", "SELECT COUNT(*) FROM stack_decision"), [(0,)])


if __name__ == "__main__":
    unittest.main()
