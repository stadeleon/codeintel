"""owner.py: the portal's client of the rules owner endpoints (ticket, revoke, session count), with a fake rules service.
The owner key travels only as ``Authorization: Bearer`` inside codeintel-net, never the agent key, never in an answer."""
import asyncio
import json
import unittest

import httpx

import owner

OWNER_KEY = "owner-key-for-portal-tests"
AGENT = "agent-key-for-portal-tests"
DOMAIN = "codeintel.localhost"
TICKET = "Tk-0123456789_abcdefghijABCDEFGHIJ-xyz012345"   # the shape of rules' token_urlsafe(32): 43 url-safe chars


class FakeRules:
    def __init__(self):
        self.requests = []
        self.down = False
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        if request.headers.get("authorization") != f"Bearer {OWNER_KEY}":
            return httpx.Response(403, text="codeintel: forbidden")
        if self.status != 200:
            return httpx.Response(self.status, text="nope")
        path = request.url.path
        if path == "/api/owner-ticket" and request.method == "POST":
            return httpx.Response(200, json={"ticket": TICKET, "expires_in": 60})
        if path == "/api/owner-revoke" and request.method == "POST":
            return httpx.Response(200, json={"revoked_sessions": 2, "dropped_tickets": 1})
        if path == "/api/owner-sessions" and request.method == "GET":
            return httpx.Response(200, json={"sessions": 3})
        return httpx.Response(404)


class OwnerClientTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRules()
        self.o = owner.RulesOwner("http://codeintel-rules:8814", DOMAIN, OWNER_KEY,
                                  transport=httpx.MockTransport(self.fake), timeout=2)

    def run_(self, coro):
        return asyncio.run(coro)

    def test_ticket_revoke_and_count(self):
        self.assertEqual(self.run_(self.o.ticket()), TICKET)
        self.assertEqual(self.run_(self.o.revoke()), {"revoked_sessions": 2, "dropped_tickets": 1})
        self.assertEqual(self.run_(self.o.sessions()), 3)
        for r in self.fake.requests:
            self.assertEqual(r.headers["authorization"], f"Bearer {OWNER_KEY}")
            self.assertNotIn("x-codeintel-token", r.headers)
            self.assertEqual(r.headers["host"], f"rules.{DOMAIN}")
            self.assertEqual(r.url.host, "codeintel-rules")
        self.assertEqual([(r.method, r.url.path) for r in self.fake.requests],
                         [("POST", "/api/owner-ticket"), ("POST", "/api/owner-revoke"), ("GET", "/api/owner-sessions")])

    def test_a_refusal_or_a_dead_service_raises_without_the_key(self):
        for setup in ("down", "500", "wrong-key"):
            with self.subTest(setup):
                fake = FakeRules()
                key = OWNER_KEY
                if setup == "down":
                    fake.down = True
                elif setup == "500":
                    fake.status = 500
                else:
                    key = "not-the-key"
                o = owner.RulesOwner("http://codeintel-rules:8814", DOMAIN, key, transport=httpx.MockTransport(fake))
                for call in (o.ticket, o.revoke, o.sessions):
                    with self.assertRaises(owner.OwnerError) as e:
                        self.run_(call())
                    self.assertNotIn(key, str(e.exception))

    def test_a_ticket_that_is_not_url_safe_is_refused(self):
        def odd(request):
            return httpx.Response(200, json={"ticket": "x y#z", "expires_in": 60})
        o = owner.RulesOwner("http://codeintel-rules:8814", DOMAIN, OWNER_KEY, transport=httpx.MockTransport(odd))
        with self.assertRaises(owner.OwnerError):
            self.run_(o.ticket())

    def test_login_url_keeps_the_ticket_in_the_fragment(self):
        self.assertEqual(owner.login_url(DOMAIN, "T-abc_123"), "https://rules.codeintel.localhost/login#ticket=T-abc_123")


if __name__ == "__main__":
    unittest.main()
