"""The portal app: the forward_auth decision (/auth), login and logout, cookie flags, `next`, the pages' own gate."""
import unittest
from urllib.parse import parse_qs, quote, urlsplit

from starlette.testclient import TestClient

import app as appmod
import auth

TOKEN = "agent-token-for-portal-tests"
PASSWORD = "correct horse battery staple"
DOMAIN = "codeintel.localhost"
PORTAL = f"https://{DOMAIN}"
WEEK = 7 * 24 * 3600


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeStatus:
    """Stands in for cards.Collector: records calls, returns a fixed status."""

    def __init__(self):
        self.calls = []

    async def projects(self):
        return [{"key": "alpha", "title": "Alpha", "branch": "dev"}, {"key": "beta", "title": "Beta", "branch": "main"}]

    async def status(self, project):
        self.calls.append(project)
        return {"project": project, "cards": {
            "graph": {"ok": True, "stale": False, "sha": "abc123", "branch": "dev", "built_at": "2026-01-01T00:00:00Z"},
            "rules": {"ok": False, "error": "rules did not answer"},
            "worklog": {"ok": True, "open": 1, "buffer_hours": 2.5, "rows": 3},
            "docs": {"ok": True, "libraries": ["fastapi", "alpha-docs"], "project_library": "alpha-docs"},
            "serena": {"ok": True, "projects": ["alpha"], "version": "2.1.0", "language_server": "ready"}}}


def make_app(clock=None, **cfg):
    config = appmod.Config(token=TOKEN, password=PASSWORD, domain=DOMAIN, **cfg)
    return appmod.create_app(config, status=FakeStatus(), clock=clock or Clock())


def fwd(host="worklog.codeintel.localhost", uri="/days?x=1", proto="https", accept="*/*", **extra):
    h = {"X-Forwarded-Proto": proto, "X-Forwarded-Host": host, "X-Forwarded-Uri": uri, "X-Forwarded-Method": "GET",
         "Accept": accept}
    h.update(extra)
    return h


HTML = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


class AuthDecision(unittest.TestCase):
    """GET /auth as Caddy's forward_auth calls it: the original request's headers plus X-Forwarded-*."""

    def setUp(self):
        self.clock = Clock()
        self.app = make_app(self.clock)
        self.c = TestClient(self.app, base_url="http://codeintel-portal:8815")
        sessions = auth.Sessions(auth.session_key(TOKEN, PASSWORD), ttl=WEEK, clock=self.clock)
        self.valid = sessions.issue()
        old = auth.Sessions(auth.session_key(TOKEN, PASSWORD), ttl=WEEK, clock=Clock(self.clock.t - WEEK - 1))
        self.expired = old.issue()
        body, sig = self.valid.split(".")
        self.tampered = f"{body}.{sig[:-2]}AA" if not sig.endswith("AA") else f"{body}.{sig[:-2]}BB"

    def ask(self, header, cookie, html):
        headers = fwd(accept=HTML if html else "application/json")
        if header is not None:
            headers["X-Codeintel-Token"] = header
        if cookie is not None:
            headers["Cookie"] = f"{auth.COOKIE}={cookie}"
        return self.c.get("/auth", headers=headers, follow_redirects=False)

    def test_matrix(self):
        headers = {"ok": TOKEN, "bad": "wrong-token", "missing": None}
        cookies = {"valid": "valid", "expired": "expired", "tampered": "tampered", "none": None}
        for hname, hval in headers.items():
            for cname, ckey in cookies.items():
                for html in (True, False):
                    with self.subTest(header=hname, cookie=cname, html=html):
                        cval = getattr(self, ckey) if ckey else None
                        r = self.ask(hval, cval, html)
                        if hname == "ok" or cname == "valid":
                            self.assertEqual(r.status_code, 200)
                        elif html:
                            self.assertEqual(r.status_code, 302)
                            loc = urlsplit(r.headers["location"])
                            self.assertEqual(f"{loc.scheme}://{loc.netloc}{loc.path}", f"{PORTAL}/login")
                            nxt = parse_qs(loc.query)["next"][0]
                            self.assertEqual(nxt, "https://worklog.codeintel.localhost/days?x=1")
                        else:
                            self.assertEqual(r.status_code, 403)
                            self.assertNotIn("location", r.headers)
                        self.assertNotIn(TOKEN, r.text)
                        self.assertNotIn("set-cookie", r.headers)

    def test_redirect_next_for_a_host_outside_the_domain_is_the_portal_root(self):
        r = self.c.get("/auth", headers=fwd(host="evil.example", accept=HTML), follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(r.headers["location"]).query).get("next", ["/"])[0], "/")

    def test_http_scheme_is_kept_in_next(self):
        r = self.c.get("/auth", headers=fwd(proto="http", accept=HTML), follow_redirects=False)
        nxt = parse_qs(urlsplit(r.headers["location"]).query)["next"][0]
        self.assertTrue(nxt.startswith("http://worklog.codeintel.localhost/"), nxt)

    def test_host_header_is_used_without_x_forwarded_host(self):
        h = fwd(accept=HTML)
        del h["X-Forwarded-Host"]
        h["Host"] = "rules.codeintel.localhost"
        r = self.c.get("/auth", headers=h, follow_redirects=False)
        nxt = parse_qs(urlsplit(r.headers["location"]).query)["next"][0]
        self.assertTrue(nxt.startswith("https://rules.codeintel.localhost/"), nxt)

    def test_auth_answers_every_method_caddy_may_use(self):
        h = fwd()
        h["Cookie"] = f"{auth.COOKIE}={self.valid}"
        self.assertEqual(self.c.head("/auth", headers=h).status_code, 200)


