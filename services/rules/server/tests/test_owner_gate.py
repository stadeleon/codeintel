"""The owner gate of the guard (DESIGN 14.3), on the guard alone with a fake monotonic clock (nothing sleeps):

* ``GET /_auth/owner`` (the ``forward_auth`` target): 204 for a live owner session, 403 for anything else, 429 only for the
  wrong-key limit, which a valid session never feeds;
* an owner session never opens the MCP endpoint (it is a browser credential; MCP clients use the agent key header);
* ``POST /api/owner-login`` refuses a foreign Origin, and caps its body (413) however the size is announced.
"""
import unittest

from starlette.testclient import TestClient

from adapters.driving.auth import GATE_PATH, LOGIN_BODY_MAX, LOGIN_PATH, SESSION_TTL_S, TokenGuard
from support import HOST, OWNER_COOKIE, OWNER_TOKEN, TOKEN
from test_owner_ticket import AGENT, FakeMonotonic, _inner, ask, as_owner, login, session_of

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}


class GateCase(unittest.TestCase):
    def setUp(self):
        self.now = FakeMonotonic()
        self.guard = TokenGuard(_inner, TOKEN, owner_token=OWNER_TOKEN, monotonic=self.now)
        self.c = TestClient(self.guard, base_url=HOST)

    def session(self):
        r = login(self.c, ask(self.c).json()["ticket"])
        self.assertEqual(r.status_code, 200, r.text)
        self.c.cookies.clear()
        return session_of(r)

    def gate(self, sid):
        cookie = {"Cookie": f"{OWNER_COOKIE}={sid}"} if sid is not None else {}
        return self.c.get(GATE_PATH, headers=cookie)


class OwnerGateEndpointTest(GateCase):
    def test_a_valid_session_is_204_with_no_body(self):
        r = self.gate(self.session())
        self.assertEqual((r.status_code, r.content), (204, b""))

    def test_the_gate_reads_only_the_cookie_not_the_forwarded_uri_or_method(self):
        sid = self.session()
        r = self.c.get(GATE_PATH, headers={"Cookie": f"{OWNER_COOKIE}={sid}", "X-Forwarded-Uri": "/mcp", "X-Forwarded-Method": "DELETE"})
        self.assertEqual(r.status_code, 204)

    def test_no_cookie_and_a_forged_cookie_are_403(self):
        for sid in (None, "", "forged-id", OWNER_TOKEN, TOKEN):
            with self.subTest(sid=sid):
                self.now.advance(61)  # each case in a fresh rate window
                self.assertEqual(self.gate(sid).status_code, 403)

    def test_the_agent_key_alone_is_not_an_owner_session(self):
        self.assertEqual(self.c.get(GATE_PATH, headers=AGENT).status_code, 403)

    def test_an_expired_session_is_403(self):
        sid = self.session()
        self.now.advance(SESSION_TTL_S - 1)
        self.assertEqual(self.gate(sid).status_code, 204, "still alive just before the end of its 30 days")
        self.now.advance(2)
        self.assertEqual(self.gate(sid).status_code, 403)

    def test_a_session_ended_by_logout_is_403(self):
        sid = self.session()
        r = self.c.post("/api/owner-logout", headers=as_owner(sid))
        self.assertEqual(r.status_code, 200, r.text)
        self.c.cookies.clear()
        self.assertEqual(self.gate(sid).status_code, 403)

    def test_a_session_revoked_by_a_replayed_ticket_is_403(self):
        t = ask(self.c).json()["ticket"]
        first = login(self.c, t)
        self.c.cookies.clear()
        sid = session_of(first)
        self.assertEqual(self.gate(sid).status_code, 204)
        self.assertEqual(login(self.c, t).status_code, 403, "the second redemption")
        self.c.cookies.clear()
        self.assertEqual(self.gate(sid).status_code, 403, "the thief's session is gone")

    def test_ten_failures_a_minute_then_429(self):
        self.assertEqual([self.gate("forged").status_code for _ in range(10)], [403] * 10)
        self.assertEqual(self.gate("forged").status_code, 429)
        self.now.advance(61)
        self.assertEqual(self.gate("forged").status_code, 403, "a minute later the window is open again")

    def test_a_valid_session_is_still_204_while_the_limit_is_hit(self):
        sid = self.session()
        for _ in range(11):
            self.gate("forged")
        self.assertEqual(self.gate("forged").status_code, 429)
        self.assertEqual(self.gate(sid).status_code, 204)

    def test_a_valid_session_never_fills_the_limit(self):
        sid = self.session()
        for _ in range(50):
            self.assertEqual(self.gate(sid).status_code, 204)
        self.assertEqual(self.gate("forged").status_code, 403, "the first failure after 50 good calls is a plain 403")

    def test_the_gate_answer_leaks_no_key_or_session(self):
        sid = self.session()
        for r in (self.gate(sid), self.gate("forged")):
            blob = r.text + " ".join(f"{k}={v}" for k, v in r.headers.items())
            for secret in (OWNER_TOKEN, TOKEN, sid):
                self.assertNotIn(secret, blob)


