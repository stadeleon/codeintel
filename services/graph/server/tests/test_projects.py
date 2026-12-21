"""Project registry (projects.py) and the `project` parameter of the graph server (2026-11-21).

Run inside the graph image together with the other tests:
  docker run --rm --network none -v <overlay>/services/graph/server/tests:/opt/graph/tests:ro \
    --entrypoint python codeintel-graph:scip2kuzu-3 -m unittest discover -s /opt/graph/tests -v
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
sys.path.insert(0, SERVER)

import graph_mcp  # noqa: E402
import projects  # noqa: E402
from _reg import demo_block, data, other_block, registry  # noqa: E402

G1, G2, L2 = "a" * 40, "c" * 40, "d" * 40
# the neutral example registry the core ships (the real one lives in the private overlay and is checked there)
EXAMPLE_REGISTRY = os.path.join(SERVER, "..", "..", "..", "examples", "private", "codeintel-projects.yaml")


class Registry(unittest.TestCase):
    def bad(self, d: dict, field: str):
        with self.assertRaises(ValueError) as cm:
            projects.parse(d)
        self.assertIn(field, str(cm.exception))

    def test_valid(self):
        reg, default = registry(two=True)
        self.assertIsNone(default)    # no implicit project
        self.assertEqual(list(reg), ["demo", "other"])
        c = reg["demo"]
        self.assertEqual([s.name for s in c.services], ["api", "gateway", "worker", "frontend"])
        self.assertEqual(c.services[0].requirements, "requirements-lock.txt")   # default for scip-python
        self.assertEqual(c.suites, ("api", "gateway", "worker", "frontend", "e2e"))
        self.assertEqual(c.public()["serena"]["worktrees"], "/x/demo-projects/wt-*")
        self.assertIsNone(reg["other"].docs)

    def test_invalid_fields_are_named(self):
        d = data(); d["version"] = 2
        self.bad(d, "version")
        d = data(); d["default"] = "nope"
        self.bad(d, "default")
        d = data(); d["projects"]["Bad_Name"] = other_block()
        self.bad(d, "Bad_Name")
        d = data(); d["projects"]["demo"]["repo_path"] = "relative/path"
        self.bad(d, "projects.demo.repo_path")
        d = data(); d["projects"]["demo"]["graph"]["services"][1]["indexer"] = "ctags"
        self.bad(d, "projects.demo.graph.services[1].indexer")
        d = data(); d["projects"]["demo"]["graph"]["services"][1]["name"] = "a/b"
        self.bad(d, "projects.demo.graph.services[1].name")
        d = data(); d["projects"]["demo"]["graph"]["services"].append({"name": "api", "indexer": "scip-go"})
        self.bad(d, "повторюються")
        d = data(); d["projects"]["demo"]["docs"]["library"] = "docs"
        self.bad(d, "projects.demo.docs.library")
        d = data(); d["projects"]["demo"]["docs"]["options"] = "--x; rm -rf /"
        self.bad(d, "projects.demo.docs.options")
        d = data(); d["projects"]["demo"]["docs"]["libraries"] = ["fastapi"]
        self.bad(d, "projects.demo.docs.libraries")
        d = data(); d["projects"]["demo"]["graph"]["cleanup_registry"] = "../etc/passwd"
        self.bad(d, "projects.demo.graph.cleanup_registry")
        d = data(); d["projects"]["demo"]["branch"] = "-x"
        self.bad(d, "projects.demo.branch")
        d = data(); d["projects"]["demo"]["typo"] = 1
        self.bad(d, "невідомі поля")
        d = data(True); d["projects"]["other"]["repo_path"] = d["projects"]["demo"]["repo_path"]
        self.bad(d, "уже належить проєкту demo")
        self.bad({"version": 1, "projects": {}}, "projects")

    def test_resolve(self):
        reg, default = registry(two=True)
        with self.assertRaises(ValueError) as cm:                    # no default: omitting the project is an error
            projects.resolve(reg, default, None)
        self.assertIn("project is required; registered: demo, other", str(cm.exception))
        d = data(two=True); d["default"] = "other"                   # the key is still accepted when a registry sets it
        reg2, default2 = projects.parse(d)
        self.assertEqual(projects.resolve(reg2, default2, None).name, "other")
        self.assertEqual(projects.resolve(reg2, default2, "demo").name, "demo")
        self.assertEqual(projects.resolve(reg, default, "other").name, "other")
        with self.assertRaises(ValueError) as cm:
            projects.resolve(reg, default, "sample")
        self.assertIn("unknown project 'sample'", str(cm.exception))
        self.assertIn("demo, other", str(cm.exception))

    def test_which(self):
        reg, _ = registry(two=True)
        w = lambda p: projects.which(reg, p).name
        self.assertEqual(w("/x/demo-projects/demo-app"), "demo")
        self.assertEqual(w("/x/demo-projects/demo-app/api/app/"), "demo")
        self.assertEqual(w("/x/demo-projects/wt-DEMO-1"), "demo")          # serena.worktrees "wt-*"
        self.assertEqual(w("/x/demo-projects/wt-DEMO-1/frontend/src"), "demo")
        self.assertEqual(w("/y/other/sub/../x"), "other")                       # normalised
        for bad in ("/x/demo-projects/other-dir", "/x/demo-projects/demo-app2", "/y/other-wt-1",
                    "/y/wt-1", "/elsewhere"):                                  # other has no worktrees
            with self.assertRaises(ValueError, msg=bad):
                w(bad)
        with self.assertRaises(ValueError):
            w("relative/path")
        d = data(two=True); d["projects"]["other"]["serena"] = {"worktrees": "*"}
        d["projects"]["other"]["repo_path"] = "/x/demo-projects/o"   # a pattern that also fits a demo work tree
        amb, _ = projects.parse(d)
        with self.assertRaises(ValueError) as cm:
            projects.which(amb, "/x/demo-projects/wt-DEMO-1")
        self.assertIn("кільком", str(cm.exception))
        self.assertEqual(projects.which(amb, "/x/demo-projects/o/api").name, "other")   # checkout wins

    def test_cli_services(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            json.dump(data(two=True), fh)
        run = lambda *a: subprocess.run([sys.executable, os.path.join(SERVER, "projects.py"), fh.name, "services", *a],
                                        capture_output=True, text=True)
        r = run("demo")
        self.assertEqual((r.returncode, r.stdout.split()), (0, ["api", "gateway", "worker", "frontend"]), r.stderr)   # not extra_suites (e2e)
        self.assertEqual(run("nope").returncode, 1)

    def test_cli_no_default(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            json.dump(data(two=True), fh)
        run = lambda *a: subprocess.run([sys.executable, os.path.join(SERVER, "projects.py"), fh.name, *a],
                                        capture_output=True, text=True)
        r = run("default")
        self.assertEqual(r.returncode, 1)
        self.assertIn("немає типового", r.stderr)
        r = run("env")      # reindex.sh without --project
        self.assertEqual(r.returncode, 1)
        self.assertIn("project is required; registered: demo, other", r.stderr)
        self.assertEqual(run("names").stdout.split(), ["demo", "other"])

    def test_cli_which(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            json.dump(data(two=True), fh)
        run = lambda p: subprocess.run([sys.executable, os.path.join(SERVER, "projects.py"), fh.name, "which", p],
                                       capture_output=True, text=True)
        r = run("/x/demo-projects/wt-DEMO-9/api")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "demo"), r.stderr)
        r = run("/nowhere")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ПОМИЛКА", r.stderr)

    def test_example_registry_is_valid(self):
        # the example registry in git: valid, no default key, the services it documents
        if not os.path.exists(EXAMPLE_REGISTRY):
            self.skipTest("core tree not mounted (tests/ only): examples/private is outside services/graph/server")
        reg, default = projects.load(EXAMPLE_REGISTRY)
        self.assertIsNone(default)
        self.assertEqual(list(reg), ["demo"])
        self.assertEqual([s.name for s in reg["demo"].services], ["api", "web"])
        self.assertEqual(reg["demo"].branch, "main")
        self.assertEqual(reg["demo"].layout()["ts_services"], ["web"])

    def test_uv_lock_requirements(self):
        # a uv project: reindex.sh derives pinned requirements from uv.lock; projects.py passes the name
        # through as-is (P_SERVICES), and requirements stay forbidden for non-Python indexers
        d = data(two=True)
        d["projects"]["other"]["graph"]["services"] = [
            {"name": "server", "indexer": "scip-python", "requirements": "uv.lock"},
            {"name": "web", "indexer": "scip-typescript"}]
        reg, _ = projects.parse(d)
        self.assertEqual([(s.name, s.requirements) for s in reg["other"].services], [("server", "uv.lock"), ("web", "")])
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            json.dump(d, fh)
        r = subprocess.run([sys.executable, os.path.join(SERVER, "projects.py"), fh.name, "env", "other"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("P_SERVICES='server:scip-python:3g:uv.lock: web:scip-typescript:3g::'", r.stdout)
        d["projects"]["other"]["graph"]["services"][1]["requirements"] = "uv.lock"
        self.bad(d, "projects.other.graph.services[1].requirements")

    def test_python_minor(self):
        # a lock with wheels for one minor only (Sample: 3.11) pins the venv Python of scip-python;
        # reindex.sh reads it as the 5th field of P_SERVICES and picks the matching indexer image
        d = data(two=True)
        d["projects"]["other"]["graph"]["services"] = [
            {"name": "server", "indexer": "scip-python", "requirements": "uv.lock", "python": "3.11"},
            {"name": "web", "indexer": "scip-typescript"}]
        reg, _ = projects.parse(d)
        self.assertEqual([s.python for s in reg["other"].services], ["3.11", ""])
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            json.dump(d, fh)
        r = subprocess.run([sys.executable, os.path.join(SERVER, "projects.py"), fh.name, "env", "other"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("P_SERVICES='server:scip-python:3g:uv.lock:3.11 web:scip-typescript:3g::'", r.stdout)
        d["projects"]["other"]["graph"]["services"][0]["python"] = "3.9"
        self.bad(d, "projects.other.graph.services[0].python")
        d["projects"]["other"]["graph"]["services"][0]["python"] = "3.11"
        d["projects"]["other"]["graph"]["services"][1]["python"] = "3.11"
        self.bad(d, "projects.other.graph.services[1].python")

    def test_cli_env_and_override(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            json.dump(data(two=True), fh)    # JSON is YAML
        run = lambda *a: subprocess.run([sys.executable, os.path.join(SERVER, "projects.py"), fh.name, *a],
                                        capture_output=True, text=True)
        r = run("env", "demo")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("P_BRANCH=local", r.stdout)
        self.assertIn("P_SERVICES='api:scip-python:6g:requirements-lock.txt: gateway:scip-go:3g::", r.stdout)
        r = run("env", "nope")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown project 'nope'", r.stderr)
        self.assertEqual(run("names").stdout.split(), ["demo", "other"])
        ov = json.loads(run("compose-override").stdout.split("\n", 1)[1])
        vols = ov["services"]["codeintel-graph"]["volumes"]
        self.assertEqual([v["target"] for v in vols], ["/codeintel/repos/demo/git", "/codeintel/repos/other/git"])
        self.assertTrue(all(v["read_only"] and v["bind"]["create_host_path"] is False for v in vols))
        self.assertEqual(len(ov["services"]["codeintel-graph"]["environment"]["CGC_PROJECTS_SHA"]), 64)
        bad = copy.deepcopy(data()); bad["projects"]["demo"]["graph"]["services"] = []
        with open(fh.name, "w") as f2:
            json.dump(bad, f2)
        r = run("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ПОМИЛКА: projects.demo.graph.services", r.stderr)


class ProjectIsolation(unittest.TestCase):
    """Two projects: freshness, status and branch are read per project, never mixed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cg-proj-")
        self.saved = (graph_mcp.DB_ROOT, graph_mcp.REPOS_ROOT, graph_mcp.STATUS_ROOT, graph_mcp.REG)
        graph_mcp.DB_ROOT = os.path.join(self.tmp, "db")
        graph_mcp.REPOS_ROOT = os.path.join(self.tmp, "repos")
        graph_mcp.STATUS_ROOT = os.path.join(self.tmp, "status")
        graph_mcp.REG = registry(two=True)
        for name, cur, branch, local in (("demo", G1, "local", G1), ("other", G2, "main", L2)):
            for d in (os.path.join(graph_mcp.DB_ROOT, name), os.path.join(graph_mcp.STATUS_ROOT, name),
                      os.path.join(graph_mcp.REPOS_ROOT, name, "git", "refs", "heads")):
                os.makedirs(d, exist_ok=True)
            self._w(os.path.join(graph_mcp.DB_ROOT, name, "CURRENT"), cur)
            self._w(os.path.join(graph_mcp.REPOS_ROOT, name, "git", "refs", "heads", branch), local + "\n")
        # a `local` ref in the other repo must not be read: its branch is main
        self._w(os.path.join(graph_mcp.REPOS_ROOT, "other", "git", "refs", "heads", "local"), G2 + "\n")
        self._w(os.path.join(graph_mcp.STATUS_ROOT, "other", "status.json"),
                json.dumps({"consecutive_failures": 3, "last_error": "rc=1: boom"}))

    def tearDown(self):
        graph_mcp.DB_ROOT, graph_mcp.REPOS_ROOT, graph_mcp.STATUS_ROOT, graph_mcp.REG = self.saved

    def _w(self, p, s):
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(s)

    def test_freshness_per_project(self):
        c = graph_mcp._freshness(graph_mcp._project("demo"))
        o = graph_mcp._freshness(graph_mcp._project("other"))
        self.assertFalse(c["stale"])
        self.assertEqual(c["consecutive_failures"], 0)          # other's failures do not leak
        self.assertTrue(o["stale"])
        self.assertEqual(o["behind_local"]["sha"], L2)            # refs/heads/main, not refs/heads/local
        self.assertEqual(o["branch"], "main")
        self.assertIn("reindex failing: 3", o["reason"])
        self.assertIn("`main` is", graph_mcp._stale_warning(o))
        with self.assertRaises(ValueError) as cm:                 # no default project
            graph_mcp._project(None)
        self.assertIn("project is required; registered: demo, other", str(cm.exception))

    def test_project_list_and_show(self):
        lst = graph_mcp.project_list()
        self.assertNotIn("default", lst)
        self.assertEqual([(p["name"], p["graph_sha"], p["stale"]) for p in lst["projects"]],
                         [("demo", G1, False), ("other", G2, True)])
        sh = graph_mcp.project_show("other")
        self.assertEqual((sh["name"], sh["branch"], sh["freshness"]["stale"]), ("other", "main", True))
        with self.assertRaises(ValueError):
            graph_mcp.project_show()

    def test_unknown_project_is_an_error(self):
        for call in (lambda: graph_mcp.graph_info(project="nope"),
                     lambda: graph_mcp.tests_for_change(["x"], project="nope"),
                     lambda: graph_mcp.find_symbol("x", project="nope"),
                     lambda: graph_mcp.who_calls("x", project="nope"),
                     lambda: graph_mcp.callees("x", project="nope"),
                     lambda: graph_mcp.file_outline("x", project="nope"),
                     lambda: graph_mcp.cleanup_registry_for(project="nope"),
                     lambda: graph_mcp.cypher("RETURN 1", project="nope"),
                     lambda: graph_mcp.project_show("nope")):
            with self.assertRaises(ValueError) as cm:
                call()
            self.assertIn("unknown project 'nope'", str(cm.exception))

    def test_missing_project_is_an_error(self):
        for call in (lambda: graph_mcp.graph_info(), lambda: graph_mcp.find_symbol("x"), lambda: graph_mcp.who_calls("x"),
                     lambda: graph_mcp.callees("x"), lambda: graph_mcp.file_outline("x"),
                     lambda: graph_mcp.cypher("RETURN 1"), lambda: graph_mcp.tests_for_change(["x"]),
                     lambda: graph_mcp.cleanup_registry_for()):
            with self.assertRaises(ValueError) as cm:
                call()
            self.assertIn("project is required; registered: demo, other", str(cm.exception))

    def test_no_graph_names_the_project(self):
        os.remove(os.path.join(graph_mcp.DB_ROOT, "other", "CURRENT"))
        with self.assertRaises(RuntimeError) as cm:
            graph_mcp.file_outline("app/x.py", project="other")
        self.assertIn("--project other", str(cm.exception))

    def test_every_tool_takes_project(self):
        import inspect
        tools = ("graph_info", "find_symbol", "who_calls", "callees", "file_outline", "cypher",
                 "tests_for_change", "cleanup_registry_for", "project_show")
        for t in tools:
            sig = inspect.signature(getattr(graph_mcp, t))
            self.assertIn("project", sig.parameters, t)
            self.assertIsNone(sig.parameters["project"].default, t)


if __name__ == "__main__":
    unittest.main()
