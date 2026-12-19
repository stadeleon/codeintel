"""cards.py: the read-only status of every service, gathered over MCP (and the rules REST summary) with fakes."""
import asyncio
import json
import os
import tempfile
import time
import unittest

import httpx

import cards

TOKEN = "agent-token-for-card-tests"
DOMAIN = "codeintel.localhost"
UP = {"graph": "http://codeintel-graph:8811", "rules": "http://codeintel-rules:8814",
      "worklog": "http://codeintel-worklog:8813", "docs": "http://codeintel-docs:6280",
      "serena": "http://codeintel-serena:9121"}

GRAPH_INFO = {"project": "alpha", "stale": False, "branch": "dev", "sha": "0123456789abcdef0123", "built_at": "2026-01-02T03:04:05Z",
              "last_success_at": "2026-01-02T03:04:07Z", "consecutive_failures": 0, "last_error": None,
              "watcher_alive": True, "reason": "graph = dev", "behind_local": {"commits": 0, "sha": "x"}}
PROJECT_LIST = {"projects": [{"name": "alpha", "title": "Alpha", "branch": "dev", "stale": False, "docs_library": "alpha-docs"},
                             {"name": "beta", "title": "Beta", "branch": "main", "stale": True, "docs_library": None}]}
RULES_LIST = {"projects": [{"key": "alpha", "summary": {"critical": 2, "warning": 1, "note": 0, "unmapped": 0, "outside_profile": 0}}]}
RULES_FINDINGS = {"findings": [{"rule_id": "R-1", "severity": "critical", "path": "api", "message": "m1"}], "truncated": False}
RULES_SUMMARY = {"project": "alpha", "branch": "dev", "suites": [
    {"suite": "py", "run_id": 7, "status": "ok", "stale": False, "received_at": "2026-01-02T00:00:00+00:00",
     "counts": {"critical": 2, "warning": 0}},
    {"suite": "ts", "run_id": 9, "status": "tool_error", "stale": True, "received_at": "2026-01-03T00:00:00+00:00",
     "counts": {"critical": 0, "warning": 1}}]}
WORK_OPEN = {"rows": [{"id": 1, "tickets": ["A-1"], "status": "open"}]}
BUFFER = {"buffer_hours": 3.5, "done_hours": 10.0, "logged_hours": 6.5, "rows": [{"id": 1}, {"id": 2}]}
WORKLOG_PROJECTS = {"projects": [{"id": "alpha"}, {"id": "gamma"}]}
DOCS = "Indexed libraries:\n\n- alembic\n- alpha-docs\n- fastapi\n"
SERENA = ("Current configuration:\nSerena version: 2.1.0\nActive project: alpha\nLanguage server status: ready\n"
          "Available projects:\nalpha\nbeta\nActive context: ide\nActive modes: planning\n")


def text_result(payload, rid, is_error=False):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": is_error}}


class FakeServices:
    """A MockTransport handler for all five services; records requests; per-service failure switches."""

    def __init__(self):
        self.requests = []
        self.down = set()
        self.sse = set()
        self.tool_error = set()
        self.hang = set()        # services that accept the request and never answer (a hung service)

    def answer(self, svc, tool, args):
        if svc == "graph":
            return GRAPH_INFO if tool == "graph_info" else PROJECT_LIST
        if svc == "rules":
            return RULES_LIST if tool == "project_list" else RULES_FINDINGS
        if svc == "worklog":
            return {"work_list": WORK_OPEN, "buffer_summary": BUFFER, "project_list": WORKLOG_PROJECTS}[tool]
        if svc == "docs":
            return DOCS
        return SERENA

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        svc = request.url.host.replace("codeintel-", "")
        if svc in self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if svc in self.hang:
            async def never():
                await asyncio.sleep(3600)
            return never()           # MockTransport awaits a coroutine: the request hangs until it is cancelled
        if request.url.path.startswith("/api/"):
            return httpx.Response(200, json=RULES_SUMMARY)
        if request.method == "DELETE":
            return httpx.Response(200)
        body = json.loads(request.content)
        if body.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-06-18"}},
                                  headers={"mcp-session-id": f"sid-{svc}"})
        if "id" not in body:
            return httpx.Response(202)
        params = body["params"]
        msg = text_result(("boom: " + params["name"]) if svc in self.tool_error else
                          self.answer(svc, params["name"], params.get("arguments", {})), body["id"], svc in self.tool_error)
        if svc in self.sse:
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=f"event: message\ndata: {json.dumps(msg)}\n\n".encode())
        return httpx.Response(200, json=msg)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.registry = os.path.join(self.tmp.name, "registry.yaml")
        with open(self.registry, "w") as f:
            f.write("version: 1\nprojects:\n  alpha:\n    title: Alpha\n    repo_path: /x/a\n    branch: dev\n"
                    "  beta:\n    repo_path: /x/b\n    branch: main\n")
        self.fake = FakeServices()
        self.now = [1000.0]
        self.col = cards.Collector(TOKEN, DOMAIN, UP, self.registry, transport=httpx.MockTransport(self.fake),
                                   clock=lambda: self.now[0], ttl=20, timeout=2)

    def run_(self, coro):
        return asyncio.run(coro)