class LoginLogout(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.app = make_app(self.clock)
        self.c = TestClient(self.app, base_url=PORTAL)

    def login(self, password=PASSWORD, nxt=None, headers=None, client=None):
        data = {"password": password}
        if nxt is not None:
            data["next"] = nxt
        return (client or self.c).post("/login", data=data, headers=headers or {}, follow_redirects=False)

    def cookie_header(self, r):
        sc = [v for k, v in r.headers.multi_items() if k.lower() == "set-cookie"]
        self.assertEqual(len(sc), 1, sc)
        return sc[0]

    def test_login_page_is_open_and_has_a_password_field(self):
        r = self.c.get("/login?next=" + quote("https://worklog.codeintel.localhost/"))
        self.assertEqual(r.status_code, 200)
        self.assertIn('type="password"', r.text)
        self.assertIn('value="https://worklog.codeintel.localhost/"', r.text)
        self.assertIn("no-store", r.headers.get("cache-control", ""))
        self.assertIn("frame-ancestors 'none'", r.headers.get("content-security-policy", ""))

    def test_login_page_escapes_next(self):
        r = self.c.get("/login?next=" + quote('/"><script>alert(1)</script>'))
        self.assertNotIn("<script>alert(1)", r.text)

    def test_wrong_password_is_refused_without_a_cookie(self):
        r = self.login("wrong")
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("set-cookie", r.headers)
        self.assertNotIn(PASSWORD, r.text)

    def test_right_password_sets_a_safe_cookie_and_redirects_to_next(self):
        r = self.login(nxt="https://worklog.codeintel.localhost/days")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "https://worklog.codeintel.localhost/days")
        sc = self.cookie_header(r)
        low = sc.lower()
        self.assertTrue(sc.startswith(f"{auth.COOKIE}="))
        for flag in ("httponly", "secure", "samesite=lax", "path=/", f"domain={DOMAIN}", f"max-age={WEEK}"):
            self.assertIn(flag, low, sc)
        value = sc.split(";")[0].split("=", 1)[1]
        self.assertNotIn(PASSWORD, value)
        self.assertNotIn(TOKEN, value)
        self.assertNotIn(quote(PASSWORD), sc)
        sessions = auth.Sessions(auth.session_key(TOKEN, PASSWORD), ttl=WEEK, clock=self.clock)
        self.assertTrue(sessions.valid(value))

    def test_open_redirects_are_refused(self):
        for bad in ("https://evil.example/", "//evil.example/", "/\\evil.example", "javascript:alert(1)",
                    "https://codeintel.localhost@evil.example/"):
            with self.subTest(next=bad):
                r = self.login(nxt=bad)
                self.assertEqual(r.status_code, 303)
                self.assertEqual(r.headers["location"], "/")

    def test_no_next_goes_home(self):
        self.assertEqual(self.login().headers["location"], "/")

    def test_cross_origin_login_post_is_refused(self):
        r = self.login(headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("set-cookie", r.headers)
        ok = self.login(headers={"Origin": PORTAL})
        self.assertEqual(ok.status_code, 303)

    def test_throttle_locks_after_repeated_failures(self):
        for _ in range(appmod.LOGIN_LIMIT):
            self.assertEqual(self.login("wrong").status_code, 401)
        r = self.login()                      # even the right password waits out the window
        self.assertEqual(r.status_code, 429)
        self.assertNotIn("set-cookie", r.headers)
        self.clock.t += appmod.LOGIN_WINDOW + 1
        self.assertEqual(self.login().status_code, 303)

    def test_throttle_keys_on_the_client_address_caddy_reports(self):
        for _ in range(appmod.LOGIN_LIMIT):
            self.login("wrong", headers={"X-Forwarded-For": "10.0.0.7"})
        self.assertEqual(self.login(headers={"X-Forwarded-For": "10.0.0.7"}).status_code, 429)
        self.assertEqual(self.login(headers={"X-Forwarded-For": "10.0.0.8"}).status_code, 303)

    def test_logout_clears_the_cookie_on_the_domain(self):
        self.login()
        r = self.c.post("/logout", follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/login")
        sc = self.cookie_header(r).lower()
        self.assertTrue(sc.startswith(f"{auth.COOKIE}="))
        self.assertIn("max-age=0", sc)
        self.assertIn(f"domain={DOMAIN}", sc)
        self.assertIn("secure", sc)
        self.assertIn("httponly", sc)

    def test_logout_cross_origin_is_refused(self):
        r = self.c.post("/logout", headers={"Origin": "https://evil.example"}, follow_redirects=False)
        self.assertEqual(r.status_code, 403)

    def test_logged_in_user_on_the_login_page_goes_to_next(self):
        self.login()
        r = self.c.get("/login?next=" + quote("https://rules.codeintel.localhost/"), follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "https://rules.codeintel.localhost/")


class Pages(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        self.c = TestClient(self.app, base_url=PORTAL)

    def test_home_without_access(self):
        r = self.c.get("/", headers={"Accept": HTML}, follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["location"], "/login?next=%2F")
        self.assertEqual(self.c.get("/api/status", headers={"Accept": "application/json"}).status_code, 403)

    def test_home_with_a_session_shows_cards_links_and_switcher(self):
        self.c.post("/login", data={"password": PASSWORD})
        r = self.c.get("/?project=beta")
        self.assertEqual(r.status_code, 200)
        for text in ("Graph", "Rules", "Worklog", "Docs", "Serena", "rules did not answer", "abc123",
                     f"https://worklog.{DOMAIN}/", f"https://rules.{DOMAIN}/", 'href="/?project=alpha"', "Log out"):
            self.assertIn(text, r.text)
        self.assertNotIn(TOKEN, r.text)
        self.assertNotIn(PASSWORD, r.text)
        self.assertEqual(self.app.state.status.calls[-1], "beta")

    def test_unknown_project_falls_back_to_the_first(self):
        self.c.post("/login", data={"password": PASSWORD})
        self.c.get("/?project=<nope>")
        self.assertEqual(self.app.state.status.calls[-1], "alpha")

    def test_status_api_with_the_agent_header(self):
        r = self.c.get("/api/status?project=alpha", headers={"X-Codeintel-Token": TOKEN})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["cards"]["graph"]["sha"], "abc123")
        self.assertEqual(self.c.get("/api/status", headers={"X-Codeintel-Token": "nope"}).status_code, 403)

    def test_healthz_is_open(self):
        self.assertEqual(self.c.get("/healthz").text, "ok")

    def test_static_css(self):
        r = self.c.get("/static/portal.css")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/css", r.headers["content-type"])

    def test_mutating_paths_other_than_login_logout_do_not_exist(self):
        self.c.post("/login", data={"password": PASSWORD})
        for path in ("/", "/api/status", "/auth"):
            self.assertIn(self.c.post(path).status_code, (403, 405))


class ConfigTest(unittest.TestCase):
    def test_from_env_requires_both_secrets(self):
        base = {"CODEINTEL_PROXY_TOKEN": TOKEN, "CODEINTEL_PORTAL_PASSWORD": PASSWORD}
        c = appmod.Config.from_env(base)
        self.assertEqual((c.token, c.password, c.domain), (TOKEN, PASSWORD, DOMAIN))
        for missing in ("CODEINTEL_PROXY_TOKEN", "CODEINTEL_PORTAL_PASSWORD"):
            env = {k: v for k, v in base.items() if k != missing}
            with self.assertRaises(SystemExit) as e:
                appmod.Config.from_env(env)
            self.assertIn(missing, str(e.exception))
            self.assertNotIn(PASSWORD, str(e.exception))
        with self.assertRaises(SystemExit):
            appmod.Config.from_env(dict(base, CODEINTEL_PORTAL_PASSWORD="   "))

    def test_domain_and_days_are_configurable(self):
        c = appmod.Config.from_env({"CODEINTEL_PROXY_TOKEN": TOKEN, "CODEINTEL_PORTAL_PASSWORD": PASSWORD,
                                    "PORTAL_DOMAIN": "Example.Test", "PORTAL_SESSION_DAYS": "2"})
        self.assertEqual((c.domain, c.session_ttl), ("example.test", 2 * 24 * 3600))

    def test_no_default_password_in_the_code(self):
        import inspect
        src = inspect.getsource(appmod) + inspect.getsource(auth)
        self.assertNotRegex(src, r"PORTAL_PASSWORD[\"']\s*,\s*[\"'][^\"']+[\"']")


if __name__ == "__main__":
    unittest.main()
