"""Both MCP protocol eras on the one /mcp endpoint (spec 2026-07-28, SDK 2.x).

Handshake era (up to 2025-11-25, e.g. today's Claude Code): `initialize`, then requests. 2026-07-28: no handshake,
the version in the MCP-Protocol-Version header and in params._meta (wire measured with the mcp 2.x client).
Same tools, same results, same token check.
"""
import json
import unittest

import test_app  # the module, not the class: an imported TestCase would be collected and run again here

LEGACY, MODERN = "2025-11-25", "2026-07-28"
ACCEPT = "application/json, text/event-stream"
META = {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {}}


def _json(r) -> dict:
    body = r.text
    if "data:" in body:
        return json.loads(next(line[5:].strip() for line in body.splitlines() if line.startswith("data:")))
    return r.json()


class Eras(unittest.TestCase):
    # the app of test_app.AppTest, without inheriting its tests (a subclass would run them all again)
    setUp = test_app.AppTest.setUp
    tearDown = test_app.AppTest.tearDown

    def legacy(self, method, params=None, rid=1):
        body = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            body["params"] = params
        r = self.c.post("/mcp", headers=dict(self.h, Accept=ACCEPT), json=body)
        self.assertEqual(r.status_code, 200, r.text)
        return _json(r)

    def modern_raw(self, method, params=None, token=True):
        hdr = {"Accept": ACCEPT, "MCP-Protocol-Version": MODERN, "Mcp-Method": method}
        if token:
            hdr.update(self.h)
        if method == "tools/call":
            hdr["Mcp-Name"] = params["name"]
        p = dict(params or {}, _meta=META)
        return self.c.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": p})

    def modern(self, method, params=None):
        r = self.modern_raw(method, params)
        self.assertEqual(r.status_code, 200, r.text)
        return _json(r)

    def test_handshake_era_still_negotiates_2025_11_25(self):
        res = self.legacy("initialize", {"protocolVersion": LEGACY, "capabilities": {},
                                         "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(res["result"]["protocolVersion"], LEGACY)
        self.assertEqual(res["result"]["serverInfo"]["name"], "codeintel-worklog")

    def test_modern_discover(self):
        res = self.modern("server/discover")
        self.assertIn(MODERN, res["result"]["supportedVersions"], res)
        self.assertEqual(res["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "codeintel-worklog")

    def test_modern_tools_are_the_same_tools(self):
        modern = self.modern("tools/list")["result"]["tools"]
        legacy = self.legacy("tools/list", rid=2)["result"]["tools"]
        key = lambda t: t["name"]  # noqa: E731
        self.assertEqual(len(modern), 20)
        self.assertEqual([(t["name"], t["inputSchema"]) for t in sorted(modern, key=key)],
                         [(t["name"], t["inputSchema"]) for t in sorted(legacy, key=key)])

    def test_modern_call_gives_the_legacy_answer(self):
        args = {"name": "project_list", "arguments": {}}
        modern = self.modern("tools/call", args)["result"]
        legacy = self.legacy("tools/call", args, rid=3)["result"]
        self.assertFalse(modern.get("isError"), modern)
        self.assertEqual(json.loads(modern["content"][0]["text"]), json.loads(legacy["content"][0]["text"]))

    def test_modern_request_without_token_is_refused(self):
        self.assertEqual(self.modern_raw("server/discover", token=False).status_code, 403)
        self.assertEqual(self.modern_raw("tools/call", {"name": "project_list", "arguments": {}}, token=False).status_code,
                         403)

    def test_the_text_of_a_tool_error_reaches_the_caller_in_both_eras(self):
        # SDK 2.x hides the text of any exception but ToolError; the contract (mcp 1.x) is that an agent reads why
        args = {"name": "work_start", "arguments": {"project": "demo", "tickets": [], "description": "x"}}
        for era, res in (("legacy", self.legacy("tools/call", args, rid=4)), ("modern", self.modern("tools/call", args))):
            with self.subTest(era=era):
                self.assertTrue(res["result"]["isError"], res)
                self.assertIn("потрібен щонайменше один тікет", res["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
