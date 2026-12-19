"""The owner ticket (cb6a29d, a460b5c): ``POST /api/owner-ticket`` with ``Authorization: Bearer <owner key>`` -> one-time ticket
(60 s) -> ``POST /api/owner-login`` (ticket from the URL fragment) -> HttpOnly session cookie (random id, 7 days since the portal owner step; 30 before, in memory); ``POST /api/owner-logout`` ends it.

Rules of a460b5c pinned here:
* the key travels ONLY as ``Authorization: Bearer`` (Caddy redacts that header in its log; a custom header it would print);
* a second redemption of a ticket inside its 60 s says «квиток уже використано — відкриту ним сесію скасовано» and revokes the
  session the first redemption opened;
* the key is checked FIRST and only requests with a WRONG key feed the rate limit: a valid key always gets a ticket.

Two layers.  Through the whole app (``World``): who may ask, replay, restart, logout.  Time-dependent rules (expiry, session TTL,
the rate window) on the guard itself with an injected monotonic clock (``TokenGuard(monotonic=...)``): nothing sleeps.
"""
import re
import unittest

from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient

from adapters.driving.auth import SESSION_TTL_S, TICKET_TTL_S, TokenGuard, owner_only
from support import HOST, OWNER_COOKIE, OWNER_TOKEN, TICKET_PATH, TOKEN, Env, bearer
from world import World

AGENT = {"X-Codeintel-Token": TOKEN}
USED = "квиток уже використано — відкриту ним сесію скасовано"
LOGOUT_PATH = "/api/owner-logout"
LOGIN_PATH = "/api/owner-login"
SETTINGS = {"profile": "none", "approaches": [], "facets": [], "dims": {}, "level": "strict"}


def ask(client, key=OWNER_TOKEN, **headers):
    return client.post(TICKET_PATH, headers={**bearer(key), **headers} if key is not None else headers)


def login(client, ticket, **headers):
    return client.post(LOGIN_PATH, json={"ticket": ticket}, headers=headers)


def session_of(response):
    m = re.search(rf"{OWNER_COOKIE}=([^;]+)", response.headers.get("set-cookie", ""))
    return m.group(1) if m else None


def as_owner(sid, **extra):
    return {**AGENT, "Cookie": f"{OWNER_COOKIE}={sid}", **extra}


class TicketEndpointTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.c = self.w.client

    def owner_put(self, sid):
        return self.c.put("/api/projects/sample/settings", headers=as_owner(sid), json=SETTINGS)

    def is_owner(self, sid):
        return self.c.get("/api/session", headers=as_owner(sid)).json()["owner"]

    def test_the_owner_key_as_a_bearer_token_gets_a_ticket_that_is_not_the_key(self):
        r = ask(self.c)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(set(body), {"ticket", "expires_in"})
        self.assertEqual(body["expires_in"], 60)
        self.assertGreaterEqual(len(body["ticket"]), 32)
        self.assertRegex(body["ticket"], r"^[A-Za-z0-9_-]+$", "url-safe: it goes into a link")
        self.assertNotIn(OWNER_TOKEN, r.text)
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_the_scheme_name_is_case_insensitive_like_http_says(self):
        for scheme in ("Bearer", "bearer", "BEARER"):
            with self.subTest(scheme=scheme):
                self.assertEqual(self.c.post(TICKET_PATH, headers={"Authorization": f"{scheme} {OWNER_TOKEN}"}).status_code, 200)

    def test_tickets_are_random_and_do_not_need_the_agent_key(self):
        a, b = ask(self.c).json()["ticket"], ask(self.c).json()["ticket"]
        self.assertNotEqual(a, b)

    def test_only_post_is_allowed(self):
        for method in ("GET", "PUT", "DELETE"):
            with self.subTest(method=method):
                self.assertEqual(self.c.request(method, TICKET_PATH, headers=bearer(OWNER_TOKEN)).status_code, 405)

    def test_nothing_but_the_owner_key_as_a_bearer_token_gets_a_ticket(self):
        cases = {  # callables on a client: only wrong keys feed the limiter (10 a minute), so the cases go in batches
            "agent key as a bearer": lambda c: ask(c, TOKEN),
            "agent header only": lambda c: ask(c, None, **AGENT),
            "agent header next to a wrong bearer": lambda c: ask(c, "wrong", **AGENT),
            "owner key in the agent header": lambda c: ask(c, None, **{"X-Codeintel-Token": OWNER_TOKEN}),
            "the old X-Codeintel-Owner header with the right key": lambda c: ask(c, None, **{"X-Codeintel-Owner": OWNER_TOKEN}),
            "agent cookie": lambda c: c.post(TICKET_PATH, headers={"Cookie": f"codeintel_token={TOKEN}"}),
            "no header at all": lambda c: ask(c, None),
            "empty bearer": lambda c: ask(c, ""),
            "the key under the Basic scheme": lambda c: c.post(TICKET_PATH, headers={"Authorization": f"Basic {OWNER_TOKEN}"}),
            "the key without a scheme": lambda c: c.post(TICKET_PATH, headers={"Authorization": OWNER_TOKEN}),
            "owner key with a suffix": lambda c: ask(c, OWNER_TOKEN + "x"),
            "owner key truncated": lambda c: ask(c, OWNER_TOKEN[:-1]),
            "owner key in the query": lambda c: c.post(f"{TICKET_PATH}?owner={OWNER_TOKEN}"),
            "owner key in the body": lambda c: c.post(TICKET_PATH, json={"owner": OWNER_TOKEN}),
            "owner key as a cookie": lambda c: c.post(TICKET_PATH, headers={"Cookie": f"{OWNER_COOKIE}={OWNER_TOKEN}"}),
        }
        client = None
        for i, (name, call) in enumerate(cases.items()):
            if i % 5 == 0:
                client = TestClient(self.w.env.app(), base_url=HOST)
            r = call(client)
            with self.subTest(name):
                self.assertEqual(r.status_code, 403, r.text)
                self.assertNotIn("ticket", r.text.lower().replace("forbidden", ""))

    # ---- one redemption per ticket; the second one revokes the first session ---------------------------------------------
    def test_a_ticket_logs_in_once_as_an_owner(self):
        t = ask(self.c).json()["ticket"]
        first = login(self.c, t)
        self.assertEqual(first.status_code, 200)
        self.assertNotIn("location", first.headers, "no redirect: the login page navigates itself")
        sid = session_of(first)
        self.assertIsNotNone(sid)
        self.c.cookies.clear()
        self.assertEqual(self.owner_put(sid).status_code, 200, "the session of the first redemption is an owner session")

    def test_a_replay_says_the_ticket_was_used_and_revokes_the_session_it_opened(self):
        t = ask(self.c).json()["ticket"]
        sid = session_of(login(self.c, t))
        self.c.cookies.clear()
        self.assertTrue(self.is_owner(sid))
        replay = login(self.c, t)
        self.assertEqual(replay.status_code, 403)
        self.assertIn(USED, replay.text)
        self.assertNotIn("set-cookie", replay.headers)
        self.assertFalse(self.is_owner(sid))
        r = self.owner_put(sid)
        self.assertEqual((r.status_code, r.json()["error"]), (403, "owner_required"), "the first session can no longer change settings")
        self.assertEqual(self.c.get("/api/projects", headers={"Cookie": f"{OWNER_COOKIE}={sid}"}).status_code, 403, "nor read alone")
        self.assertEqual(self.w.settings.get("sample").selection.level, "standard", "nothing was changed by the revoked session")

    def test_a_second_redeemer_who_saw_the_link_gets_no_session_and_ends_the_owners(self):
        t = ask(self.c).json()["ticket"]
        sid = session_of(login(self.c, t))  # the owner's browser comes first
        self.c.cookies.clear()
        with TestClient(self.w.env.app(), base_url=HOST) as elsewhere:  # an app that never issued it: just refused, says nothing
            r = login(elsewhere, t)
            self.assertEqual(r.status_code, 403)
            self.assertNotIn("використано", r.text)
        self.assertEqual(self.owner_put(sid).status_code, 200, "an unknown ticket elsewhere revoked nothing here")
        attacker = login(self.c, t)  # the one who saw the link comes second, on this app
        self.assertIn(USED, attacker.text)
        self.assertNotIn("set-cookie", attacker.headers)
        self.assertEqual(self.owner_put(sid).status_code, 403)

    def test_further_replays_keep_saying_so_and_never_log_in(self):
        t = ask(self.c).json()["ticket"]
        sid = session_of(login(self.c, t))
        self.c.cookies.clear()
        for _ in range(3):
            r = login(self.c, t)
            self.assertEqual(r.status_code, 403)
            self.assertIn(USED, r.text)
            self.assertNotIn("set-cookie", r.headers)
        self.assertEqual(self.owner_put(sid).status_code, 403)

    def test_a_replay_revokes_only_its_own_session(self):
        t1, t2 = ask(self.c).json()["ticket"], ask(self.c).json()["ticket"]
        s1, s2 = session_of(login(self.c, t1)), session_of(login(self.c, t2))
        self.c.cookies.clear()
        login(self.c, t1)
        self.assertEqual(self.owner_put(s1).status_code, 403)
        self.assertEqual(self.owner_put(s2).status_code, 200, "the other ticket's session is untouched")

    def test_a_garbage_or_unknown_ticket_revokes_nobody_and_does_not_say_used(self):
        sid = session_of(login(self.c, ask(self.c).json()["ticket"]))
        self.c.cookies.clear()
        for guess in ("garbage", "x" * 43, "", OWNER_TOKEN, TOKEN):
            r = login(self.c, guess)
            self.assertEqual(r.status_code, 403)
            self.assertNotIn("використано", r.text)
        self.assertEqual(self.owner_put(sid).status_code, 200)

    def test_a_ticket_unknown_to_this_app_is_refused_and_does_not_burn_it_here(self):
        t = ask(self.c).json()["ticket"]
        with TestClient(self.w.env.app(), base_url=HOST) as other:
            self.assertEqual(login(other, t).status_code, 403)
        self.assertEqual(login(self.c, t).status_code, 200, "the failed attempt elsewhere did not burn it here")
        self.c.cookies.clear()

    def test_a_ticket_is_not_a_credential_by_itself(self):
        t = ask(self.c).json()["ticket"]
        for headers in ({"X-Codeintel-Token": t}, {"Cookie": f"{OWNER_COOKIE}={t}"}, bearer(t)):
            with self.subTest(headers=list(headers)):
                self.assertEqual(self.c.get("/api/projects", headers=headers).status_code, 403)
        self.assertEqual(login(self.c, t).status_code, 200, "and none of those attempts used it up")
        self.c.cookies.clear()

    def test_the_key_never_authenticates_at_login(self):
        for value in (OWNER_TOKEN, TOKEN):
            self.assertEqual(login(self.c, value).status_code, 403)
            self.assertEqual(self.c.get("/login", params={"owner": value}, follow_redirects=False).status_code, 403)
            self.assertEqual(self.c.post(LOGIN_PATH, json={"owner": value}).status_code, 403)

    def test_the_session_cookie_is_a_random_id_with_a_7_day_lifetime(self):
        # 7 days for every owner session (owner's decision with the portal owner step; it was 30 days)
        r = login(self.c, ask(self.c).json()["ticket"])
        self.c.cookies.clear()
        sid = session_of(r)
        self.assertNotIn(OWNER_TOKEN, sid)
        self.assertIn(f"max-age={7 * 24 * 3600}", r.headers["set-cookie"].lower())
        self.assertEqual(SESSION_TTL_S, 7 * 24 * 3600)

    def test_a_restart_ends_every_session_and_ticket(self):
        t_open = ask(self.c).json()["ticket"]
        sid = session_of(login(self.c, ask(self.c).json()["ticket"]))
        self.c.cookies.clear()
        self.assertTrue(self.is_owner(sid))
        with TestClient(self.w.env.app(), base_url=HOST) as restarted:  # same data, same keys, fresh memory
            self.assertEqual(restarted.get("/api/session", headers=as_owner(sid)).json(), {"owner": False})
            self.assertEqual(login(restarted, t_open).status_code, 403)

    def test_a_new_owner_key_ends_the_old_sessions(self):
        sid = session_of(login(self.c, ask(self.c).json()["ticket"]))
        self.c.cookies.clear()
        self.w.env.owner_token = "a-new-owner-key"
        with TestClient(self.w.env.app(), base_url=HOST) as rotated:
            self.assertEqual(rotated.get("/api/session", headers=as_owner(sid)).json(), {"owner": False})
            self.assertEqual(ask(rotated, OWNER_TOKEN).status_code, 403, "the old key no longer asks")
            self.assertEqual(ask(rotated, "a-new-owner-key").status_code, 200)

    def test_two_sessions_live_side_by_side(self):
        a = session_of(login(self.c, ask(self.c).json()["ticket"]))
        b = session_of(login(self.c, ask(self.c).json()["ticket"]))
        self.c.cookies.clear()
        self.assertNotEqual(a, b)
        self.assertTrue(self.is_owner(a) and self.is_owner(b))

    def test_the_ticket_endpoint_needs_no_agent_key_but_everything_else_still_does(self):
        self.assertEqual(ask(self.c).status_code, 200)
        self.assertEqual(self.c.get("/api/projects").status_code, 403)

    def test_discovery_reset_is_not_an_owner_only_request_any_more(self):
        self.assertFalse(owner_only("POST", "/api/projects/sample/discovery/reset"))
        for method, path in (("PUT", "/api/projects/sample/settings"), ("POST", "/api/projects/sample/overrides"),
                             ("DELETE", "/api/projects/sample/overrides/3"), ("POST", "/api/projects/sample/catalogue-upgrade"),
                             ("DELETE", "/api/projects/sample/results")):
            self.assertTrue(owner_only(method, path), (method, path))

    def test_the_eight_owner_only_routes_are_exactly_these_three_of_them_new_since_discovery(self):
        routes = (("PUT", "/api/projects/sample/settings"), ("POST", "/api/projects/sample/overrides"),
                  ("DELETE", "/api/projects/sample/overrides/3"), ("POST", "/api/projects/sample/catalogue-upgrade"),
                  ("POST", "/api/projects/sample/settings/apply-discovery"),
                  ("POST", "/api/projects/sample/settings/reset-to-discovery"), ("DELETE", "/api/projects/sample/results"),
                  ("POST", "/api/projects/sample/stack/web:npm:react/decision"),
                  ("POST", "/api/projects/sample/stack/web:npm:@types/react/decision"))  # a key may hold a slash
        for method, path in routes:
            self.assertTrue(owner_only(method, path), (method, path))
        from adapters.driving.auth import _OWNER_ONLY

        self.assertEqual(len(_OWNER_ONLY), 8, "a new owner-only route needs a row here and a test of its own")
        for project in ("demo", "x"):
            self.assertTrue(owner_only("POST", f"/api/projects/{project}/settings/apply-discovery"))
            self.assertTrue(owner_only("POST", f"/api/projects/{project}/settings/reset-to-discovery"))

    def test_the_stack_decision_row_matches_only_a_post_of_that_shape(self):
        for method, path in (("GET", "/api/projects/sample/stack/web:npm:react/decision"), ("PUT", "/api/projects/sample/stack/web:npm:react/decision"),
                             ("POST", "/api/projects/sample/stack/web:npm:react"), ("POST", "/api/projects/sample/stack/decision"),
                             ("POST", "/api/projects/a/b/stack/x/decision/y")):
            self.assertFalse(owner_only(method, path), (method, path))

    def test_what_an_agent_may_do_with_discovery_is_not_owner_only(self):
        for method, path in (("GET", "/api/projects/sample/discoveries"), ("GET", "/api/projects/sample/discoveries/3"),
                             ("POST", "/api/projects/sample/discoveries"), ("GET", "/api/projects/sample/settings")):
            self.assertFalse(owner_only(method, path), (method, path))

    def test_the_owner_only_rows_match_the_method_and_the_whole_path(self):
        for method, path in (("GET", "/api/projects/sample/settings/apply-discovery"), ("PUT", "/api/projects/sample/settings/apply-discovery"),
                             ("POST", "/api/projects/sample/settings/apply-discovery/x"), ("POST", "/api/projects/sample/settings/reset-to-discovery/"),
                             ("POST", "/api/projects/a/b/settings/reset-to-discovery"), ("POST", "/api/projects/sample/settings/reset")):
            self.assertFalse(owner_only(method, path), (method, path))


