"""auth.py: signed sessions, the `next` sanitiser, password comparison, HTML detection, the login throttle."""
import base64
import json
import unittest

import auth

DOMAIN = "codeintel.localhost"


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class SessionsTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.key = auth.session_key("agent-token-of-the-test", "the password")
        self.s = auth.Sessions(self.key, ttl=7 * 24 * 3600, clock=self.clock)

    def test_issued_session_is_valid_until_it_expires(self):
        v = self.s.issue()
        self.assertTrue(self.s.valid(v))
        self.clock.t += 7 * 24 * 3600 - 1
        self.assertTrue(self.s.valid(v))
        self.clock.t += 1
        self.assertFalse(self.s.valid(v))

    def test_value_holds_neither_password_nor_token(self):
        v = self.s.issue()
        self.assertNotIn("the password", v)
        self.assertNotIn("agent-token-of-the-test", v)
        body = v.split(".")[0]
        decoded = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode()
        self.assertNotIn("password", decoded)
        self.assertNotIn("agent-token", decoded)

    def test_tampered_signature_payload_and_garbage_are_refused(self):
        v = self.s.issue()
        body, sig = v.split(".")
        flipped = sig[:-1] + ("A" if sig[-1] != "A" else "B")
        self.assertFalse(self.s.valid(f"{body}.{flipped}"))
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        payload["exp"] += 10 * 365 * 24 * 3600
        self.assertFalse(self.s.valid(f"{_b64(json.dumps(payload).encode())}.{sig}"))
        for junk in ("", None, ".", "a.b.c", "x" * 5000, "not-base64!.sig", f"{body}.", f".{sig}"):
            self.assertFalse(self.s.valid(junk), junk)

    def test_a_session_signed_with_another_key_is_refused(self):
        other = auth.Sessions(auth.session_key("agent-token-of-the-test", "another password"), clock=self.clock)
        self.assertFalse(self.s.valid(other.issue()))
        rotated = auth.Sessions(auth.session_key("a rotated agent token", "the password"), clock=self.clock)
        self.assertFalse(self.s.valid(rotated.issue()))

    def test_well_signed_but_overlong_or_future_payload_is_refused(self):
        def forge(payload):
            body = _b64(json.dumps(payload, separators=(",", ":")).encode())
            return f"{body}.{self.s._sign(body)}"
        now = int(self.clock.t)
        self.assertTrue(self.s.valid(forge({"v": 1, "iat": now, "exp": now + 60, "n": "x"})))
        self.assertFalse(self.s.valid(forge({"v": 1, "iat": now, "exp": now + 30 * 24 * 3600, "n": "x"})))  # > ttl
        self.assertFalse(self.s.valid(forge({"v": 1, "iat": now + 3600, "exp": now + 7200, "n": "x"})))     # future
        self.assertFalse(self.s.valid(forge({"v": 2, "iat": now, "exp": now + 60, "n": "x"})))              # version
        self.assertFalse(self.s.valid(forge({"v": 1, "iat": "now", "exp": now + 60})))                      # types
        self.assertFalse(self.s.valid(forge([1, 2, 3])))

    def test_two_sessions_differ(self):
        self.assertNotEqual(self.s.issue(), self.s.issue())


class SafeNextTest(unittest.TestCase):
    def test_allowed(self):
        for raw in ("/", "/p/x?a=1#f", "https://codeintel.localhost/", "https://worklog.codeintel.localhost/days?x=1",
                    "http://rules.codeintel.localhost/p/demo", "https://RULES.codeintel.localhost/",
                    "http://worklog.codeintel.localhost:8080/"):
            self.assertEqual(auth.safe_next(raw, DOMAIN), raw, raw)

    def test_refused_fall_back_to_root(self):
        for raw in ("", None, "//evil.example/", "/\\evil.example", "\\\\evil.example", "https://evil.example/",
                    "https://codeintel.localhost.evil.example/", "https://evilcodeintel.localhost/",
                    "https://user@codeintel.localhost/", "https://codeintel.localhost@evil.example/",
                    "javascript:alert(1)", "data:text/html,x", "ftp://codeintel.localhost/", "/x\r\nSet-Cookie: a=b",
                    "/x\x00", "https://codeintel.localhost。evil.example/", "https:evil.example", "http:/evil.example",
                    "/" + "a" * 5000, "relative/path", "  https://evil.example/"):
            self.assertEqual(auth.safe_next(raw, DOMAIN), "/", repr(raw))


class PasswordTest(unittest.TestCase):
    def test_compare(self):
        self.assertTrue(auth.password_ok("Secret-123", "Secret-123"))
        for given in ("secret-123", "Secret-12", "Secret-1234", "", None):
            self.assertFalse(auth.password_ok(given, "Secret-123"), given)
        self.assertFalse(auth.password_ok("", ""))   # an empty configured password never matches


class HtmlTest(unittest.TestCase):
    def test_wants_html(self):
        self.assertTrue(auth.wants_html("text/html,application/xhtml+xml,*/*;q=0.8"))
        self.assertTrue(auth.wants_html("TEXT/HTML"))
        for a in ("", None, "*/*", "application/json", "application/json, text/event-stream"):
            self.assertFalse(auth.wants_html(a), a)


class ThrottleTest(unittest.TestCase):
    def test_locks_after_the_limit_and_unlocks_after_the_window(self):
        clock = Clock()
        t = auth.Throttle(limit=3, window=60, clock=clock)
        for _ in range(3):
            self.assertFalse(t.locked("ip1"))
            t.failed("ip1")
        self.assertTrue(t.locked("ip1"))
        self.assertFalse(t.locked("ip2"))
        clock.t += 61
        self.assertFalse(t.locked("ip1"))

    def test_success_resets(self):
        t = auth.Throttle(limit=2, window=60, clock=Clock())
        t.failed("a")
        t.succeeded("a")
        t.failed("a")
        self.assertFalse(t.locked("a"))

    def test_memory_is_bounded(self):
        t = auth.Throttle(limit=2, window=60, clock=Clock(), max_keys=100)
        for i in range(1000):
            t.failed(f"k{i}")
        self.assertLessEqual(len(t._fails), 100)


if __name__ == "__main__":
    unittest.main()
