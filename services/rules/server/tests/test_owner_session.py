"""Two keys, two powers (owner session, 30.11.2026).

* the AGENT key (header ``X-Codeintel-Token`` or cookie ``codeintel_token``) reads everything and submits runs;
* the OWNER key goes only in ``Authorization: Bearer <key>`` to ``POST /api/owner-ticket``; the one-time ticket is burnt by ``POST /api/owner-login`` (the ticket reaches the page in the URL fragment) for the HttpOnly cookie ``codeintel_owner`` (a random session id); only that session may
  change settings, exceptions, the catalogue pin or delete results.  The agent key gets 403 ``owner_required`` there.
The owner key is never echoed by any response, never in a URL, and is not in MCP.  Ticket and session lifetimes: ``test_owner_ticket.py``.
"""
import contextlib
import io
import json
import logging
import re
import unittest

from starlette.testclient import TestClient

from support import HOST, OWNER_COOKIE, OWNER_TOKEN, TICKET_PATH, TOKEN, Env, bearer, mcp_call, mcp_tools, owner_session
from world import BASE_CASES, World, junit

FULL = {"profile": "microservices-ready", "approaches": ["ddd"], "facets": [], "dims": {}, "level": "strict"}
MUTATIONS = [
    ("PUT", "/api/projects/sample/settings", FULL),
    ("POST", "/api/projects/sample/overrides", {"rule_id": "DOC-001", "action": "disable", "reason": "legacy"}),
    ("DELETE", "/api/projects/sample/overrides/1", None),
    ("POST", "/api/projects/sample/catalogue-upgrade", {"version": 1}),
    ("DELETE", "/api/projects/sample/results", {"confirm": "sample"}),
]
AGENT_HEADER = {"X-Codeintel-Token": TOKEN}


