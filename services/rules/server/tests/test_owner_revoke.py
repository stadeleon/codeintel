"""Owner sessions ended and counted by the portal (services/portal, owner step through the single sign-in):

* ``POST /api/owner-revoke`` with ``Authorization: Bearer <owner key>`` drops EVERY owner session and every unused ticket;
  the portal calls it on logout, inside codeintel-net (the dev-proxy answers 403 for this path on the public site);
* ``GET /api/owner-sessions`` with the owner key answers ``{"sessions": n}``: a count, never an id;
* the agent key, an owner session cookie, no credential and a wrong key are all 403 (a wrong key feeds the wrong-key
  limit like the ticket endpoint); the guard alone with a fake monotonic clock, nothing sleeps.
"""
import unittest

from starlette.testclient import TestClient

from adapters.driving.auth import GATE_PATH, REVOKE_PATH, SESSIONS_PATH, SESSION_TTL_S, TokenGuard
from support import HOST, OWNER_COOKIE, OWNER_TOKEN, TOKEN, bearer
from test_owner_ticket import AGENT, FakeMonotonic, _inner, ask, login, session_of


class RevokeCase(unittest.TestCase):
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
        return self.c.get(GATE_PATH, headers={"Cookie": f"{OWNER_COOKIE}={sid}"})

    def revoke(self, **headers):
        return self.c.post(REVOKE_PATH, headers=headers)

    def count(self, **headers):
        return self.c.get(SESSIONS_PATH, headers=headers)


class RevokeTest(RevokeCase):
    def test_the_owner_key_ends_every_session_and_every_unused_ticket(self):
        a, b = self.session(), self.session()
        unused = ask(self.c).json()["ticket"]
        self.assertEqual((self.gate(a).status_code, self.gate(b).status_code), (204, 204))
        r = self.revoke(**bearer(OWNER_TOKEN))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"revoked_sessions": 2, "dropped_tickets": 1})
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual((self.gate(a).status_code, self.gate(b).status_code), (403, 403))
        self.assertEqual(login(self.c, unused).status_code, 403, "an unused ticket dies with the revoke")
        # a new owner step works again afterwards
        self.assertEqual(self.gate(self.session()).status_code, 204)

    def test_a_second_revoke_with_nothing_left_is_fine(self):
        self.assertEqual(self.revoke(**bearer(OWNER_TOKEN)).json(), {"revoked_sessions": 0, "dropped_tickets": 0})

    def test_the_agent_key_no_credential_and_an_owner_session_are_403(self):
        sid = self.session()
        for name, headers in (("agent key header", AGENT), ("agent key as bearer", bearer(TOKEN)), ("nothing", {}),
                              ("owner session cookie", {"Cookie": f"{OWNER_COOKIE}={sid}"}),
                              ("owner session + agent key", {**AGENT, "Cookie": f"{OWNER_COOKIE}={sid}"}),
                              ("wrong key", bearer("not-the-owner-key"))):
            with self.subTest(name):
                r = self.revoke(**headers)
                self.assertEqual(r.status_code, 403, r.text)
                self.assertNotIn(OWNER_TOKEN, r.text)
        self.assertEqual(self.gate(sid).status_code, 204, "none of them revoked anything")

    def test_only_post(self):
        for method in ("GET", "PUT", "DELETE"):
            with self.subTest(method=method):
                self.assertEqual(self.c.request(method, REVOKE_PATH, headers=bearer(OWNER_TOKEN)).status_code, 405)

    def test_wrong_keys_feed_the_limit_and_the_right_key_still_works(self):
        codes = [self.revoke(**bearer("wrong")).status_code for _ in range(12)]
        self.assertEqual(codes[:10], [403] * 10)
        self.assertEqual(codes[10:], [429, 429])
        self.assertEqual(self.revoke(**bearer(OWNER_TOKEN)).status_code, 200, "a valid key is never limited")


class SessionsTest(RevokeCase):
    def test_a_count_and_nothing_else(self):
        self.assertEqual(self.count(**bearer(OWNER_TOKEN)).json(), {"sessions": 0})
        sid = self.session()
        r = self.count(**bearer(OWNER_TOKEN))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"sessions": 1})
        self.assertNotIn(sid, r.text)
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_expired_sessions_are_not_counted(self):
        self.session()
        self.now.advance(SESSION_TTL_S + 1)
        self.assertEqual(self.count(**bearer(OWNER_TOKEN)).json(), {"sessions": 0})

    def test_the_agent_key_no_credential_and_an_owner_session_are_403(self):
        sid = self.session()
        for name, headers in (("agent key header", AGENT), ("agent key as bearer", bearer(TOKEN)), ("nothing", {}),
                              ("owner session cookie", {"Cookie": f"{OWNER_COOKIE}={sid}"})):
            with self.subTest(name):
                self.assertEqual(self.count(**headers).status_code, 403)

    def test_only_get(self):
        self.assertEqual(self.c.post(SESSIONS_PATH, headers=bearer(OWNER_TOKEN)).status_code, 405)


class WithoutAnOwnerKeyTest(unittest.TestCase):
    def test_both_endpoints_are_403_when_the_service_has_no_owner_key(self):
        c = TestClient(TokenGuard(_inner, TOKEN, owner_token=None, monotonic=FakeMonotonic()), base_url=HOST)
        self.assertEqual(c.post(REVOKE_PATH, headers=bearer("anything")).status_code, 403)
        self.assertEqual(c.get(SESSIONS_PATH, headers=bearer("anything")).status_code, 403)


if __name__ == "__main__":
    unittest.main()
