"""Single sign-in primitives: signed sessions, the `next` sanitiser, password comparison, a login throttle.

A session cookie holds `<payload>.<signature>`: base64url JSON {v, iat, exp, n} and an HMAC-SHA256 of it. The key is
derived from the agent token AND the portal password (session_key), so neither secret is ever in the cookie, and changing
either one logs every browser out. Sessions are stateless: logout clears the browser's cookie; a copied cookie stays valid
until it expires (7 days) or a secret changes.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
from collections import OrderedDict
from typing import Callable
from urllib.parse import urlsplit

COOKIE = "codeintel_session"
VERSION = 1
CLOCK_SKEW = 60          # seconds an `iat` may lie in the future (clock drift between containers)
MAX_COOKIE = 512
MAX_NEXT = 2048


def session_key(token: str, password: str) -> bytes:
    return hmac.new(token.encode(), b"codeintel-portal-session\0" + password.encode(), hashlib.sha256).digest()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Sessions:
    def __init__(self, key: bytes, ttl: int = 7 * 24 * 3600, clock: Callable[[], float] = time.time):
        self.key, self.ttl, self.clock = key, int(ttl), clock

    def _sign(self, body: str) -> str:
        return _b64(hmac.new(self.key, body.encode(), hashlib.sha256).digest())

    def issue(self) -> str:
        now = int(self.clock())
        payload = {"v": VERSION, "iat": now, "exp": now + self.ttl, "n": secrets.token_urlsafe(12)}
        body = _b64(json.dumps(payload, separators=(",", ":")).encode())
        return f"{body}.{self._sign(body)}"

    def valid(self, value: str | None) -> bool:
        if not value or len(value) > MAX_COOKIE or value.count(".") != 1:
            return False
        body, sig = value.split(".")
        if not body or not sig or not hmac.compare_digest(sig.encode(), self._sign(body).encode()):
            return False
        try:
            payload = json.loads(_unb64(body))
        except (ValueError, binascii.Error):
            return False
        if not isinstance(payload, dict) or payload.get("v") != VERSION:
            return False
        iat, exp = payload.get("iat"), payload.get("exp")
        if type(iat) is not int or type(exp) is not int:
            return False
        now = self.clock()
        return iat <= now + CLOCK_SKEW and now < exp and exp - iat <= self.ttl


def password_ok(given: str | None, expected: str) -> bool:
    """Constant-time comparison (digests have one length, so the length of the secret does not leak either)."""
    if not expected or given is None:
        return False
    return hmac.compare_digest(hashlib.sha256(given.encode()).digest(), hashlib.sha256(expected.encode()).digest())


def wants_html(accept: str | None) -> bool:
    return bool(accept) and "text/html" in accept.lower()


def safe_next(raw: str | None, domain: str) -> str:
    """Where to go after login: a path on the portal, or an http(s) URL on `domain` or one of its subdomains.

    Anything else (another host, a scheme-relative `//host`, a backslash that browsers read as a slash, userinfo, control
    characters, non-ASCII, other schemes) becomes "/": no open redirect.
    """
    if not raw or len(raw) > MAX_NEXT or not raw.isascii() or "\\" in raw:
        return "/"
    if any(ord(c) < 0x21 or ord(c) == 0x7F for c in raw):
        return "/"
    if raw.startswith("/"):
        return "/" if raw.startswith("//") else raw
    try:
        u = urlsplit(raw)
        host = (u.hostname or "").lower()
        u.port  # noqa: B018 — raises on a malformed port
    except ValueError:
        return "/"
    if u.scheme not in ("http", "https") or "@" in u.netloc or not raw.lower().startswith(f"{u.scheme}://"):
        return "/"
    domain = domain.lower()
    if host != domain and not host.endswith("." + domain):
        return "/"
    return raw


class Throttle:
    """Failed logins per client key in a sliding window; `locked` once `limit` failures fall inside it."""

    def __init__(self, limit: int = 10, window: float = 900, clock: Callable[[], float] = time.time,
                 max_keys: int = 10_000):
        self.limit, self.window, self.clock, self.max_keys = limit, window, clock, max_keys
        self._fails: OrderedDict[str, list[float]] = OrderedDict()

    def _recent(self, key: str) -> list[float]:
        now = self.clock()
        kept = [t for t in self._fails.get(key, []) if now - t < self.window]
        if kept:
            self._fails[key] = kept
        else:
            self._fails.pop(key, None)
        return kept

    def locked(self, key: str) -> bool:
        return len(self._recent(key)) >= self.limit

    def failed(self, key: str) -> None:
        kept = self._recent(key)
        kept.append(self.clock())
        self._fails[key] = kept
        self._fails.move_to_end(key)
        while len(self._fails) > self.max_keys:
            self._fails.popitem(last=False)

    def succeeded(self, key: str) -> None:
        self._fails.pop(key, None)
