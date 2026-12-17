"""Access to the service: proxy token, cookie, Origin check (PLAN Task 3, DESIGN 8.3).

The guard is tested through the whole app (``support.Env``), so it protects every route that exists now or later.
"The guard let the request through" is asserted as "not 403": the routes behind it arrive in later tasks.
"""
import unittest

from support import HOST, TOKEN, Env

PROTECTED_GET = ("/", "/api/projects", "/api/catalogue", "/p/sample", "/catalogue")
MUTATING = ("POST", "PUT", "PATCH", "DELETE")


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.c = self.env.start(raise_server_exceptions=False)
        self.h = {"X-Codeintel-Token": TOKEN}

    def tearDown(self):
        self.env.close()

    def test_requires_token(self):
        for path in PROTECTED_GET:
            with self.subTest(path=path):
                self.assertEqual(self.c.get(path).status_code, 403)
                self.assertEqual(self.c.get(path, headers={"X-Codeintel-Token": "nope"}).status_code, 403)
                self.assertNotEqual(self.c.get(path, headers=self.h).status_code, 403)

    def test_mcp_requires_token(self):
        r = self.c.post("/mcp", json={})
        self.assertEqual(r.status_code, 403)
        r = self.c.post("/mcp", json={}, headers={"X-Codeintel-Token": "nope"})
        self.assertEqual(r.status_code, 403)

    def test_cookie_authenticates_like_the_header(self):
        from starlette.testclient import TestClient

        with TestClient(self.env.app(), base_url=HOST, cookies={"codeintel_token": TOKEN}) as c2:
            self.assertNotEqual(c2.get("/api/projects").status_code, 403)
        with TestClient(self.env.app(), base_url=HOST, cookies={"codeintel_token": "nope"}) as c3:
            self.assertEqual(c3.get("/api/projects").status_code, 403)

    def test_healthz_is_open(self):
        # /healthz is reachable without a token (the proxy never routes it; only codeintel-net can).
        self.assertEqual(self.c.get("/healthz").status_code, 200)

    def test_login_sets_cookie_and_redirects(self):
        r = self.c.get(f"/login?token={TOKEN}", follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/")
        cookie = r.headers["set-cookie"].lower()
        for part in ("codeintel_token=", "httponly", "samesite=strict", "path=/"):
            self.assertIn(part, cookie)

    def test_login_wrong_token_no_cookie(self):
        for url in ("/login?token=bad", "/login?token=", "/login"):
            with self.subTest(url=url):
                r = self.c.get(url, follow_redirects=False)
                self.assertEqual(r.status_code, 403)
                self.assertNotIn("set-cookie", r.headers)

    def test_cross_origin_mutation_refused(self):
        for method in MUTATING:
            with self.subTest(method=method):
                r = self.c.request(method, "/api/projects/sample/overrides",
                                   headers=dict(self.h, Origin="http://evil.example"))
                self.assertEqual(r.status_code, 403)

    def test_same_origin_and_originless_mutation_pass_the_guard(self):
        for method in MUTATING:
            with self.subTest(method=method):
                for origin in (HOST, None):
                    hdr = dict(self.env.HO)  # the guard under test is the Origin check, so the request carries the owner session
                    if origin:
                        hdr["Origin"] = origin
                    r = self.c.request(method, "/api/projects/sample/overrides", headers=hdr)
                    self.assertNotEqual(r.status_code, 403, f"{method} Origin={origin}")

    def test_cross_origin_read_is_not_a_mutation(self):
        r = self.c.get("/api/projects", headers=dict(self.h, Origin="http://evil.example"))
        self.assertNotEqual(r.status_code, 403)

    def test_token_not_in_responses(self):
        probes = [
            self.c.get("/api/projects"),
            self.c.get("/api/projects", headers={"X-Codeintel-Token": TOKEN + "x"}),
            self.c.get(f"/login?token={TOKEN}x"),
            self.c.post("/api/projects/sample/overrides", headers=dict(self.h, Origin="http://evil.example")),
            self.c.get("/no/such/route", headers=self.h),
            self.c.get("/login?token=" + TOKEN, follow_redirects=False),
        ]
        for r in probes:
            blob = r.text + " ".join(f"{k}={v}" for k, v in r.headers.items() if k.lower() != "set-cookie")
            self.assertNotIn(TOKEN, blob, f"token echoed by {r.request.method} {r.request.url}")

    def test_token_compared_in_constant_time(self):
        import adapters.driving.auth as auth
        import inspect

        self.assertIn("compare_digest", inspect.getsource(auth))


if __name__ == "__main__":
    unittest.main()
