"""The rules owner step through the portal (README, «Rules owner mode through the portal»):

* a portal session is not the owner; the step is the login checkbox or POST /owner, both with the password in the form;
* the step answers 303 to https://rules.<domain>/login#ticket=<ticket> (the rules page redeems it, unchanged);
* the agent key header is never a credential for the step; no answer carries the owner key;
* wrong passwords on the step feed the same throttle as the login (brute force is visibly throttled, 429);
* logout with a session ends every owner session (rules POST /api/owner-revoke) and says so when rules did not answer;
* the home page shows «Rules owner: on/off/unknown» from the session count.
"""
import unittest
from urllib.parse import quote

from starlette.testclient import TestClient

import app as appmod
import auth
from test_app import DOMAIN, PASSWORD, PORTAL, TOKEN, Clock, FakeStatus

OWNER_KEY = "owner-key-for-portal-app-tests"
RULES_LOGIN = f"https://rules.{DOMAIN}/login#ticket="


class FakeOwner:
    def __init__(self):
        self.calls = []
        self.fail = set()
        self.count = 0

    async def _do(self, what, value):
        self.calls.append(what)
        if what in self.fail:
            import owner
            raise owner.OwnerError(f"rules did not answer ({what})")
        return value

    async def ticket(self):
        return await self._do("ticket", f"T{len(self.calls)}_ok")

    async def revoke(self):
        return await self._do("revoke", {"revoked_sessions": 1, "dropped_tickets": 0})

    async def sessions(self):
        return await self._do("sessions", self.count)


def make(owner_obj=None, clock=None):
    cfg = appmod.Config(token=TOKEN, password=PASSWORD, domain=DOMAIN, owner_token=OWNER_KEY)
    a = appmod.create_app(cfg, status=FakeStatus(), clock=clock or Clock(), owner=owner_obj)
    return a, TestClient(a, base_url=PORTAL)


def secrets_absent(test, r):
    for secret in (OWNER_KEY, TOKEN, PASSWORD):
        test.assertNotIn(secret, r.text)
        for k, v in r.headers.items():
            test.assertNotIn(secret, v, k)