class OwnerCase(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.w.override("DOC-001", "disable", reason="seed")  # id 1: DELETE .../overrides/1 has a real target
        self.w.post_run(junit([("m", "probe A", "fail")] + BASE_CASES))
        self.before = self.fingerprint()

    def fingerprint(self):
        s = self.w.settings.get("sample")
        return (s.selection.profile, s.selection.level, s.catalogue_version, len(s.overrides),
                len(self.w.runs()), len(self.w.settings.history("sample")))

    def send(self, method, path, body, **kw):
        return self.w.client.request(method, path, json=body, **kw)


class AgentKeyCannotChangeAnythingTest(OwnerCase):
    def test_the_agent_header_gets_403_owner_required_on_every_mutation_and_nothing_changes(self):
        for method, path, body in MUTATIONS:
            with self.subTest(method=method, path=path):
                r = self.send(method, path, body, headers=AGENT_HEADER)
                self.assertEqual(r.status_code, 403, r.text)
                self.assertEqual(r.json()["error"], "owner_required")
        self.assertEqual(self.fingerprint(), self.before)

    def test_the_agent_cookie_is_refused_the_same_way(self):
        with TestClient(self.w.env.app(), base_url=HOST, cookies={"codeintel_token": TOKEN}) as c:
            for method, path, body in MUTATIONS:
                with self.subTest(method=method, path=path):
                    r = c.request(method, path, json=body)
                    self.assertEqual((r.status_code, r.json()["error"]), (403, "owner_required"))
        self.assertEqual(self.fingerprint(), self.before)

    def test_the_refusal_comes_before_validation_and_before_the_project_is_looked_up(self):
        for path in ("/api/projects/ghost/settings", "/api/projects/sample/settings"):
            r = self.send("PUT", path, {"junk": True}, headers=AGENT_HEADER)
            self.assertEqual((r.status_code, r.json()["error"]), (403, "owner_required"), path)

    def test_a_wrong_owner_cookie_is_refused_even_next_to_the_agent_key(self):
        for method, path, body in MUTATIONS:
            with self.subTest(method=method, path=path):
                hdr = {**AGENT_HEADER, "Cookie": f"{OWNER_COOKIE}=not-the-owner-key"}
                r = self.send(method, path, body, headers=hdr)
                self.assertEqual((r.status_code, r.json()["error"]), (403, "owner_required"))
        self.assertEqual(self.fingerprint(), self.before)

    def test_a_wrong_owner_cookie_alone_authenticates_nothing(self):
        r = self.w.client.get("/api/projects", headers={"Cookie": f"{OWNER_COOKIE}=not-the-owner-key"})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("owner_required", r.text)

    def test_the_agent_key_as_the_owner_cookie_is_not_the_owner(self):
        hdr = {**AGENT_HEADER, "Cookie": f"{OWNER_COOKIE}={TOKEN}"}
        r = self.send("PUT", "/api/projects/sample/settings", FULL, headers=hdr)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.fingerprint(), self.before)

    def test_reads_and_run_submit_still_work_with_the_agent_key(self):
        for path in ("/api/projects", "/api/projects/sample/settings", "/api/projects/sample/summary", "/api/catalogue",
                     "/api/projects/sample/runs", "/api/projects/sample/findings"):
            with self.subTest(path=path):
                self.assertEqual(self.w.client.get(path, headers=AGENT_HEADER).status_code, 200)
        self.assertEqual(self.w.client.post("/api/projects/sample/settings/preview", headers=AGENT_HEADER, json=FULL).status_code, 200,
                         "a preview writes nothing, so the agent may ask for one")
        before = len(self.w.runs())
        r = self.w.post_run(junit([("m", "probe B", "fail")] + BASE_CASES))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(self.w.runs()), before + 1)
        out = mcp_call(self.w.client, "run_submit", {"project": "sample", "suite": "s", "branch": "dev",
                                                      "commit": self.w.main_commit, "dirty": False,
                                                      "findings": [{"rule_id": "SEC-002", "message": "x"}]})
        self.assertIn("run_id", out)

    def test_a_foreign_origin_is_refused_even_with_the_owner_session(self):
        r = self.send("PUT", "/api/projects/sample/settings", FULL, headers={**self.w.HO, "Origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertNotEqual(r.json() if r.headers.get("content-type", "").startswith("application/json") else {}, {"error": "owner_required"})
        self.assertEqual(self.fingerprint(), self.before)


class OwnerSessionTest(OwnerCase):
    def test_the_owner_session_changes_settings_and_history_says_by_owner(self):
        r = self.send("PUT", "/api/projects/sample/settings", FULL, headers=self.w.HO)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["level"], "strict")
        hist = [h for h in self.w.client.get("/api/projects/sample/settings", headers=AGENT_HEADER).json()["history"] if h["kind"] == "settings"]
        self.assertEqual(hist[-1]["by"], "owner")

    def test_every_mutation_works_with_the_owner_session(self):
        for method, path, body in MUTATIONS[:2]:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.send(method, path, body, headers=self.w.HO).status_code, 200)
        self.assertEqual(self.send("DELETE", "/api/projects/sample/overrides/1", None, headers=self.w.HO).status_code, 200)
        self.assertEqual(self.send("DELETE", "/api/projects/sample/results", {"confirm": "sample"}, headers=self.w.HO).status_code, 200)

    def test_the_ticket_login_sets_an_httponly_strict_cookie_with_a_session_id(self):
        t = self.w.client.post(TICKET_PATH, headers=bearer(OWNER_TOKEN)).json()["ticket"]
        r = self.w.client.post("/api/owner-login", json={"ticket": t})
        self.assertEqual(r.status_code, 200)
        cookie = r.headers["set-cookie"].lower()
        for part in (f"{OWNER_COOKIE}=", "httponly", "samesite=strict", "path=/"):
            self.assertIn(part, cookie)
        self.w.client.cookies.clear()

    def test_a_browser_that_redeemed_the_ticket_can_change_settings_without_any_header(self):
        with TestClient(self.w.env.app(), base_url=HOST) as c:
            t = c.post(TICKET_PATH, headers=bearer(OWNER_TOKEN)).json()["ticket"]
            c.post("/api/owner-login", json={"ticket": t})
            self.assertEqual(c.get("/api/session").json(), {"owner": True})
            self.assertEqual(c.put("/api/projects/sample/settings", json=FULL).status_code, 200)

    def test_a_wrong_ticket_sets_no_cookie_and_shows_the_login_page(self):
        for url in ("/login?ticket=wrong", "/login?ticket=", f"/login?ticket={OWNER_TOKEN}", f"/login?ticket={TOKEN}", "/login"):
            with self.subTest(url=url):
                r = self.w.client.get(url, follow_redirects=False)
                self.assertEqual(r.status_code, 403)
                self.assertNotIn("set-cookie", r.headers)

    def test_the_old_owner_link_is_gone_even_with_the_right_key(self):
        for key in (OWNER_TOKEN, TOKEN, "wrong"):
            with self.subTest(key=key):
                r = self.w.client.get(f"/login?owner={key}", follow_redirects=False)
                self.assertEqual(r.status_code, 403)
                self.assertNotIn("set-cookie", r.headers)

    def test_the_raw_owner_key_as_the_cookie_is_not_a_session(self):
        with TestClient(self.w.env.app(), base_url=HOST, cookies={OWNER_COOKIE: OWNER_TOKEN}) as c:
            self.assertEqual(c.get("/api/projects").status_code, 403, "it authenticates nothing")
            self.assertEqual(c.get("/api/session", headers=AGENT_HEADER).json(), {"owner": False})
            for method, path, body in MUTATIONS:
                with self.subTest(method=method, path=path):
                    r = c.request(method, path, json=body, headers=AGENT_HEADER)
                    self.assertEqual((r.status_code, r.json()["error"]), (403, "owner_required"))
        self.assertEqual(self.fingerprint(), self.before)

    def test_a_session_alone_reads_the_site_like_a_logged_in_user(self):
        with TestClient(self.w.env.app(), base_url=HOST) as c:
            hdr = owner_session(c)
            sid = hdr["Cookie"].split("=", 1)[1]
            c.cookies.set(OWNER_COOKIE, sid)
            self.assertEqual(c.get("/api/projects").status_code, 200)
            self.assertEqual(c.get("/p/sample").status_code, 200)

    def test_api_session_says_who_is_looking(self):
        self.assertEqual(self.w.client.get("/api/session", headers=AGENT_HEADER).json(), {"owner": False})
        self.assertEqual(self.w.client.get("/api/session", headers=self.w.HO).json(), {"owner": True})
        self.assertEqual(self.w.client.get("/api/session").status_code, 403, "no key, no answer")
        wrong = self.w.client.get("/api/session", headers={**AGENT_HEADER, "Cookie": f"{OWNER_COOKIE}=nope"})
        self.assertEqual(wrong.json(), {"owner": False})


