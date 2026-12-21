"""The code graph as a source of usage weights (PLAN 2B, Task B6, DESIGN 15.2), through its MCP endpoint.

A fake MCP server (the real ``mcp`` package, MCPServer, streamable HTTP on loopback; no network) answers like codeintel-graph:
``graph_info(project)`` and ``cypher(query, limit, project) -> list[dict]`` (a list answer: one text block per row plus the
structured form). It records every call, so the tests can say that EVERY call carries ``project``, that the query folds to
directories inside the database, that an answer of exactly ``limit`` rows is reported as truncated, and that a graph which does
not answer is ``unavailable`` (the structure step then goes on with the imports alone).
"""
import threading
import time
import unittest
import urllib.request

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from adapters.driven.graph_mcp_client import McpGraph, file_references_query, references_query

PORT = 18821
URL = f"http://127.0.0.1:{PORT}/mcp"
CALLS: list[tuple[str, dict]] = []
STATE = {"info": {"sha": "a" * 40, "stale": False}, "refs": [], "file_refs": [], "fail": None}


def build_server() -> MCPServer:
    mcp = MCPServer("graph-double")

    @mcp.tool()
    def graph_info(project: str | None = None) -> dict:
        CALLS.append(("graph_info", {"project": project}))
        if STATE["fail"]:
            raise ToolError(STATE["fail"])
        return dict(STATE["info"])

    @mcp.tool()
    def cypher(query: str, limit: int = 200, project: str | None = None) -> list[dict]:
        CALLS.append(("cypher", {"project": project, "query": query, "limit": limit}))
        rows = STATE["file_refs"] if "FILE_REFERENCES" in query else STATE["refs"]
        return rows[:limit]

    return mcp


