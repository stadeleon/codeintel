"""HTTPS behind the dev-proxy (the gaps of the last review): the proxy terminates TLS and tells the service with
``X-Forwarded-Proto: https`` (Caddy sets it itself and overwrites a client value).  Pinned here:

* the cookies are ``Secure`` exactly when the browser used https, and never otherwise;
* the Origin check compares ``<scheme the browser used>://<Host>``: an https page's own origin passes, a downgraded or
  foreign one is refused;
* the ticket exchange (``POST /api/owner-login``) sets ONLY the owner cookie (never the agent key), HttpOnly,
  SameSite=Strict.

Through the whole app; nothing sleeps.
"""
import unittest

from support import OWNER_COOKIE, OWNER_TOKEN, TICKET_PATH, TOKEN, bearer
from world import World

AGENT = {"X-Codeintel-Token": TOKEN}
AGENT_COOKIE = "codeintel_token"
HTTPS = {"X-Forwarded-Proto": "https"}
SETTINGS = {"profile": "none", "approaches": [], "facets": [], "dims": {}, "level": "strict"}
HOST_NAME = "rules.codeintel.localhost"
LOGOUT = "/api/owner-logout"


def cookies(response) -> dict[str, dict]:
    """``name -> {value, flags (lower-case), attrs}`` of every Set-Cookie header of the response."""
    out = {}
    for raw in response.headers.get_list("set-cookie"):
        first, *rest = [p.strip() for p in raw.split(";")]
        name, _, value = first.partition("=")
        flags = {p.lower() for p in rest if "=" not in p}
        attrs = {k.lower(): v for k, _, v in (p.partition("=") for p in rest if "=" in p)}
        out[name] = {"value": value, "flags": flags, "attrs": attrs}
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.c = self.w.client

    def ticket(self, **headers):
        r = self.c.post(TICKET_PATH, headers={**bearer(OWNER_TOKEN), **headers})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["ticket"]

    def login(self, **headers):
        r = self.c.post("/api/owner-login", json={"ticket": self.ticket()}, headers=headers)
        self.c.cookies.clear()
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def owner_headers(self, **extra):
        sid = cookies(self.login())[OWNER_COOKIE]["value"]
        return {**AGENT, "Cookie": f"{OWNER_COOKIE}={sid}", **extra}


class CookieSecureFlagTest(Base):
    def test_over_https_the_ticket_exchange_sets_only_the_owner_cookie_secure_httponly_samesite_strict(self):
        got = cookies(self.login(**HTTPS))
        self.assertEqual(set(got), {OWNER_COOKIE}, "the agent key is never put into a browser by the owner login")
        for name, c in got.items():
            self.assertIn("secure", c["flags"], name)
            self.assertIn("httponly", c["flags"], name)
            self.assertEqual(c["attrs"]["samesite"].lower(), "strict", name)
            self.assertEqual(c["attrs"]["path"], "/", name)
            self.assertEqual(int(c["attrs"]["max-age"]), 30 * 24 * 3600, name)

    def test_over_plain_http_the_owner_cookie_is_not_secure(self):
        got = cookies(self.login())
        self.assertEqual(set(got), {OWNER_COOKIE}, "the agent key is never put into a browser by the owner login")
        for name, c in got.items():
            self.assertNotIn("secure", c["flags"], name)
            self.assertIn("httponly", c["flags"], name)

    def test_the_owner_cookie_is_a_random_id_not_the_key(self):
        got = cookies(self.login(**HTTPS))
        self.assertNotIn(OWNER_TOKEN, got[OWNER_COOKIE]["value"])
        self.assertNotIn(TOKEN, got[OWNER_COOKIE]["value"])

    def test_the_forwarded_proto_value_is_case_insensitive_and_its_first_item_counts(self):
        for value, secure in (("HTTPS", True), ("https, http", True), (" https ", True), ("http, https", False), ("http", False),
                              ("ftp", False), ("", False), ("httpss", False)):
            got = cookies(self.login(**{"X-Forwarded-Proto": value}))
            self.assertEqual("secure" in got[OWNER_COOKIE]["flags"], secure, value)


    def test_the_agent_login_with_the_proxy_token_is_secure_over_https_and_sets_no_owner_cookie(self):
        r = self.c.get("/login", params={"token": TOKEN}, headers=HTTPS, follow_redirects=False)
        self.c.cookies.clear()
        got = cookies(r)
        self.assertEqual(set(got), {AGENT_COOKIE})
        self.assertIn("secure", got[AGENT_COOKIE]["flags"])
        plain = self.c.get("/login", params={"token": TOKEN}, follow_redirects=False)
        self.c.cookies.clear()
        self.assertNotIn("secure", cookies(plain)[AGENT_COOKIE]["flags"])

    def test_logging_out_over_https_deletes_the_owner_cookie_with_the_secure_flag(self):
        headers = self.owner_headers(**HTTPS, Origin=f"https://{HOST_NAME}")
        r = self.c.post(LOGOUT, headers=headers)
        self.assertEqual(r.status_code, 200, r.text)
        gone = cookies(r)[OWNER_COOKIE]
        self.assertEqual(gone["value"].strip('"'), "")
        self.assertIn("secure", gone["flags"])
        self.assertIn("httponly", gone["flags"])