class LogoutTest(unittest.TestCase):
    """``POST /api/owner-logout``: the owner session drops itself (server side) and the cookie; nobody else may call it."""

    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.c = self.w.client
        self.sid = session_of(login(self.c, ask(self.c).json()["ticket"]))
        self.c.cookies.clear()

    def test_the_owner_ends_their_session_and_the_cookie_is_deleted(self):
        r = self.c.post(LOGOUT_PATH, headers=as_owner(self.sid))
        self.assertEqual((r.status_code, r.json()), (200, {"ok": True}))
        cookie = r.headers["set-cookie"].lower()
        self.assertIn(f"{OWNER_COOKIE}=", cookie)
        self.assertTrue("max-age=0" in cookie or "expires=" in cookie, cookie)
        self.assertEqual(self.c.get("/api/session", headers=as_owner(self.sid)).json(), {"owner": False}, "dropped on the server")
        rr = self.c.put("/api/projects/sample/settings", headers=as_owner(self.sid), json=SETTINGS)
        self.assertEqual((rr.status_code, rr.json()["error"]), (403, "owner_required"))

    def test_the_agent_key_alone_cannot_log_the_owner_out(self):
        r = self.c.post(LOGOUT_PATH, headers=AGENT)
        self.assertEqual(r.status_code, 403)
        self.assertTrue(self.c.get("/api/session", headers=as_owner(self.sid)).json()["owner"], "the owner session is untouched")

    def test_the_agent_key_next_to_a_wrong_or_stolen_looking_cookie_cannot_either(self):
        for cookie in ("nope", "", OWNER_TOKEN, TOKEN):
            with self.subTest(cookie=cookie):
                self.assertEqual(self.c.post(LOGOUT_PATH, headers={**AGENT, "Cookie": f"{OWNER_COOKIE}={cookie}"}).status_code, 403)
        self.assertTrue(self.c.get("/api/session", headers=as_owner(self.sid)).json()["owner"])

    def test_no_key_at_all_is_refused_and_so_is_the_owner_key_as_a_bearer(self):
        self.assertEqual(self.c.post(LOGOUT_PATH).status_code, 403)
        self.assertEqual(self.c.post(LOGOUT_PATH, headers=bearer(OWNER_TOKEN)).status_code, 403)

    def test_only_post_ends_a_session(self):
        for method in ("GET", "PUT", "DELETE"):
            with self.subTest(method=method):
                self.assertEqual(self.c.request(method, LOGOUT_PATH, headers=as_owner(self.sid)).status_code, 403)
        self.assertTrue(self.c.get("/api/session", headers=as_owner(self.sid)).json()["owner"])

    def test_a_foreign_origin_cannot_log_the_owner_out(self):
        r = self.c.post(LOGOUT_PATH, headers=as_owner(self.sid, Origin="http://evil.example"))
        self.assertEqual(r.status_code, 403)
        self.assertTrue(self.c.get("/api/session", headers=as_owner(self.sid)).json()["owner"])

    def test_logging_out_one_session_leaves_the_other_alone(self):
        other = session_of(login(self.c, ask(self.c).json()["ticket"]))
        self.c.cookies.clear()
        self.assertEqual(self.c.post(LOGOUT_PATH, headers=as_owner(self.sid)).status_code, 200)
        self.assertTrue(self.c.get("/api/session", headers=as_owner(other)).json()["owner"])

    def test_a_second_logout_with_the_dead_session_is_refused(self):
        self.assertEqual(self.c.post(LOGOUT_PATH, headers=as_owner(self.sid)).status_code, 200)
        self.assertEqual(self.c.post(LOGOUT_PATH, headers=AGENT | {"Cookie": f"{OWNER_COOKIE}={self.sid}"}).status_code, 403)

    def test_a_logged_out_ticket_cannot_be_redeemed_again_to_get_back_in(self):
        t = ask(self.c).json()["ticket"]
        sid = session_of(login(self.c, t))
        self.c.cookies.clear()
        self.c.post(LOGOUT_PATH, headers=as_owner(sid))
        r = login(self.c, t)
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("set-cookie", r.headers)