class StatusTest(Base):
    def test_every_card(self):
        st = self.run_(self.col.status("alpha"))
        self.assertEqual(st["project"], "alpha")
        c = st["cards"]
        g = c["graph"]
        self.assertTrue(g["ok"])
        self.assertEqual((g["stale"], g["sha"], g["branch"], g["watcher_alive"]), (False, "0123456789ab", "dev", True))
        r = c["rules"]
        self.assertTrue(r["ok"])
        self.assertEqual(r["counts"]["critical"], 2)
        self.assertEqual(r["new_critical"], 1)
        self.assertEqual([s["suite"] for s in r["suites"]], ["ts", "py"])      # most recent first
        self.assertEqual(r["suites"][0]["status"], "tool_error")
        w = c["worklog"]
        self.assertEqual((w["ok"], w["open"], w["buffer_hours"], w["rows"]), (True, 1, 3.5, 2))
        d = c["docs"]
        self.assertEqual(d["libraries"], ["alembic", "alpha-docs", "fastapi"])
        self.assertEqual((d["project_library"], d["project_library_indexed"]), ("alpha-docs", True))
        s = c["serena"]
        self.assertEqual((s["projects"], s["version"], s["language_server"]), (["alpha", "beta"], "2.1.0", "ready"))

    def test_requests_carry_the_token_and_the_public_host(self):
        self.run_(self.col.status("alpha"))
        for req in self.fake.requests:
            svc = req.url.host.replace("codeintel-", "")
            self.assertEqual(req.headers["x-codeintel-token"], TOKEN)
            self.assertEqual(req.headers["host"], f"{svc}.{DOMAIN}")
        self.assertTrue(all(r.method in ("GET", "POST", "DELETE") for r in self.fake.requests))
        calls = [json.loads(r.content)["params"]["name"] for r in self.fake.requests
                 if r.method == "POST" and json.loads(r.content).get("method") == "tools/call"]
        # read-only tools only
        self.assertTrue(set(calls) <= {"graph_info", "project_list", "findings", "work_list", "buffer_summary",
                                       "list_libraries", "get_current_config"}, calls)
        sessions = [r for r in self.fake.requests if r.method == "POST" and json.loads(r.content).get("method") == "tools/call"]
        self.assertTrue(all(r.headers.get("mcp-session-id", "").startswith("sid-") for r in sessions))

    def test_one_service_down_leaves_the_others(self):
        self.fake.down.add("rules")
        self.fake.tool_error.add("docs")
        c = self.run_(self.col.status("alpha"))["cards"]
        self.assertFalse(c["rules"]["ok"])
        self.assertIn("rules", c["rules"]["error"])
        self.assertFalse(c["docs"]["ok"])
        self.assertIn("boom", c["docs"]["error"])
        self.assertTrue(c["graph"]["ok"] and c["worklog"]["ok"] and c["serena"]["ok"])
        self.assertNotIn(TOKEN, json.dumps(c))

    def test_event_stream_answers(self):
        self.fake.sse.update({"graph", "serena"})
        c = self.run_(self.col.status("alpha"))["cards"]
        self.assertTrue(c["graph"]["ok"])
        self.assertEqual(c["serena"]["version"], "2.1.0")

    def test_worklog_without_the_project(self):
        c = self.run_(self.col.status("beta"))["cards"]
        self.assertTrue(c["worklog"]["ok"])
        self.assertFalse(c["worklog"]["tracked"])

    def test_cached_within_ttl(self):
        self.run_(self.col.status("alpha"))
        n = len(self.fake.requests)
        self.run_(self.col.status("alpha"))
        self.assertEqual(len(self.fake.requests), n)
        self.now[0] += 21
        self.run_(self.col.status("alpha"))
        self.assertGreater(len(self.fake.requests), n)