class TicketExchangeSetsOnlyTheOwnerCookieTest(Base):
    def redeem(self, **headers):
        r = self.c.post("/api/owner-login", json={"ticket": self.ticket()}, headers=headers)
        self.c.cookies.clear()
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def test_the_owner_cookie_alone_opens_the_pages_without_any_header(self):
        sid = cookies(self.redeem(**HTTPS))[OWNER_COOKIE]["value"]
        header = {"Cookie": f"{OWNER_COOKIE}={sid}"}
        for path in ("/api/projects", "/api/session"):
            self.assertEqual(self.c.get(path, headers=header).status_code, 200, path)
        self.assertTrue(self.c.get("/api/session", headers=header).json()["owner"])

    def test_the_agent_cookie_alone_is_an_agent_and_not_an_owner(self):
        r = self.c.get("/login", params={"token": TOKEN}, follow_redirects=False)
        agent = cookies(r)[AGENT_COOKIE]["value"]
        self.c.cookies.clear()
        header = {"Cookie": f"{AGENT_COOKIE}={agent}"}
        self.assertEqual(self.c.get("/api/projects", headers=header).status_code, 200)
        self.assertFalse(self.c.get("/api/session", headers=header).json()["owner"])
        put = self.c.put("/api/projects/sample/settings", headers=header, json=SETTINGS)
        self.assertEqual(put.status_code, 403)

    def test_an_existing_agent_cookie_in_the_browser_is_not_touched_by_the_owner_login(self):
        r = self.c.post("/api/owner-login", json={"ticket": self.ticket()}, headers={"Cookie": f"{AGENT_COOKIE}={TOKEN}"})
        self.c.cookies.clear()
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(AGENT_COOKIE, cookies(r))
        self.assertNotIn(TOKEN, r.text + " ".join(r.headers.get_list("set-cookie")))

    def test_the_old_ticket_link_is_refused_with_a_hint_and_burns_nothing(self):
        t = self.ticket()
        r = self.c.get("/login", params={"ticket": t}, follow_redirects=False)
        self.assertEqual(r.status_code, 403)
        self.assertIn("open-page.sh", r.text)
        self.assertEqual(cookies(r), {})
        self.assertEqual(self.c.post("/api/owner-login", json={"ticket": t}).status_code, 200, "the ticket is still good")
        self.c.cookies.clear()


class OriginOverHttpsTest(Base):
    """Mutating requests: the browser's Origin must be the page's own ``<scheme>://<Host>``; the scheme is the one the
    browser used (``X-Forwarded-Proto``), not the one of the hop between the proxy and the service."""

    def put(self, headers):
        return self.c.put("/api/projects/sample/settings", headers=headers, json=SETTINGS)

    def test_the_https_origin_of_the_page_itself_passes_behind_the_proxy(self):
        headers = self.owner_headers(**HTTPS, Origin=f"https://{HOST_NAME}")
        r = self.put(headers)
        self.assertEqual(r.status_code, 200, r.text)

    def test_an_http_origin_on_an_https_page_is_a_downgrade_and_is_refused(self):
        headers = self.owner_headers(**HTTPS, Origin=f"http://{HOST_NAME}")
        r = self.put(headers)
        self.assertEqual((r.status_code, r.text), (403, "codeintel: bad origin"))

    def test_an_https_origin_when_the_request_came_over_http_is_refused(self):
        headers = self.owner_headers(Origin=f"https://{HOST_NAME}")
        self.assertEqual(self.put(headers).status_code, 403)

    def test_a_foreign_origin_is_refused_over_https_too(self):
        for origin in ("https://evil.example", f"https://{HOST_NAME}.evil.example", f"https://evil.example@{HOST_NAME}",
                       "null", "https://" + HOST_NAME + ":8443"):
            headers = self.owner_headers(**HTTPS, Origin=origin)
            self.assertEqual(self.put(headers).status_code, 403, origin)

    def test_a_request_without_an_origin_header_is_not_a_browser_form_and_passes(self):
        headers = self.owner_headers(**HTTPS)
        self.assertEqual(self.put(headers).status_code, 200)

    def test_plain_http_same_origin_still_passes(self):
        headers = self.owner_headers(Origin=f"http://{HOST_NAME}")
        self.assertEqual(self.put(headers).status_code, 200)

    def test_a_refused_origin_changes_nothing(self):
        before = self.c.get("/api/projects/sample/settings", headers=AGENT).json()
        self.put(self.owner_headers(**HTTPS, Origin="https://evil.example"))
        self.assertEqual(self.c.get("/api/projects/sample/settings", headers=AGENT).json(), before)

    def test_the_agent_key_with_a_foreign_origin_cannot_mutate_over_https_either(self):
        r = self.c.post("/api/projects/sample/runs", headers={**AGENT, **HTTPS, "Origin": "https://evil.example"}, json={})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.text, "codeintel: bad origin")

    def test_safe_methods_ignore_the_origin(self):
        r = self.c.get("/api/projects", headers={**AGENT, **HTTPS, "Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 200)

    def test_a_client_cannot_turn_a_forged_forwarded_proto_into_an_owner_session(self):
        r = self.c.post("/api/owner-login", json={"ticket": "not-a-ticket"}, headers=HTTPS)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(cookies(r), {})


if __name__ == "__main__":
    unittest.main()