class OwnerKeyIsNeverLeakedTest(OwnerCase):
    """The owner key is in exactly one place on the wire: the ``Authorization: Bearer`` request header to the ticket endpoint."""

    def test_not_in_mcp_tools_list_nor_in_any_tool_result(self):
        blob = json.dumps(mcp_tools(self.w.client))
        self.assertNotIn(OWNER_TOKEN, blob)
        for name, args in (("project_list", {}), ("project_show", {"project": "sample"}), ("catalogue_info", {}),
                           ("rule_get", {"id": "DOC-001"})):
            self.assertNotIn(OWNER_TOKEN, json.dumps(mcp_call(self.w.client, name, args)), name)

    def test_the_agent_cannot_read_it_back_through_any_page_or_api_answer(self):
        paths = ["/", "/catalogue", "/p/sample", "/p/sample/settings", "/api/projects", "/api/projects/sample/settings",
                 "/api/projects/sample/settings.yaml", "/api/session", "/api/catalogue", "/healthz", "/login", "/no/such/route",
                 "/static/common.js", "/static/shell.js"]
        for path in paths:
            with self.subTest(path=path):
                r = self.w.client.get(path, headers=AGENT_HEADER)
                blob = r.text + " ".join(f"{k}={v}" for k, v in r.headers.items())
                self.assertNotIn(OWNER_TOKEN, blob)

    def test_not_in_any_answer_of_the_login_flow_nor_in_the_refusals(self):
        c = self.w.client
        answers = [self.send(m, p, b, headers=AGENT_HEADER) for m, p, b in MUTATIONS]
        answers.append(c.post(TICKET_PATH, headers=bearer(OWNER_TOKEN)))  # the good answer carries only the ticket
        answers.append(c.post(TICKET_PATH, headers=bearer(OWNER_TOKEN + "x")))
        answers.append(c.get(TICKET_PATH))
        answers.append(c.get(f"/login?owner={OWNER_TOKEN}", follow_redirects=False))
        answers.append(c.get(f"/login?ticket={OWNER_TOKEN}", follow_redirects=False))
        answers.append(self.send("PUT", "/api/projects/sample/settings", FULL, headers={**AGENT_HEADER, "Cookie": f"{OWNER_COOKIE}=guess"}))
        t = c.post(TICKET_PATH, headers=bearer(OWNER_TOKEN)).json()["ticket"]
        answers.append(c.post("/api/owner-login", json={"ticket": t}))  # a good login: even its Set-Cookie has no key
        answers.append(c.post("/api/owner-login", json={"ticket": t}))  # the replay
        c.cookies.clear()
        for r in answers:
            self.assertNotIn(OWNER_TOKEN, r.text + " ".join(f"{k}={v}" for k, v in r.headers.items()))

    def test_the_session_cookie_is_a_random_id_not_the_key_or_the_ticket(self):
        c = self.w.client
        seen = []
        for _ in range(3):
            t = c.post(TICKET_PATH, headers=bearer(OWNER_TOKEN)).json()["ticket"]
            r = c.post("/api/owner-login", json={"ticket": t})
            sid = re.search(rf"{OWNER_COOKIE}=([^;]+)", r.headers["set-cookie"]).group(1)
            self.assertNotIn(OWNER_TOKEN, sid)
            self.assertNotEqual(sid, t)
            self.assertGreaterEqual(len(sid), 32)
            seen.append(sid)
            c.cookies.clear()
        self.assertEqual(len(set(seen)), 3, "a new random session each time")

    def test_nothing_logs_the_key_or_a_ticket_through_the_whole_flow(self):
        records, stream = [], io.StringIO()

        class Catch(logging.Handler):
            def emit(self, record):
                if not record.name.startswith("httpx"):  # the test client logs its own request URLs; the service is on trial
                    records.append(record.getMessage())

        root = logging.getLogger()
        handler, level = Catch(), root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                c = self.w.client
                t = c.post(TICKET_PATH, headers=bearer(OWNER_TOKEN)).json()["ticket"]
                c.post("/api/owner-login", json={"ticket": t})
                c.post("/api/owner-login", json={"ticket": t})
                c.post(TICKET_PATH, headers=bearer("wrong"))
                c.cookies.clear()
        finally:
            root.removeHandler(handler)
            root.setLevel(level)
        text = "\n".join(records) + stream.getvalue()
        self.assertNotIn(OWNER_TOKEN, text)
        self.assertNotIn(t, text, "a ticket is a credential for 60 s: it is not logged either")

    def test_a_report_script_never_needs_it_the_agent_key_is_what_ingest_takes(self):
        r = self.w.post_run(junit([("m", "probe C", "fail")] + BASE_CASES))
        self.assertEqual(r.status_code, 200)


class ConfigurationTest(unittest.TestCase):
    def test_the_owner_key_must_differ_from_the_agent_key(self):
        env = Env()
        self.addCleanup(env.close)
        env.owner_token = TOKEN
        with self.assertRaises(RuntimeError) as cm:
            env.app()
        self.assertIn("differ", str(cm.exception))

    def test_without_an_owner_key_settings_stay_read_only_for_everybody(self):
        env = Env()
        self.addCleanup(env.close)
        env.owner_token = None
        env.project_repo("sample")
        client = env.start(raise_server_exceptions=False)
        for headers in (Env.H, {**Env.H, "Cookie": f"{OWNER_COOKIE}={OWNER_TOKEN}"}, {**Env.H, "Cookie": f"{OWNER_COOKIE}="}):
            r = client.put("/api/projects/sample/settings", headers=headers, json=FULL)
            self.assertEqual(r.status_code, 403, r.text)
        for key in (OWNER_TOKEN, ""):  # no key is configured: no ticket is issued, whatever is sent
            self.assertEqual(client.post(TICKET_PATH, headers=bearer(key)).status_code, 403)
        self.assertEqual(client.get("/api/session", headers=Env.H).json(), {"owner": False})


if __name__ == "__main__":
    unittest.main()