class FakeMonotonic:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


async def _inner(scope, receive, send):
    if scope["type"] == "http":
        await PlainTextResponse("inner")(scope, receive, send)


class TimeRulesTest(unittest.TestCase):
    """The guard alone with a fake monotonic clock: expiry, session lifetime, the wrong-key rate window."""

    def setUp(self):
        self.now = FakeMonotonic()
        self.guard = TokenGuard(_inner, TOKEN, owner_token=OWNER_TOKEN, monotonic=self.now)
        self.c = TestClient(self.guard, base_url=HOST)  # no lifespan needed

    def ticket(self):
        r = ask(self.c)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["ticket"]

    def flood(self, n):
        return [ask(self.c, "wrong").status_code for _ in range(n)]

    def test_the_documented_lifetimes(self):
        self.assertEqual((TICKET_TTL_S, SESSION_TTL_S), (60.0, 7 * 24 * 3600.0))

    def test_a_ticket_works_just_before_60_seconds_and_not_at_60(self):
        t = self.ticket()
        self.now.advance(59.9)
        self.assertEqual(login(self.c, t).status_code, 200)
        self.c.cookies.clear()
        t = self.ticket()
        self.now.advance(60.0)
        r = login(self.c, t)
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("set-cookie", r.headers)
        self.assertNotIn("використано", r.text, "an expired ticket was never used: it is just refused")

    def test_a_long_expired_ticket_is_refused_and_does_not_come_back(self):
        t = self.ticket()
        self.now.advance(3600)
        self.assertEqual(login(self.c, t).status_code, 403)
        self.now.advance(-3600)  # even if time were to look earlier again, it was dropped
        self.assertEqual(login(self.c, t).status_code, 403)

    def test_a_replay_inside_the_60_seconds_revokes_but_after_them_it_is_just_refused(self):
        t = self.ticket()
        sid = session_of(login(self.c, t))
        self.c.cookies.clear()
        self.now.advance(59.0)
        r = login(self.c, t)
        self.assertIn("використано", r.text)
        self.assertEqual(self.c.get("/anything", headers={"Cookie": f"{OWNER_COOKIE}={sid}"}).status_code, 403, "revoked inside the window")
        t2 = self.ticket()
        sid2 = session_of(login(self.c, t2))
        self.c.cookies.clear()
        self.now.advance(61.0)  # the burnt ticket is forgotten with its deadline
        late = login(self.c, t2)
        self.assertEqual(late.status_code, 403)
        self.assertNotIn("використано", late.text)
        self.assertEqual(self.c.get("/anything", headers={"Cookie": f"{OWNER_COOKIE}={sid2}"}).status_code, 200, "a late replay revokes nothing")

    def test_a_session_lasts_30_days_and_then_ends(self):
        sid = session_of(login(self.c, self.ticket()))
        cookie = {"Cookie": f"{OWNER_COOKIE}={sid}"}
        self.c.cookies.clear()
        self.now.advance(SESSION_TTL_S - 1)
        self.assertEqual(self.c.get("/anything", headers=cookie).status_code, 200)
        self.now.advance(1)
        self.assertEqual(self.c.get("/anything", headers=cookie).status_code, 403, "expired: the cookie authenticates nothing")

    def test_an_expired_session_is_not_an_owner_for_mutations_either(self):
        sid = session_of(login(self.c, self.ticket()))
        self.c.cookies.clear()
        self.now.advance(SESSION_TTL_S)
        r = self.c.put("/api/projects/sample/settings", headers=as_owner(sid), json={})
        self.assertEqual((r.status_code, r.json()["error"]), (403, "owner_required"))

    # ---- the limiter: the key is checked first, only wrong keys are counted --------------------------------------------
    def test_ten_wrong_keys_a_minute_then_429_for_wrong_keys(self):
        self.assertEqual(self.flood(10), [403] * 10)
        r = ask(self.c, "wrong")
        self.assertEqual(r.status_code, 429)
        self.assertNotIn("ticket", r.text.replace("many requests", ""))

    def test_a_valid_key_always_gets_a_ticket_even_in_the_middle_of_a_flood(self):
        self.assertEqual(self.flood(10), [403] * 10)
        self.assertEqual(ask(self.c, "wrong").status_code, 429, "the flood is limited")
        for _ in range(3):
            r = ask(self.c, OWNER_TOKEN)
            self.assertEqual(r.status_code, 200, "the owner is not locked out by whoever floods the endpoint")
            self.assertIn("ticket", r.json())
        self.assertEqual(self.flood(40)[-1], 429)
        self.assertEqual(ask(self.c, OWNER_TOKEN).status_code, 200, "not after 50 wrong keys either")

    def test_the_ticket_got_during_a_flood_logs_in(self):
        self.flood(25)
        t = ask(self.c, OWNER_TOKEN).json()["ticket"]
        self.assertEqual(login(self.c, t).status_code, 200)

    def test_valid_requests_are_never_counted(self):
        for i in range(30):
            self.assertEqual(ask(self.c).status_code, 200, i)
        self.assertEqual(self.flood(10), [403] * 10, "the 30 valid requests used none of the wrong-key budget")
        self.assertEqual(ask(self.c, "wrong").status_code, 429)

    def test_the_wrong_key_window_slides(self):
        self.flood(10)
        self.assertEqual(ask(self.c, "wrong").status_code, 429)
        self.now.advance(59.0)
        self.assertEqual(ask(self.c, "wrong").status_code, 429)
        self.now.advance(1.5)
        self.assertEqual(ask(self.c, "wrong").status_code, 403, "a minute later wrong keys are answered (403) again")

    def test_a_refused_request_does_not_extend_the_wait(self):
        self.flood(10)
        for _ in range(5):
            self.now.advance(10)
            ask(self.c, "wrong")  # 429s during the minute
        self.now.advance(10.5)
        self.assertEqual(ask(self.c, "wrong").status_code, 403)

    def test_the_agent_key_as_a_bearer_counts_as_a_wrong_key(self):
        self.assertEqual([ask(self.c, TOKEN).status_code for _ in range(10)], [403] * 10)
        self.assertEqual(ask(self.c, TOKEN).status_code, 429)
        self.assertEqual(ask(self.c, OWNER_TOKEN).status_code, 200)

    def test_requests_with_no_bearer_at_all_count_as_wrong_too(self):
        self.assertEqual([ask(self.c, None).status_code for _ in range(10)], [403] * 10)
        self.assertEqual(ask(self.c, None).status_code, 429)

    def test_the_limit_does_not_touch_reads_or_a_right_ticket_login(self):
        t = ask(self.c).json()["ticket"]  # the right key always gets a ticket, also during the flood
        self.flood(11)
        self.assertEqual(self.c.get("/anything", headers=AGENT).status_code, 200)
        self.assertEqual(login(self.c, t).status_code, 200, "a right ticket is never limited")
        self.c.cookies.clear()

    def test_a_wrong_ticket_login_shares_the_wrong_key_limit(self):
        self.flood(11)
        self.assertEqual(login(self.c, "nope").status_code, 429)

    def test_get_on_the_ticket_path_is_405_and_not_counted(self):
        for _ in range(20):
            self.c.get(TICKET_PATH)
        self.assertEqual(self.flood(10), [403] * 10)
