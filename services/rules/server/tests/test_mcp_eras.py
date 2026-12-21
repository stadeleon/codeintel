"""Both MCP protocol eras on the one /mcp endpoint (spec 2026-07-28, SDK 2.x).

Clients of the handshake era (up to 2025-11-25, e.g. today's Claude Code) keep working: `initialize`, then requests.
Clients of 2026-07-28 send no handshake: `server/discover` or any request straight away, the version in the
MCP-Protocol-Version header and in params._meta. Same tools, same results, same token check (TokenGuard).
"""
import json
import unittest

from support import (LEGACY_VERSION, MODERN_VERSION, mcp_call, mcp_modern, mcp_modern_raw, mcp_rpc)
from test_mcp import EXPECTED_TOOLS
from world import World


class Eras(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def test_handshake_era_still_negotiates_2025_11_25(self):
        res = mcp_rpc(self.w.client, "initialize", {"protocolVersion": LEGACY_VERSION, "capabilities": {},
                                                    "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(res["result"]["protocolVersion"], LEGACY_VERSION)
        self.assertEqual(res["result"]["serverInfo"]["name"], "codeintel-rules")

    def test_modern_discover(self):
        res = mcp_modern(self.w.client, "server/discover")
        self.assertIn(MODERN_VERSION, res["result"]["supportedVersions"], res)
        self.assertEqual(res["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "codeintel-rules")
        self.assertIn("tools", res["result"]["capabilities"])

    def test_modern_tools_are_the_same_tools(self):
        modern = mcp_modern(self.w.client, "tools/list")["result"]["tools"]
        self.assertEqual({t["name"] for t in modern}, EXPECTED_TOOLS)
        legacy = mcp_rpc(self.w.client, "tools/list", rid=2)["result"]["tools"]
        key = lambda t: t["name"]  # noqa: E731
        self.assertEqual([(t["name"], t["inputSchema"]) for t in sorted(modern, key=key)],
                         [(t["name"], t["inputSchema"]) for t in sorted(legacy, key=key)])

    def test_modern_call_gives_the_legacy_answer(self):
        res = mcp_modern(self.w.client, "tools/call", {"name": "project_list", "arguments": {}})
        self.assertFalse(res["result"].get("isError"), res)
        self.assertEqual(json.loads(res["result"]["content"][0]["text"]), mcp_call(self.w.client, "project_list", {}))

    def test_modern_request_without_token_is_refused(self):
        r = mcp_modern_raw(self.w.client, "server/discover", token=False)
        self.assertEqual(r.status_code, 403, r.text)
        r = mcp_modern_raw(self.w.client, "tools/call", {"name": "project_list", "arguments": {}}, token=False)
        self.assertEqual(r.status_code, 403, r.text)

    def test_the_text_of_a_tool_error_reaches_the_caller_in_both_eras(self):
        # SDK 2.x hides the text of any exception but ToolError; the contract (mcp 1.x) is that an agent reads why
        legacy = mcp_call(self.w.client, "project_show", {"project": "ghost"}, expect_error=True)
        res = mcp_modern(self.w.client, "tools/call", {"name": "project_show", "arguments": {"project": "ghost"}})
        self.assertTrue(res["result"]["isError"], res)
        for era, text in (("legacy", legacy), ("modern", res["result"]["content"][0]["text"])):
            with self.subTest(era=era):
                self.assertIn("ghost", text)


if __name__ == "__main__":
    unittest.main()