class ProjectsTest(Base):
    def test_the_registry_list_needs_no_network(self):
        ps = self.run_(self.col.projects())
        self.assertEqual([p["key"] for p in ps], ["alpha", "beta"])
        self.assertEqual(ps[0]["title"], "Alpha")
        self.assertEqual(ps[1]["title"], "beta")         # no title: the key
        self.assertEqual(self.fake.requests, [], "with a registry the project list asks no service")

    def test_freshness_comes_with_the_status_inside_its_budget(self):
        st = self.run_(self.col.status("alpha"))
        self.assertEqual(st["freshness"], {"alpha": False, "beta": True})

    def test_without_a_registry_file_the_graph_list_is_used(self):
        os.remove(self.registry)
        ps = self.run_(self.col.projects())
        self.assertEqual([p["key"] for p in ps], ["alpha", "beta"])

    def test_graph_down_keeps_the_registry_list_and_no_freshness(self):
        self.fake.down.add("graph")
        self.assertEqual([p["key"] for p in self.run_(self.col.projects())], ["alpha", "beta"])
        self.assertEqual(self.run_(self.col.status("alpha"))["freshness"], {})

    def test_broken_registry_does_not_raise(self):
        with open(self.registry, "w") as f:
            f.write("projects: [unclosed\n")
        ps = self.run_(self.col.projects())
        self.assertEqual([p["key"] for p in ps], ["alpha", "beta"])   # from the graph


class BudgetTest(Base):
    """One budget for the whole page: the cards run at the same time; a service that does not answer in time becomes a
    «timeout» card and the others are kept. The budget is wall time (asyncio), so these tests use a short one."""

    BUDGET = 0.6

    def collector(self, **kw):
        return cards.Collector(TOKEN, DOMAIN, UP, self.registry, transport=httpx.MockTransport(self.fake),
                               clock=lambda: self.now[0], ttl=20, timeout=5, budget=self.BUDGET, **kw)

    def timed(self, coro):
        t = time.monotonic()
        out = self.run_(coro)
        return out, time.monotonic() - t

    def test_one_hung_service_is_a_timeout_card_and_the_rest_is_kept(self):
        self.fake.hang.add("serena")
        st, took = self.timed(self.collector().status("alpha"))
        self.assertLess(took, self.BUDGET + 0.5)
        s = st["cards"]["serena"]
        self.assertFalse(s["ok"])
        self.assertTrue(s.get("timeout"))
        self.assertIn("timeout", s["error"])
        for name in ("graph", "rules", "worklog", "docs"):
            self.assertTrue(st["cards"][name]["ok"], name)

    def test_every_service_hung_still_returns_within_the_budget(self):
        self.fake.hang.update({"graph", "rules", "worklog", "docs", "serena"})
        st, took = self.timed(self.collector().status("alpha"))
        self.assertLess(took, self.BUDGET + 0.5)
        self.assertTrue(all(c.get("timeout") for c in st["cards"].values()), st["cards"])
        self.assertEqual(st["freshness"], {})

    def test_the_cards_run_at_the_same_time(self):
        # each service answers after 0.4 s: one after the other that is 2 s and more, together about 0.4 s
        slow = FakeServices()
        real = slow.__call__

        def delayed(request):
            async def later():
                await asyncio.sleep(0.4)
                return real(request)
            return later() if json.loads(request.content or b"{}").get("method") == "tools/call" \
                or request.url.path.startswith("/api/") else real(request)
        col = cards.Collector(TOKEN, DOMAIN, UP, self.registry, transport=httpx.MockTransport(delayed),
                              clock=lambda: self.now[0], ttl=20, timeout=5, budget=3)
        st, took = self.timed(col.status("alpha"))
        self.assertTrue(all(c["ok"] for c in st["cards"].values()), st["cards"])
        self.assertLess(took, 1.6, "rules and worklog call two tools each: about 0.8 s, never the 2 s+ of a sequence")

    def test_a_timed_out_status_is_cached_like_any_other_and_recovers_when_it_expires(self):
        # cached for the TTL so that a hung service does not hold EVERY page load for the whole budget
        self.fake.hang.add("serena")
        col = self.collector()
        self.run_(col.status("alpha"))
        self.fake.hang.clear()
        st, took = self.timed(col.status("alpha"))
        self.assertTrue(st["cards"]["serena"].get("timeout"))
        self.assertLess(took, 0.2, "served from the cache")
        self.now[0] += 21
        self.assertTrue(self.run_(col.status("alpha"))["cards"]["serena"]["ok"])

    def test_the_default_budget_is_ten_seconds(self):
        self.assertEqual(cards.PAGE_BUDGET, 10)


if __name__ == "__main__":
    unittest.main()