class LoginCheckbox(unittest.TestCase):
    def setUp(self):
        self.owner = FakeOwner()
        self.app, self.c = make(self.owner)

    def test_the_form_offers_the_owner_step(self):
        r = self.c.get("/login")
        self.assertIn('name="owner"', r.text)
        self.assertIn("rules owner", r.text.lower())

    def test_without_the_checkbox_no_ticket_is_asked(self):
        r = self.c.post("/login", data={"password": PASSWORD, "next": "/"}, follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/"))
        self.assertEqual(self.owner.calls, [])

    def test_with_the_checkbox_the_browser_goes_to_the_rules_login_with_a_ticket_and_a_portal_session(self):
        r = self.c.post("/login", data={"password": PASSWORD, "owner": "on", "next": "/"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].startswith(RULES_LOGIN), r.headers["location"])
        self.assertEqual(self.owner.calls, ["ticket"])
        self.assertIn(f"{auth.COOKIE}=", r.headers.get("set-cookie", ""))
        secrets_absent(self, r)

    def test_a_wrong_password_with_the_checkbox_asks_nothing(self):
        r = self.c.post("/login", data={"password": "wrong", "owner": "on"}, follow_redirects=False)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.owner.calls, [])

    def test_rules_down_still_signs_in_and_says_the_owner_step_failed(self):
        self.owner.fail.add("ticket")
        r = self.c.post("/login", data={"password": PASSWORD, "owner": "on"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/?owner=failed")
        self.assertIn(f"{auth.COOKIE}=", r.headers.get("set-cookie", ""))
        home = self.c.get("/?owner=failed")
        self.assertIn("owner step failed", home.text.lower())


class StepUp(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.owner = FakeOwner()
        self.app, self.c = make(self.owner, self.clock)

    def sign_in(self):
        r = self.c.post("/login", data={"password": PASSWORD}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)

    def step(self, password=PASSWORD, client=None, headers=None):
        return (client or self.c).post("/owner", data={"password": password}, headers=headers or {}, follow_redirects=False)

    def test_session_and_password_give_the_rules_login_with_a_ticket(self):
        self.sign_in()
        r = self.step()
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].startswith(RULES_LOGIN))
        self.assertEqual(self.owner.calls, ["ticket"])
        secrets_absent(self, r)

    def test_a_session_alone_is_not_enough(self):
        self.sign_in()
        for pw in ("", "wrong"):
            with self.subTest(password=pw):
                r = self.step(pw)
                self.assertIn(r.status_code, (401,))
        self.assertEqual(self.owner.calls, [])

    def test_the_agent_key_is_never_a_credential_for_the_step(self):
        fresh = TestClient(self.app, base_url=PORTAL)
        for pw in (PASSWORD, "wrong", ""):
            with self.subTest(password=pw):
                r = self.step(pw, client=fresh, headers={"X-Codeintel-Token": TOKEN})
                self.assertEqual(r.status_code, 403)
                secrets_absent(self, r)
        self.assertEqual(self.owner.calls, [])

    def test_no_session_no_step(self):
        fresh = TestClient(self.app, base_url=PORTAL)
        self.assertEqual(self.step(client=fresh).status_code, 403)
        self.assertEqual(self.owner.calls, [])

    def test_cross_origin_step_is_refused(self):
        self.sign_in()
        r = self.step(headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.owner.calls, [])

    def test_wrong_step_passwords_feed_the_login_throttle(self):
        self.sign_in()
        for _ in range(appmod.LOGIN_LIMIT):
            self.assertEqual(self.step("wrong").status_code, 401)
        self.assertEqual(self.step().status_code, 429, "the right password waits out the window too")
        other = TestClient(self.app, base_url=PORTAL)
        self.assertEqual(other.post("/login", data={"password": PASSWORD}, follow_redirects=False).status_code, 429,
                         "one throttle for the login and the owner step")
        self.assertEqual(self.owner.calls, [])
        self.clock.t += appmod.LOGIN_WINDOW + 1
        self.assertEqual(self.step().status_code, 303)

    def test_brute_force_on_the_login_is_visibly_throttled(self):
        fresh = TestClient(self.app, base_url=PORTAL)
        codes = [fresh.post("/login", data={"password": f"guess{i}"}, follow_redirects=False).status_code
                 for i in range(appmod.LOGIN_LIMIT + 5)]
        self.assertEqual(codes, [401] * appmod.LOGIN_LIMIT + [429] * 5)
        r = fresh.post("/login", data={"password": "guess-again"}, follow_redirects=False)
        self.assertIn("too many failed attempts", r.text.lower())

    def test_rules_down_on_the_step_is_said(self):
        self.sign_in()
        self.owner.fail.add("ticket")
        r = self.step()
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/?owner=failed"))


class LogoutEndsOwnerSessions(unittest.TestCase):
    def setUp(self):
        self.owner = FakeOwner()
        self.app, self.c = make(self.owner)

    def test_logout_with_a_session_revokes_every_owner_session(self):
        self.c.post("/login", data={"password": PASSWORD})
        r = self.c.post("/logout", follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/login"))
        self.assertIn("revoke", self.owner.calls)
        self.assertIn("max-age=0", r.headers["set-cookie"].lower())

    def test_rules_down_on_logout_still_logs_out_and_says_so(self):
        self.c.post("/login", data={"password": PASSWORD})
        self.owner.fail.add("revoke")
        r = self.c.post("/logout", follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/login?owner=revoke-failed"))
        self.assertIn("max-age=0", r.headers["set-cookie"].lower())
        page = self.c.get("/login?owner=revoke-failed")
        self.assertIn("could not be ended", page.text.lower())

    def test_logout_without_a_session_does_not_touch_owner_sessions(self):
        fresh = TestClient(self.app, base_url=PORTAL)
        r = fresh.post("/logout", follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertNotIn("revoke", self.owner.calls)
        r = fresh.post("/logout", headers={"X-Codeintel-Token": TOKEN}, follow_redirects=False)
        self.assertNotIn("revoke", self.owner.calls, "the agent key cannot end owner sessions through the portal")


class HomeShowsOwnerState(unittest.TestCase):
    def setUp(self):
        self.owner = FakeOwner()
        self.app, self.c = make(self.owner)
        self.c.post("/login", data={"password": PASSWORD})

    def test_off_on_unknown(self):
        self.assertIn("Rules owner: off", self.c.get("/").text)
        self.owner.count = 2
        page = self.c.get("/").text
        self.assertIn("Rules owner: on (2 sessions)", page)
        self.owner.fail.add("sessions")
        self.assertIn("Rules owner: unknown", self.c.get("/").text)

    def test_the_step_button_asks_for_the_password(self):
        page = self.c.get("/").text
        self.assertIn('action="/owner"', page)
        self.assertIn('type="password"', page)
        secrets_absent(self, self.c.get("/"))

    def test_status_api_has_the_owner_state_for_the_agent_too_but_no_key(self):
        r = self.c.get("/api/status", headers={"X-Codeintel-Token": TOKEN})
        self.assertIn("owner", r.json())
        secrets_absent(self, r)


class WithoutAnOwnerKey(unittest.TestCase):
    def test_owner_features_are_off_and_say_why(self):
        cfg = appmod.Config(token=TOKEN, password=PASSWORD, domain=DOMAIN)
        a = appmod.create_app(cfg, status=FakeStatus(), clock=Clock())
        c = TestClient(a, base_url=PORTAL)
        self.assertNotIn('name="owner"', c.get("/login").text)
        c.post("/login", data={"password": PASSWORD})
        self.assertEqual(c.post("/owner", data={"password": PASSWORD}, follow_redirects=False).status_code, 503)
        self.assertIn("Rules owner: not configured", c.get("/").text)

    def test_config_reads_the_owner_key_from_the_environment(self):
        env = {"CODEINTEL_PROXY_TOKEN": TOKEN, "CODEINTEL_PORTAL_PASSWORD": PASSWORD}
        self.assertIsNone(appmod.Config.from_env(env).owner_token)
        self.assertEqual(appmod.Config.from_env(dict(env, CODEINTEL_OWNER_TOKEN=OWNER_KEY)).owner_token, OWNER_KEY)
        with self.assertRaises(SystemExit) as e:
            appmod.Config.from_env(dict(env, CODEINTEL_OWNER_TOKEN=TOKEN))
        self.assertIn("must differ", str(e.exception))
        self.assertNotIn(TOKEN, str(e.exception))


if __name__ == "__main__":
    unittest.main()