class OwnerSessionNeverOpensMcpTest(GateCase):
    """The reviewer's mutation (`is_owner` without the /mcp exclusion) left 139 tests green: this class pins it."""

    def test_a_valid_owner_session_on_mcp_is_403_from_the_service(self):
        sid = self.session()
        for path in ("/mcp", "/mcp/", "/mcp/anything"):
            with self.subTest(path=path):
                r = self.c.post(path, headers={"Cookie": f"{OWNER_COOKIE}={sid}"}, json=INIT)
                self.assertEqual(r.status_code, 403, r.text)
                self.assertNotEqual(r.text, "inner", "the request must not reach the MCP app")

    def test_the_same_session_still_opens_the_pages(self):
        sid = self.session()
        r = self.c.get("/api/projects", headers={"Cookie": f"{OWNER_COOKIE}={sid}"})
        self.assertEqual((r.status_code, r.text), (200, "inner"))

    def test_the_agent_key_header_opens_mcp(self):
        r = self.c.post("/mcp", headers=AGENT, json=INIT)
        self.assertEqual((r.status_code, r.text), (200, "inner"))

    def test_an_owner_session_next_to_the_agent_header_is_the_agent_on_mcp(self):
        sid = self.session()
        r = self.c.post("/mcp", headers={**AGENT, "Cookie": f"{OWNER_COOKIE}={sid}"}, json=INIT)
        self.assertEqual(r.status_code, 200)


