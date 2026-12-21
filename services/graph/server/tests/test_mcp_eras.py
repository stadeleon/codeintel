"""Both MCP protocol eras on graph's /mcp (spec 2026-07-28, SDK 2.x), on the app `__main__` serves (http_app()).

Handshake era (up to 2025-11-25, e.g. today's Claude Code): `initialize`, then requests. 2026-07-28: no handshake,
the version in the MCP-Protocol-Version header and in params._meta (wire measured with the mcp 2.x client).
A real uvicorn on 127.0.0.1 in this process (the image has no test client); the token check is Caddy's, not the app's.
Run inside the graph image (see test_freshness.py).
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import uvicorn  # noqa: E402

import graph_mcp  # noqa: E402
from _reg import registry  # noqa: E402

LEGACY, MODERN = "2025-11-25", "2026-07-28"
META = {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {}}
TOOLS = {"project_list", "project_show", "graph_info", "find_symbol", "who_calls", "callees", "file_outline", "cypher",
         "tests_for_change", "cleanup_registry_for"}


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Eras(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = graph_mcp.REG
        graph_mcp.REG = registry()
        cls.port = _free_port()
        cls.server = uvicorn.Server(uvicorn.Config(graph_mcp.http_app(), host="127.0.0.1", port=cls.port,
                                                   log_level="warning"))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        deadline = time.time() + 20
        while not cls.server.started:
            if time.time() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(10)
        graph_mcp.REG = cls._saved

    def post(self, body: dict, headers: dict) -> dict:
        hdr = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/mcp", data=json.dumps(body).encode(), headers=hdr,
                                     method="POST")
        with urllib.request.urlopen(req, timeout=20) as r:
            text = r.read().decode()
        if "data:" in text:
            text = next(line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
        return json.loads(text)

    def legacy(self, method, params=None, rid=1):
        body = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            body["params"] = params
        return self.post(body, {"MCP-Protocol-Version": LEGACY} if method != "initialize" else {})

    def modern(self, method, params=None, rid=1):
        hdr = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
        if method == "tools/call":
            hdr["Mcp-Name"] = params["name"]
        return self.post({"jsonrpc": "2.0", "id": rid, "method": method, "params": dict(params or {}, _meta=META)}, hdr)

    def test_main_serves_this_app_stateless(self):
        self.assertTrue(graph_mcp.HTTP_OPTIONS["stateless_http"])
        self.assertEqual(graph_mcp.HTTP_OPTIONS["streamable_http_path"], "/mcp")

    def test_handshake_era_still_negotiates_2025_11_25(self):
        res = self.legacy("initialize", {"protocolVersion": LEGACY, "capabilities": {},
                                         "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(res["result"]["protocolVersion"], LEGACY)
        self.assertEqual(res["result"]["serverInfo"]["name"], "codeintel-graph")

    def test_modern_discover(self):
        res = self.modern("server/discover")
        self.assertIn(MODERN, res["result"]["supportedVersions"], res)
        self.assertEqual(res["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "codeintel-graph")

    def test_modern_tools_are_the_same_tools(self):
        modern = self.modern("tools/list")["result"]["tools"]
        legacy = self.legacy("tools/list", rid=2)["result"]["tools"]
        self.assertEqual({t["name"] for t in modern}, TOOLS)
        key = lambda t: t["name"]  # noqa: E731
        self.assertEqual([(t["name"], t["inputSchema"]) for t in sorted(modern, key=key)],
                         [(t["name"], t["inputSchema"]) for t in sorted(legacy, key=key)])

    def test_modern_call_gives_the_legacy_answer(self):
        args = {"name": "project_list", "arguments": {}}
        modern = self.modern("tools/call", args)["result"]
        legacy = self.legacy("tools/call", args, rid=3)["result"]
        self.assertFalse(modern.get("isError"), modern)
        got = json.loads(modern["content"][0]["text"])
        self.assertEqual(got, json.loads(legacy["content"][0]["text"]))
        self.assertEqual([p["name"] for p in got["projects"]], ["demo"])

    def test_the_text_of_a_tool_error_reaches_the_caller_in_both_eras(self):
        # SDK 2.x hides the text of any exception but ToolError; the contract (mcp 1.x) is that an agent reads why:
        # an unknown project is an error listing the projects
        args = {"name": "project_show", "arguments": {"project": "ghost"}}
        for era, res in (("legacy", self.legacy("tools/call", args, rid=4)), ("modern", self.modern("tools/call", args, rid=5))):
            with self.subTest(era=era):
                self.assertTrue(res["result"]["isError"], res)
                text = res["result"]["content"][0]["text"]
                self.assertIn("ghost", text)
                self.assertIn("demo", text)  # the projects of the registry are named


if __name__ == "__main__":
    unittest.main()