def setUpModule():
    server = uvicorn.Server(uvicorn.Config(build_server().streamable_http_app(), host="127.0.0.1", port=PORT, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:  # a condition with a bound, not a pause
        if server.started:
            break
        time.sleep(0.02)
    else:
        raise RuntimeError("the fake graph did not come up")
    globals()["SERVER"], globals()["THREAD"] = server, thread


def tearDownModule():
    SERVER.should_exit = True
    THREAD.join(10)


def row(src, dst, n):
    return {"src": src, "dst": dst, "n": n}


class GraphCase(unittest.TestCase):
    def setUp(self):
        CALLS.clear()
        STATE.update(info={"sha": "a" * 40, "stale": False}, refs=[], file_refs=[], fail=None)
        self.graph = McpGraph(URL)


class EveryCallNamesTheProjectTest(GraphCase):
    def test_info_and_both_queries_carry_the_project(self):
        STATE["refs"] = [row("web/src/contexts/a/", "web/src/contexts/b/", 3)]
        self.graph.info("sample")
        self.graph.uses("sample", 4, 2000)
        self.assertGreaterEqual(len(CALLS), 4)
        self.assertEqual({c[1]["project"] for c in CALLS}, {"sample"})
        self.assertEqual([c[0] for c in CALLS].count("cypher"), 2)  # REFERENCES and FILE_REFERENCES

    def test_a_different_project_is_asked_for_by_its_own_name(self):
        self.graph.uses("demo", 3, 100)
        self.assertEqual({c[1]["project"] for c in CALLS}, {"demo"})


class QueryShapeTest(GraphCase):
    def test_the_query_folds_to_directories_in_the_database_instead_of_returning_file_pairs(self):
        for query in (references_query(4), file_references_query(4)):
            with self.subTest(query=query[:40]):
                self.assertIn("regexp_extract", query)
                self.assertIn("count(*)", query)
                self.assertIn("{1,4}", query)  # the fold depth is in the query
                self.assertIn("external = false", query)  # references to libraries are not usage between directories

    def test_the_fold_depth_and_the_limit_reach_the_graph(self):
        self.graph.uses("sample", 5, 321)
        cypher = [c[1] for c in CALLS if c[0] == "cypher"]
        self.assertTrue(all("{1,5}" in c["query"] and c["limit"] == 321 for c in cypher))

    def test_the_two_queries_cover_references_and_file_references(self):
        self.graph.uses("sample", 2, 10)
        texts = [c[1]["query"] for c in CALLS if c[0] == "cypher"]
        self.assertTrue(any(":REFERENCES]" in t for t in texts))
        self.assertTrue(any(":FILE_REFERENCES]" in t for t in texts))


class AnswerTest(GraphCase):
    def test_folded_rows_become_directory_pairs_without_the_trailing_slash(self):
        STATE["refs"] = [row("web/src/contexts/a/", "web/src/contexts/b/", 3)]
        got = self.graph.uses("sample", 4, 2000)
        self.assertEqual((got.status, got.pairs), ("ok", {("web/src/contexts/a", "web/src/contexts/b"): 3}))
        self.assertEqual((got.sha, got.stale, got.reason), ("a" * 40, False, None))

    def test_the_two_kinds_of_edges_are_added_up(self):
        STATE["refs"] = [row("server/a/", "server/b/", 3)]
        STATE["file_refs"] = [row("server/a/", "server/b/", 4), row("server/b/", "server/c/", 1)]
        got = self.graph.uses("sample", 2, 2000)
        self.assertEqual(got.pairs, {("server/a", "server/b"): 7, ("server/b", "server/c"): 1})

    def test_a_row_with_an_empty_side_is_dropped(self):
        STATE["refs"] = [row("", "server/b/", 3), row("server/a/", "", 2), row("server/a/", "server/b/", 1)]
        self.assertEqual(self.graph.uses("sample", 2, 2000).pairs, {("server/a", "server/b"): 1})

    def test_an_empty_answer_is_ok_and_empty_not_unavailable(self):
        got = self.graph.uses("sample", 2, 2000)
        self.assertEqual((got.status, got.pairs), ("ok", {}))

    def test_the_commit_and_staleness_of_the_graph_are_reported(self):
        STATE["info"] = {"sha": "b" * 40, "stale": True}
        got = self.graph.uses("sample", 2, 2000)
        self.assertEqual((got.sha, got.stale), ("b" * 40, True))
        info = self.graph.info("sample")
        self.assertEqual((info.sha, info.stale), ("b" * 40, True))


class TruncationTest(GraphCase):
    def test_an_answer_of_exactly_limit_rows_is_truncated_never_complete(self):
        STATE["refs"] = [row(f"server/d{i}/", "server/x/", 1) for i in range(5)]
        got = self.graph.uses("sample", 2, 5)
        self.assertEqual(got.status, "truncated")
        self.assertIn("limit", got.reason)

    def test_one_row_fewer_than_limit_is_ok(self):
        STATE["refs"] = [row(f"server/d{i}/", "server/x/", 1) for i in range(4)]
        self.assertEqual(self.graph.uses("sample", 2, 5).status, "ok")

    def test_truncation_of_the_second_query_alone_is_enough(self):
        STATE["file_refs"] = [row(f"server/d{i}/", "server/x/", 1) for i in range(5)]
        self.assertEqual(self.graph.uses("sample", 2, 5).status, "truncated")

    def test_the_pairs_that_did_arrive_are_kept_in_a_truncated_answer(self):
        STATE["refs"] = [row(f"server/d{i}/", "server/x/", 1) for i in range(5)]
        self.assertEqual(len(self.graph.uses("sample", 2, 5).pairs), 5)


class UnavailableTest(GraphCase):
    def test_a_graph_that_does_not_listen_is_unavailable_with_a_reason_and_never_raises(self):
        got = McpGraph("http://127.0.0.1:1/mcp").uses("sample", 2, 2000)
        self.assertEqual((got.status, got.pairs), ("unavailable", {}))
        self.assertTrue(got.reason)
        self.assertTrue(got.reason.startswith("unreachable:"), got.reason)
        self.assertNotIn("ExceptionGroup", got.reason)

    def test_info_of_a_graph_that_does_not_listen_carries_the_classified_reason(self):
        info = McpGraph("http://127.0.0.1:1/mcp").info("sample")
        self.assertIsNone(info.sha)
        self.assertTrue(info.failure.startswith("unreachable:"), info.failure)
        self.assertNotIn("ExceptionGroup", info.failure)

    def test_a_project_the_graph_does_not_know_is_unavailable_not_a_crash(self):
        STATE["fail"] = "unknown project 'ghost'"
        got = self.graph.uses("ghost", 2, 2000)
        self.assertEqual(got.status, "unavailable")
        self.assertTrue(got.reason.startswith("failed:"), got.reason)
        self.assertIn("ghost", got.reason)  # the cause of the server is not hidden behind an ExceptionGroup

    def test_info_of_an_unknown_project_carries_the_cause_not_a_bare_none(self):
        STATE["fail"] = "unknown project 'ghost'"
        info = self.graph.info("ghost")
        self.assertIsNone(info.sha)
        self.assertTrue(info.failure.startswith("failed:") and "ghost" in info.failure, info.failure)

    def test_info_of_a_graph_that_answers_has_no_failure(self):
        self.assertIsNone(self.graph.info("sample").failure)


if __name__ == "__main__":
    unittest.main()


class ExplainFailureTest(unittest.TestCase):
    """The reason shown on the page: a class (unreachable, timeout, auth, not-found, server-error, failed) and the real cause, even
    when the MCP client wraps it in an ExceptionGroup of a task group."""

    @staticmethod
    def http_error(status):
        import httpx
        request = httpx.Request("POST", "http://graph/mcp")
        return httpx.HTTPStatusError("bad", request=request, response=httpx.Response(status, request=request))

    def explain(self, exc):
        from adapters.driven.graph_mcp_client import explain_failure
        return explain_failure(exc)

    def test_a_refused_connection_is_unreachable_even_inside_nested_exception_groups(self):
        import httpx
        exc = ExceptionGroup("unhandled errors in a TaskGroup", [ExceptionGroup("inner", [httpx.ConnectError("refused")])])
        out = self.explain(exc)
        self.assertTrue(out.startswith("unreachable:"), out)
        self.assertIn("ConnectError", out)
        self.assertNotIn("TaskGroup", out)

    def test_a_timeout_is_a_timeout_with_the_limit(self):
        import asyncio
        for exc in (asyncio.TimeoutError(), ExceptionGroup("g", [TimeoutError("slow")])):
            with self.subTest(exc=type(exc).__name__):
                self.assertTrue(self.explain(exc).startswith("timeout:"))

    def test_http_401_and_403_are_auth(self):
        for status in (401, 403):
            with self.subTest(status=status):
                out = self.explain(ExceptionGroup("g", [self.http_error(status)]))
                self.assertTrue(out.startswith("auth:"), out)
                self.assertIn(str(status), out)

    def test_http_404_is_a_missing_endpoint(self):
        self.assertTrue(self.explain(self.http_error(404)).startswith("not-found:"))

    def test_other_http_statuses_are_a_server_error_with_the_status(self):
        out = self.explain(self.http_error(502))
        self.assertTrue(out.startswith("server-error:"), out)
        self.assertIn("502", out)

    def test_anything_else_is_failed_with_the_type_and_the_text_of_the_cause(self):
        out = self.explain(ExceptionGroup("g", [ValueError("unknown project 'ghost'")]))
        self.assertEqual(out, "failed: ValueError: unknown project 'ghost'")

    def test_the_text_of_a_cause_is_cut_so_a_page_never_shows_a_wall(self):
        self.assertLess(len(self.explain(ValueError("x" * 5000))), 300)


class RefusedByTheGraphTest(unittest.TestCase):
    """End to end: since mcp 2.x an HTTP 403 of the graph reaches the client as an MCPError without the status
    (-32603); the reason on the page must still say «auth» with the status, as it did with mcp 1.x."""

    def test_a_graph_that_answers_403_is_auth_with_the_status(self):
        from starlette.applications import Starlette
        from starlette.responses import PlainTextResponse
        from starlette.routing import Route

        def refuse(_request):
            return PlainTextResponse("forbidden", status_code=403)

        port = PORT + 2
        app = Starlette(routes=[Route("/mcp", refuse, methods=["GET", "POST", "DELETE"])])
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 30
        while not server.started:  # a condition with a bound, not a pause
            self.assertLess(time.monotonic(), deadline, "the refusing server did not come up")
            time.sleep(0.02)
        graph = McpGraph(f"http://127.0.0.1:{port}/mcp")
        got = graph.uses("sample", 2, 10)
        self.assertEqual(got.status, "unavailable")
        self.assertTrue(got.reason.startswith("auth:"), got.reason)
        self.assertIn("403", got.reason)
        info = graph.info("sample")
        self.assertTrue(info.failure.startswith("auth:"), info.failure)


class TestFilesAreNoUseTest(GraphCase):
    """DESIGN 15.2 (2B review): the usage weights leave out the files of tests, on BOTH ends of a reference and in BOTH queries."""

    EXCLUDE = r"^(?:.*/)?[^/]*\.test\.[^/]*$"

    def test_both_queries_filter_both_ends_when_an_exclusion_is_given(self):
        for query, columns in ((references_query(2, self.EXCLUDE), ("r.file", "b.file")), (file_references_query(2, self.EXCLUDE), ("f.path", "s.file"))):
            for column in columns:
                with self.subTest(column=column):
                    self.assertIn(f"NOT regexp_matches({column}, ", query)

    def test_without_an_exclusion_the_queries_are_as_before(self):
        self.assertNotIn("regexp_matches", references_query(2))
        self.assertNotIn("regexp_matches", file_references_query(2, ""))

    def test_the_exclusion_reaches_the_graph_in_every_call_and_a_quote_cannot_break_the_query(self):
        self.graph.uses("sample", 2, 50, "^a'b\\.test$")
        queries = [c[1]["query"] for c in CALLS if c[0] == "cypher"]
        self.assertEqual(len(queries), 2)
        self.assertTrue(all("regexp_matches" in q and "a\\'b" in q for q in queries), queries)


class TestFilesRegexTest(unittest.TestCase):
    def regex(self, spec=None):
        import re
        from domain.discovery.structure import test_files_regex
        from test_evaluators import SPEC
        return re.compile(test_files_regex(spec or SPEC))

    def test_files_of_the_testing_roles_match_and_code_does_not(self):
        rx = self.regex()
        for path in ("web/src/a/foo.test.ts", "web/src/a/foo.spec.tsx", "server/tests/test_x.py", "server/contexts/a/domain/test_y.py",
                     "web/e2e/x.ts", "helper/internal/a_test.go", "server/contexts/a/conftest.py", "web/src/a/testing/h.ts"):
            with self.subTest(path=path):
                self.assertTrue(rx.search(path), path)
        for path in ("web/src/a/foo.ts", "web/src/contexts/a/domain/latest.ts", "server/contexts/a/domain/contest.py", "web/src/a/testing_utils.ts"):
            with self.subTest(path=path):
                self.assertFalse(rx.search(path), path)

    def test_no_testing_role_gives_an_empty_regex_so_nothing_is_excluded(self):
        from domain.discovery.structure import StructureSpec, test_files_regex
        self.assertEqual(test_files_regex(StructureSpec()), "")