class OwnerLoginOriginTest(GateCase):
    def post(self, **headers):
        return self.c.post(LOGIN_PATH, json={"ticket": ask(self.c).json()["ticket"]}, headers=headers)

    def test_a_foreign_origin_is_refused_and_sets_no_cookie(self):
        for origin in ("https://evil.example", "null", f"http://{HOST.split('//')[1]}.evil.example", f"https://{HOST.split('//')[1]}"):
            with self.subTest(origin=origin):
                r = self.post(Origin=origin)
                self.assertEqual(r.status_code, 403, r.text)
                self.assertNotIn("set-cookie", r.headers)

    def test_a_refused_origin_does_not_burn_the_ticket(self):
        t = ask(self.c).json()["ticket"]
        self.assertEqual(self.c.post(LOGIN_PATH, json={"ticket": t}, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(self.c.post(LOGIN_PATH, json={"ticket": t}).status_code, 200)
        self.c.cookies.clear()

    def test_the_pages_own_origin_passes(self):
        self.assertEqual(self.post(Origin=HOST).status_code, 200)
        self.c.cookies.clear()

    def test_a_missing_origin_is_a_non_browser_client_and_passes(self):
        self.assertEqual(self.post().status_code, 200)
        self.c.cookies.clear()


class OwnerLoginBodyCapTest(GateCase):
    BIG = 1024 * 1024  # far over any sane cap for a body that holds one 43-character ticket

    def test_a_normal_ticket_still_logs_in(self):
        r = login(self.c, ask(self.c).json()["ticket"])
        self.assertEqual(r.status_code, 200, r.text)
        self.c.cookies.clear()

    def test_an_oversized_content_length_is_413_and_sets_no_cookie(self):
        r = self.c.post(LOGIN_PATH, content=b'{"ticket":"' + b"x" * self.BIG + b'"}', headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 413, r.text)
        self.assertNotIn("set-cookie", r.headers)

    def test_a_chunked_stream_over_the_cap_is_413(self):
        def chunks():
            yield b'{"ticket":"'
            for _ in range(self.BIG // 1024):
                yield b"x" * 1024
            yield b'"}'

        r = self.c.post(LOGIN_PATH, content=chunks(), headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 413, r.text)
        self.assertNotIn("set-cookie", r.headers)

    def test_an_oversized_body_does_not_burn_a_ticket_and_the_service_still_works(self):
        t = ask(self.c).json()["ticket"]
        self.c.post(LOGIN_PATH, content=b"x" * self.BIG, headers={"Content-Type": "application/json"})
        self.assertEqual(login(self.c, t).status_code, 200)
        self.c.cookies.clear()


class StaleCookieHintTest(GateCase):
    """A stale owner cookie (expired, revoked, forged) gets a 403 that says what to do, and nothing else."""

    def test_the_gate_403_tells_the_owner_to_run_open_page_with_owner(self):
        sid = self.session()
        self.c.post("/api/owner-logout", headers=as_owner(sid))
        self.c.cookies.clear()
        r = self.gate(sid)
        self.assertEqual(r.status_code, 403)
        self.assertIn("open-page.sh rules --owner", r.text)

    def test_the_hint_leaks_no_key_no_session_and_no_path_of_the_service(self):
        sid = self.session()
        self.now.advance(SESSION_TTL_S + 1)
        r = self.gate(sid)
        self.assertEqual(r.status_code, 403)
        blob = r.text + " ".join(f"{k}={v}" for k, v in r.headers.items())
        for secret in (OWNER_TOKEN, TOKEN, sid, "sample", "/data", "Traceback"):
            self.assertNotIn(secret, blob)
        self.assertNotIn("set-cookie", r.headers)

    def test_the_text_is_the_same_for_every_kind_of_stale_cookie(self):
        texts = set()
        for sid in ("forged", "", None):
            self.now.advance(61)
            texts.add(self.gate(sid).text)
        self.assertEqual(len(texts), 1, texts)


class OwnerLoginCapBoundaryTest(GateCase):
    def raw(self, body):
        return self.c.post(LOGIN_PATH, content=body, headers={"Content-Type": "application/json"})

    def test_a_body_exactly_at_the_cap_is_read_and_one_byte_more_is_413(self):
        pad = lambda n: b'{"ticket":"' + b"x" * (n - 13) + b'"}'
        self.assertEqual(len(pad(LOGIN_BODY_MAX)), LOGIN_BODY_MAX)
        self.assertEqual(self.raw(pad(LOGIN_BODY_MAX)).status_code, 403, "read, and refused as a wrong ticket")
        self.assertEqual(self.raw(pad(LOGIN_BODY_MAX + 1)).status_code, 413)

    def test_oversized_bodies_feed_the_wrong_key_limit_but_a_valid_ticket_still_works(self):
        t = ask(self.c).json()["ticket"]
        codes = [self.raw(b"x" * (LOGIN_BODY_MAX + 1)).status_code for _ in range(12)]
        self.assertEqual(codes[:10], [413] * 10)
        self.assertEqual(codes[10:], [429, 429])
        self.assertEqual(login(self.c, t).status_code, 200, "a right ticket is never limited")
        self.c.cookies.clear()

    def test_the_413_text_leaks_nothing_and_sets_no_cookie(self):
        r = self.raw(b"x" * (LOGIN_BODY_MAX + 1))
        self.assertEqual(r.status_code, 413)
        self.assertNotIn("set-cookie", r.headers)
        self.assertNotIn(OWNER_TOKEN, r.text)


if __name__ == "__main__":
    unittest.main()
