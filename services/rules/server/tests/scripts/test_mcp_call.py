"""<core>/bin/mcp-call.sh against a fake MCP server (no network: a curl shim routes every host to 127.0.0.1).

The fake speaks like Serena 2.x (measured 2026-12-19 on Serena 2.1.0 behind the proxy): every answer is an SSE event,
``initialize`` hands out an ``Mcp-Session-Id``, ``initial_instructions`` names a Serena session id in its text
(``Your Serena session id is `<id>`.``), and a tool whose input schema has ``session`` answers
``session / Field required`` without it.  The other services answer plain JSON and must get the params verbatim.
"""
import http.server
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

OVERLAY = Path("/overlay")
TOKEN = "agent-key-0123456789abcdef"

SESSION_SCHEMA = {"type": "object", "properties": {"project": {"type": "string"}, "session": {"type": "string"}},
                  "required": ["project", "session"]}
PLAIN_SCHEMA = {"type": "object", "properties": {"relative_path": {"type": "string"}}, "required": ["relative_path"]}
TOOLS = [{"name": "activate_project", "inputSchema": SESSION_SCHEMA},
         {"name": "get_symbols_overview", "inputSchema": PLAIN_SCHEMA},
         {"name": "initial_instructions", "inputSchema": {"type": "object", "properties": {}}}]


class Fake(http.server.BaseHTTPRequestHandler):
    calls = []            # (host, mcp-session-id, method, params)
    serena_ids = {}       # Mcp-Session-Id -> Serena session id
    instructions_without_id = False
    tools_list_empty = False
    instructions_empty = False   # Serena 2.1.0 sometimes answers a tools/call with 200, text/event-stream and 0 bytes
    counter = [0]

    def log_message(self, *a):
        pass

    def answer(self, payload, sse, extra=None):
        body = (f"event: message\ndata: {json.dumps(payload)}\n\n" if sse else json.dumps(payload) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        host = self.headers.get("Host", "").split(".")[0]
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sid = self.headers.get("Mcp-Session-Id")
        Fake.calls.append((host, sid, msg.get("method"), msg.get("params"), self.headers.get("X-Codeintel-Token")))
        sse = host == "serena"
        method, rid = msg.get("method"), msg.get("id")
        if method == "initialize":
            Fake.counter[0] += 1
            new = f"mcp-{Fake.counter[0]}"
            Fake.serena_ids[new] = f"s{Fake.counter[0]:07d}"
            return self.answer({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2025-06-18"}}, sse,
                               {"Mcp-Session-Id": new})
        if method == "notifications/initialized":
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if method == "tools/list":
            if Fake.tools_list_empty:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            return self.answer({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}, sse)
        name, args = msg["params"]["name"], msg["params"].get("arguments") or {}
        if name == "initial_instructions":
            if Fake.instructions_empty:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            text = "You are a professional coding agent.\n" + (
                "" if Fake.instructions_without_id else
                f"<session>\nYour Serena session id is `{Fake.serena_ids[sid]}`. Pass it as the `session` parameter.\n</session>\n")
            return self.answer({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}]}}, sse)
        schema = next((t["inputSchema"] for t in TOOLS if t["name"] == name), PLAIN_SCHEMA)
        if host == "serena" and "session" in schema["properties"]:
            if "session" not in args:
                text, err = (f"Error executing tool {name}: 1 validation error for applyArguments\nsession\n  Field required "
                             f"[type=missing, input_value={args!r}, input_type=dict]"), True
            else:
                text, err = f"activated with session {args['session']}", False
        else:
            text, err = f"ok {name} {json.dumps(args, sort_keys=True)}", False
        return self.answer({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}],
                                                                    "isError": err}}, sse)


class McpCallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(10)

    def setUp(self):
        Fake.calls.clear()
        Fake.instructions_without_id = False
        Fake.instructions_empty = False
        Fake.tools_list_empty = False
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ov = self.tmp / "ov"
        self.ov.mkdir()
        shutil.copytree(OVERLAY / "bin", self.ov / "bin")
        (self.ov / "secrets.env").write_text(f"CODEINTEL_PROXY_TOKEN={TOKEN}\n")
        os.chmod(self.ov / "secrets.env", 0o600)
        self.shim = self.tmp / "shim"
        self.shim.mkdir()
        self.curl_log = self.tmp / "curl.log"
        curl = self.shim / "curl"
        curl.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {self.curl_log}\n'
                        f'exec /usr/bin/curl --connect-to "::127.0.0.1:{self.port}" "$@"\n')
        curl.chmod(curl.stat().st_mode | stat.S_IEXEC)

    def mcp_call(self, *args):
        env = {"PATH": f"{self.shim}:/usr/local/bin:/usr/bin:/bin", "HOME": str(self.tmp), "CODEINTEL_DIR": str(self.ov),
               "TMPDIR": str(self.tmp)}
        return subprocess.run(["bash", str(self.ov / "bin/mcp-call.sh"), *args], capture_output=True, text=True, env=env,
                              cwd=str(self.tmp), timeout=60)

    def tool_calls(self, host=None):
        return [(h, sid, p) for h, sid, m, p, _ in Fake.calls if m == "tools/call" and (host is None or h == host)]

    def results(self, out):
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    # ---- Serena 2.x: the session argument --------------------------------------------------------------------------
    def test_a_serena_tool_that_needs_a_session_gets_the_id_serena_gave_this_mcp_session(self):
        r = self.mcp_call("serena", "tools/call", '{"name":"activate_project","arguments":{"project":"demo"}}')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Field required", r.stdout)
        calls = self.tool_calls("serena")
        self.assertEqual([p["name"] for _, _, p in calls], ["initial_instructions", "activate_project"])
        (_, sid1, _), (_, sid2, act) = calls
        self.assertEqual(sid1, sid2, "the id is asked for in the same MCP session that uses it")
        self.assertEqual(act["arguments"], {"project": "demo", "session": Fake.serena_ids[sid2]})
        res = self.results(r.stdout)
        self.assertEqual(len(res), 1, "only the caller's call is printed, not the helper calls")
        self.assertFalse(res[0]["result"]["isError"])

    def test_several_calls_in_one_run_share_one_lookup(self):
        r = self.mcp_call("serena", "tools/call", '{"name":"activate_project","arguments":{"project":"a"}}',
                          "tools/call", '{"name":"get_symbols_overview","arguments":{"relative_path":"x.py"}}',
                          "tools/call", '{"name":"activate_project","arguments":{"project":"b"}}')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        names = [p["name"] for _, _, p in self.tool_calls("serena")]
        self.assertEqual(names, ["initial_instructions", "activate_project", "get_symbols_overview", "activate_project"])
        self.assertEqual([m for _, _, m, _, _ in Fake.calls].count("tools/list"), 1)
        self.assertEqual([x["id"] for x in self.results(r.stdout)], [1, 2, 3], "ids follow the caller's calls")

    def test_a_tool_without_a_session_parameter_is_sent_verbatim_and_needs_no_lookup(self):
        r = self.mcp_call("serena", "tools/call", '{"name":"get_symbols_overview","arguments":{"relative_path":"x.py"}}')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.tool_calls("serena")
        self.assertEqual([p for _, _, p in calls], [{"name": "get_symbols_overview", "arguments": {"relative_path": "x.py"}}])

    def test_a_session_the_caller_passed_is_kept(self):
        r = self.mcp_call("serena", "tools/call", '{"name":"activate_project","arguments":{"project":"d","session":"mine"}}')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.tool_calls("serena")
        self.assertEqual([p for _, _, p in calls], [{"name": "activate_project", "arguments": {"project": "d", "session": "mine"}}])

    def test_a_call_without_arguments_gets_them(self):
        r = self.mcp_call("serena", "tools/call", '{"name":"activate_project"}')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, sid, act = self.tool_calls("serena")[-1]
        self.assertEqual(act["arguments"], {"session": Fake.serena_ids[sid]})

    def test_no_id_in_the_instructions_fails_loudly_and_sends_nothing_half_made(self):
        Fake.instructions_without_id = True
        r = self.mcp_call("serena", "tools/call", '{"name":"activate_project","arguments":{"project":"demo"}}')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("session", r.stderr)
        self.assertIn("id", r.stderr)
        self.assertNotIn("порожн", r.stderr, "an answer without an id is not called empty")
        self.assertEqual([p["name"] for _, _, p in self.tool_calls("serena")], ["initial_instructions"])

    def test_an_empty_answer_is_named_as_such_and_nothing_is_sent(self):
        """Measured 2026-12-19: Serena itself (not the proxy) now and then answers 200 with an empty event stream."""
        Fake.instructions_empty = True
        r = self.mcp_call("serena", "tools/call", '{"name":"activate_project","arguments":{"project":"demo"}}')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("порожн", r.stderr)
        self.assertEqual([p["name"] for _, _, p in self.tool_calls("serena")], ["initial_instructions"])

    def test_an_empty_tools_list_is_named_too_and_nothing_is_sent(self):
        Fake.tools_list_empty = True
        r = self.mcp_call("serena", "tools/call", '{"name":"activate_project","arguments":{"project":"demo"}}')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("порожн", r.stderr)
        self.assertEqual(self.tool_calls("serena"), [])

    # ---- the other services are untouched --------------------------------------------------------------------------
    def test_other_services_get_the_params_verbatim_and_no_helper_calls(self):
        for host in ("graph", "rules", "docs", "worklog"):
            with self.subTest(host=host):
                Fake.calls.clear()
                params = '{"name":"activate_project","arguments":{"project":"demo"}}'
                r = self.mcp_call(host, "tools/call", params)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual([m for _, _, m, _, _ in Fake.calls], ["initialize", "notifications/initialized", "tools/call"])
                self.assertEqual(Fake.calls[-1][3], json.loads(params))
                self.assertEqual(len(self.results(r.stdout)), 1)

    # ---- output and secrets ----------------------------------------------------------------------------------------
    def test_an_sse_answer_is_printed_once(self):
        r = self.mcp_call("serena", "tools/call", '{"name":"get_symbols_overview","arguments":{"relative_path":"x.py"}}')
        self.assertEqual(len(self.results(r.stdout)), 1, r.stdout)

    def test_the_token_travels_in_a_header_file_only(self):
        r = self.mcp_call("serena", "tools/call", '{"name":"activate_project","arguments":{"project":"demo"}}')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(all(tok == TOKEN for *_, tok in Fake.calls), "every request carries the agent key")
        for text in (r.stdout, r.stderr, self.curl_log.read_text()):
            self.assertNotIn(TOKEN, text)
        self.assertEqual([p for p in self.tmp.iterdir() if p.name.startswith("codeintel-")], [], "temp files are removed")


if __name__ == "__main__":
    unittest.main()
