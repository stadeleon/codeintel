"""Access guard: proxy token (header or cookie), /login, Origin check for mutating requests, owner session.

An ASGI wrapper around the whole app, so every route that exists now or later is protected. The dev-proxy lets the
login page, the static files and the ticket endpoint through; the service checks every key itself. Keys are never
echoed in any response.

Two keys, two powers:
* the agent key (``CODEINTEL_PROXY_TOKEN``: header ``X-Codeintel-Token`` or cookie ``codeintel_token``) reads
  everything and submits runs. It sits in MCP configs and scripts, so an agent has it;
* the owner key (``CODEINTEL_OWNER_TOKEN``) never goes into a URL, a cookie or argv. ``bin/open-page.sh`` POSTs it as
  ``Authorization: Bearer <key>`` to ``/api/owner-ticket`` (Caddy redacts that header in its error log; a custom header it
  would print in the clear) and gets a random single-use ticket (60 s). The page opens ``/login#ticket=…`` (a fragment never
  reaches a server or a log); ``static/login.js`` POSTs it to ``/api/owner-login``, which burns the ticket and sets the
  HttpOnly cookie ``codeintel_owner``, which holds a random SESSION id (server side, in memory, 7 days). A restart, or
  a new owner key, ends every ticket and session. Only such a session may change settings, exceptions, the catalogue
  pin or delete results; the agent key is refused there with 403, so an agent cannot lower the bar it is measured
  against.
* a burnt ticket is remembered until its deadline and linked to the session it opened: a second redemption (someone who
  saw the link) revokes that session and gets a distinct message, so the owner sees the race instead of a silent failure.
* a valid owner key always gets a ticket; only requests with a wrong key feed the rate limit, so nobody can lock the
  owner out by flooding the endpoint.

Tickets and session ids are stored only as SHA-256 digests and compared in constant time.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Callable

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

COOKIE = "codeintel_token"
OWNER_COOKIE = "codeintel_owner"
HEADER = "x-codeintel-token"
TICKET_PATH = "/api/owner-ticket"
LOGIN_PATH = "/api/owner-login"
GATE_PATH = "/_auth/owner"
MCP_PREFIX = "/mcp"
OLD_TICKET_LINK = "codeintel: ticket links are no longer accepted — update bin/open-page.sh (the ticket now travels in the URL fragment)"
LOGOUT_PATH = "/api/owner-logout"
# Owner key as Bearer only (never the agent key, never a session): the portal ends every owner session on logout and reads
# how many there are; the dev-proxy answers 403 for both paths on the public site, so only codeintel-net reaches them.
REVOKE_PATH = "/api/owner-revoke"
SESSIONS_PATH = "/api/owner-sessions"
REUSED = "квиток уже використано — відкриту ним сесію скасовано"
TICKET_TTL_S = 60.0
SESSION_TTL_S = 7 * 24 * 3600.0  # every owner session, portal step or open-page.sh (owner's decision; it was 30 days)
_WRONG_KEY_RATE = (10, 60.0)  # at most 10 wrong-key requests per minute; a right key is never counted
LOGIN_BODY_MAX = 2048  # bytes; a ticket JSON is ~60, so anything near this is not a login
OWNER_HINT = "codeintel: forbidden — if you are the owner, open the page with <codeintel>/bin/open-page.sh rules --owner"
_SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
# (method, path) of the requests that change what the dashboard measures against: owner session only
_OWNER_ONLY = (
    ("PUT", re.compile(r"^/api/projects/[^/]+/settings$")),
    ("POST", re.compile(r"^/api/projects/[^/]+/overrides$")),
    ("DELETE", re.compile(r"^/api/projects/[^/]+/overrides/[^/]+$")),
    ("POST", re.compile(r"^/api/projects/[^/]+/catalogue-upgrade$")),
    ("POST", re.compile(r"^/api/projects/[^/]+/settings/apply-discovery$")),
    ("POST", re.compile(r"^/api/projects/[^/]+/settings/reset-to-discovery$")),
    ("POST", re.compile(r"^/api/projects/[^/]+/stack/.+/decision$")),   # the owner confirms or rejects a stack component (DESIGN 15.8)
    ("DELETE", re.compile(r"^/api/projects/[^/]+/results$")),
)


def owner_only(method: str, path: str) -> bool:
    return any(method == m and rx.match(path) for m, rx in _OWNER_ONLY)


def _scheme(req: Request) -> str:
    """Scheme the browser used: the dev-proxy (Caddy) sets X-Forwarded-Proto itself and overwrites any client value."""
    return "https" if req.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https" else req.url.scheme



def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


class _Expiring:
    """Digests with a deadline: tickets, burnt tickets and sessions."""

    def __init__(self, now: Callable[[], float]):
        self._now = now
        self._items: dict[bytes, float] = {}

    def add(self, value: str, ttl_s: float) -> bytes:
        self._purge()
        key = _digest(value)
        self._items[key] = self._now() + ttl_s
        return key

    def find(self, value: str | None) -> bytes | None:
        """The stored digest equal to ``value``, compared in constant time against every stored one."""
        if not value:
            return None
        self._purge()
        probe, found = _digest(value), None
        for key in self._items:
            if hmac.compare_digest(probe, key):
                found = key
        return found

    def has(self, value: str | None) -> bool:
        return self.find(value) is not None

    def take(self, value: str | None) -> bool:
        key = self.find(value)
        if key is None:
            return False
        del self._items[key]
        return True

    def drop(self, key: bytes | None) -> None:
        if key is not None:
            self._items.pop(key, None)

    def count(self) -> int:
        self._purge()
        return len(self._items)

    def clear(self) -> int:
        """Drop everything; the number of live items dropped."""
        n = self.count()
        self._items.clear()
        return n

    def _purge(self) -> None:
        now = self._now()
        for key in [k for k, deadline in self._items.items() if deadline <= now]:
            del self._items[key]


class TokenGuard:
    def __init__(self, app, token: str, login_page: bytes | None = None, owner_token: str | None = None,
                 monotonic: Callable[[], float] = time.monotonic):
        if not token:
            raise RuntimeError("CODEINTEL_PROXY_TOKEN is not set")
        self.app = app
        self._token = token.encode()
        self._owner = owner_token.encode() if owner_token else None
        if self._owner is not None and hmac.compare_digest(self._owner, self._token):
            raise RuntimeError("CODEINTEL_OWNER_TOKEN must differ from CODEINTEL_PROXY_TOKEN")
        self._login_page = login_page  # shown (with 403) when /login has no valid key; it never contains the key
        self._now = monotonic
        self._tickets = _Expiring(monotonic)
        self._burnt = _Expiring(monotonic)  # burnt ticket digest -> kept until the ticket's own deadline
        self._burnt_session: dict[bytes, bytes] = {}  # burnt ticket digest -> digest of the session it opened
        self._sessions = _Expiring(monotonic)
        self._wrong: list[float] = []

    @staticmethod
    def _same(value: str | None, key: bytes | None) -> bool:
        return bool(value) and key is not None and hmac.compare_digest(value.encode(), key)

    def _ok(self, value: str | None) -> bool:
        return self._same(value, self._token)

    @staticmethod
    def _bearer(req: Request) -> str | None:
        value = req.headers.get("authorization") or ""
        return value[7:].strip() if value[:7].lower() == "bearer " else None

    def _wrong_key_limited(self) -> bool:
        limit, window = _WRONG_KEY_RATE
        now = self._now()
        self._wrong = [t for t in self._wrong if now - t < window]
        if len(self._wrong) >= limit:
            return True
        self._wrong.append(now)
        return False

    async def _ticket(self, req: Request, scope, receive, send):
        """POST with the owner key as a Bearer token: a single-use ticket. The agent key is not enough (403)."""
        if req.method != "POST":
            return await PlainTextResponse("codeintel: use POST", status_code=405)(scope, receive, send)
        if not self._same(self._bearer(req), self._owner):
            if self._wrong_key_limited():
                return await PlainTextResponse("codeintel: too many requests", status_code=429)(scope, receive, send)
            return await PlainTextResponse("codeintel: forbidden", status_code=403)(scope, receive, send)
        ticket = secrets.token_urlsafe(32)
        self._tickets.add(ticket, TICKET_TTL_S)
        return await JSONResponse({"ticket": ticket, "expires_in": int(TICKET_TTL_S)},
                                  headers={"Cache-Control": "no-store"})(scope, receive, send)

    async def _owner_admin(self, req: Request, scope, receive, send):
        """``POST /api/owner-revoke`` (end every owner session and unused ticket) and ``GET /api/owner-sessions`` (a count):
        the owner key as a Bearer token only. Wrong keys feed the wrong-key limit; the agent key and sessions are 403."""
        revoke = req.url.path == REVOKE_PATH
        if req.method != ("POST" if revoke else "GET"):
            return await PlainTextResponse("codeintel: method not allowed", status_code=405)(scope, receive, send)
        if not self._same(self._bearer(req), self._owner):
            if self._wrong_key_limited():
                return await PlainTextResponse("codeintel: too many requests", status_code=429)(scope, receive, send)
            return await PlainTextResponse("codeintel: forbidden", status_code=403)(scope, receive, send)
        if revoke:
            body = {"revoked_sessions": self._sessions.clear(), "dropped_tickets": self._tickets.clear()}
            self._burnt.clear()
            self._burnt_session.clear()
        else:
            body = {"sessions": self._sessions.count()}
        return await JSONResponse(body, headers={"Cache-Control": "no-store"})(scope, receive, send)

    async def _owner_gate(self, req: Request, scope, receive, send):
        """Internal ``forward_auth`` target: 204 for a valid owner session, 403 otherwise. Reads only the cookie, never
        the forwarded URI or method, and returns no data. Failed attempts feed the wrong-key limit; a valid session never does."""
        if self._sessions.has(req.cookies.get(OWNER_COOKIE)):
            return await Response(status_code=204, headers={"Cache-Control": "no-store"})(scope, receive, send)
        if self._wrong_key_limited():
            return await PlainTextResponse("codeintel: too many requests", status_code=429)(scope, receive, send)
        return await PlainTextResponse(OWNER_HINT, status_code=403)(scope, receive, send)

    @staticmethod
    async def _read_capped(req: Request) -> bytes | None:
        """The request body, or None when it exceeds LOGIN_BODY_MAX (declared length checked first, then the stream is cut off)."""
        declared = req.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > LOGIN_BODY_MAX:
            return None
        chunks: list[bytes] = []
        size = 0
        async for chunk in req.stream():
            size += len(chunk)
            if size > LOGIN_BODY_MAX:
                return None
            chunks.append(chunk)
        return b"".join(chunks)

    async def _owner_login(self, req: Request, scope, receive, send):
        """POST {"ticket": …} from the login page (the ticket came in the URL fragment): burns it and sets only the owner cookie."""
        if req.method != "POST":
            return await PlainTextResponse("codeintel: use POST", status_code=405)(scope, receive, send)
        origin = req.headers.get("origin")
        if origin and origin != f"{_scheme(req)}://{req.headers.get('host', '')}":
            return await PlainTextResponse("codeintel: bad origin", status_code=403)(scope, receive, send)
        raw = await self._read_capped(req)
        if raw is None:  # oversized: counts as a failed attempt, like a wrong ticket (a valid ticket is never limited)
            if self._wrong_key_limited():
                return await PlainTextResponse("codeintel: too many requests", status_code=429)(scope, receive, send)
            return await PlainTextResponse("codeintel: request too large", status_code=413)(scope, receive, send)
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        ticket = body.get("ticket") if isinstance(body, dict) else None
        ticket = ticket if isinstance(ticket, str) else None
        if (session := self._redeem(ticket)) is not None:
            resp: Response = JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})
            resp.set_cookie(OWNER_COOKIE, session, httponly=True, samesite="strict", path="/",
                            max_age=int(SESSION_TTL_S), secure=_scheme(req) == "https")
        elif ticket and self._replayed(ticket):
            resp = PlainTextResponse(f"codeintel: {REUSED}", status_code=403)
        elif self._wrong_key_limited():
            resp = PlainTextResponse("codeintel: too many requests", status_code=429)
        else:
            resp = PlainTextResponse("codeintel: forbidden", status_code=403)
        return await resp(scope, receive, send)

    def _redeem(self, ticket: str | None) -> str | None:
        """A fresh session id for a valid unused ticket (the ticket is burnt and linked to the session); None otherwise."""
        if not self._tickets.take(ticket):
            return None
        session = secrets.token_urlsafe(32)
        session_key = self._sessions.add(session, SESSION_TTL_S)
        burnt_key = self._burnt.add(ticket or "", TICKET_TTL_S)
        self._burnt_session[burnt_key] = session_key
        return session

    def _replayed(self, ticket: str | None) -> bool:
        """True when the ticket was already used: the session it opened is revoked (the race becomes visible)."""
        burnt_key = self._burnt.find(ticket)
        if burnt_key is None:
            return False
        self._sessions.drop(self._burnt_session.pop(burnt_key, None))
        return True

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        req = Request(scope, receive)  # receive lets _owner_login read its JSON body; no other branch touches the body
        path = req.url.path
        if path == "/healthz":  # the dev-proxy never routes it without the token; only codeintel-net reaches it
            return await self.app(scope, receive, send)
        if path.startswith("/static/") and req.method in ("GET", "HEAD"):  # styles and scripts of the pages, no data;
            return await self.app(scope, receive, send)  # the key-less login page needs them too
        if path == TICKET_PATH:
            return await self._ticket(req, scope, receive, send)
        if path in (REVOKE_PATH, SESSIONS_PATH):
            return await self._owner_admin(req, scope, receive, send)
        if path == GATE_PATH:
            return await self._owner_gate(req, scope, receive, send)
        if path == LOGIN_PATH:
            return await self._owner_login(req, scope, receive, send)
        if path == "/login":
            if req.query_params.get("ticket") is not None:  # the old link form: the ticket would end up in logs and Referer
                return await PlainTextResponse(OLD_TICKET_LINK, status_code=403)(scope, receive, send)
            if self._ok(req.query_params.get("token")):
                resp = RedirectResponse("/", status_code=303)
                resp.set_cookie(COOKIE, self._token.decode(), httponly=True, samesite="strict", path="/",
                                max_age=365 * 24 * 3600, secure=_scheme(req) == "https")
            elif self._login_page is not None:  # also the page that redeems a ticket from the URL fragment
                resp = HTMLResponse(self._login_page, status_code=403)
            else:
                resp = PlainTextResponse("codeintel: forbidden", status_code=403)
            return await resp(scope, receive, send)
        session_cookie = req.cookies.get(OWNER_COOKIE)
        # an owner session is a browser credential: it never opens the MCP endpoint (clients there use the agent key header)
        is_owner = self._sessions.has(session_cookie) and not (path == MCP_PREFIX or path.startswith(MCP_PREFIX + "/"))
        if not (self._ok(req.headers.get(HEADER)) or self._ok(req.cookies.get(COOKIE)) or is_owner):
            return await PlainTextResponse("codeintel: forbidden", status_code=403)(scope, receive, send)
        if req.method not in _SAFE_METHODS:
            origin = req.headers.get("origin")
            if origin and origin != f"{_scheme(req)}://{req.headers.get('host', '')}":
                return await PlainTextResponse("codeintel: bad origin", status_code=403)(scope, receive, send)
            if owner_only(req.method, path) and not is_owner:
                return await JSONResponse({"error": "owner_required", "detail": "this change needs the owner session: "
                                           "open the page through bin/open-page.sh rules --owner"},
                                          status_code=403)(scope, receive, send)
        if path == LOGOUT_PATH:  # the owner ends their own session; nothing else does
            if req.method != "POST" or not is_owner:
                return await PlainTextResponse("codeintel: forbidden", status_code=403)(scope, receive, send)
            self._sessions.drop(self._sessions.find(session_cookie))
            resp = JSONResponse({"ok": True})
            resp.delete_cookie(OWNER_COOKIE, path="/", secure=_scheme(req) == "https", httponly=True, samesite="strict")
            return await resp(scope, receive, send)
        scope.setdefault("state", {})["owner"] = is_owner  # pages read it through /api/session
        return await self.app(scope, receive, send)
