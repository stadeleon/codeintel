"""codeintel-portal: the home page of codeintel and the single sign-in check of *.codeintel.localhost.

Routes
  GET  /healthz          open: "ok"
  GET  /auth             Caddy forward_auth: 200 if the X-Codeintel-Token header is the agent token or the session cookie
                         is valid; otherwise a browser (Accept: text/html) gets 302 to /login?next=<original URL>, anything
                         else 403. Caddy answers /auth on the public site with 404: only forward_auth reaches it.
  GET  /login            the form (open); already signed in -> straight to `next`
  POST /login            password -> session cookie on the whole domain (HttpOnly, Secure, SameSite=Lax, 7 days); with the
                         checkbox `owner` also the rules owner step (below)
  POST /owner            the rules owner step for a signed-in browser: the password again (a fresh check, the same
                         throttle as the login); the agent key header is not a credential here
  POST /logout           clears the cookie; with a valid session it also ends EVERY rules owner session (rules revoke)
  GET  /                 status cards, links to the service pages, project switcher, rules owner state and step
  GET  /api/status       the same data as JSON (with the owner state)
  GET  /static/*         stylesheet

Rules owner mode (README, «Rules owner mode through the portal»): a portal session is NOT the owner. The owner step asks
rules for a one-time ticket with the owner key (inside codeintel-net, owner.py) and answers 303 to the rules login page
with the ticket in the URL fragment; rules redeems it for its own owner cookie, as with bin/open-page.sh rules --owner.
The owner key never leaves this process: no answer, log line or exception message carries it.
"""
from __future__ import annotations

import asyncio
import hmac
import html
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import auth
import cards
import owner as ownermod

HERE = os.path.dirname(os.path.abspath(__file__))
LOGIN_LIMIT = 10          # failed logins per client address ...
LOGIN_WINDOW = 15 * 60    # ... within this many seconds lock the login for that address
PORT = 8815
CARD_ORDER = ("graph", "rules", "worklog", "docs", "serena")


@dataclass
class Config:
    token: str
    password: str
    domain: str = "codeintel.localhost"
    session_ttl: int = 7 * 24 * 3600
    registry: str | None = None
    upstreams: dict[str, str] | None = None
    owner_token: str | None = None   # rules owner key: the owner step and logout's revoke; absent -> both are off
    page_budget: float = cards.PAGE_BUDGET   # seconds for a whole page: cards and owner state asked at the same time

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Config":
        token = env.get("CODEINTEL_PROXY_TOKEN", "")
        password = env.get("CODEINTEL_PORTAL_PASSWORD", "")
        for name, value in (("CODEINTEL_PROXY_TOKEN", token), ("CODEINTEL_PORTAL_PASSWORD", password)):
            if not value.strip():
                raise SystemExit(f"codeintel-portal: {name} is not set (secrets.env; ./up.sh passes it)")
        owner_token = env.get("CODEINTEL_OWNER_TOKEN", "").strip() or None
        if owner_token is not None and hmac.compare_digest(owner_token.encode(), token.encode()):
            raise SystemExit("codeintel-portal: CODEINTEL_OWNER_TOKEN must differ from CODEINTEL_PROXY_TOKEN")
        days = float(env.get("PORTAL_SESSION_DAYS", "7"))
        ups = {k: env[f"PORTAL_UPSTREAM_{k.upper()}"] for k in cards.DEFAULT_UPSTREAMS if env.get(f"PORTAL_UPSTREAM_{k.upper()}")}
        return cls(token=token, password=password, domain=env.get("PORTAL_DOMAIN", "codeintel.localhost").strip().lower(),
                   session_ttl=int(days * 24 * 3600), registry=env.get("PORTAL_REGISTRY", "/registry.yaml"),
                   upstreams=ups or None, owner_token=owner_token)


OWNER_NOTICES = {  # ?owner=<key> on the home and login pages: what happened to the owner part of a step or a logout
    "failed": "The rules owner step failed: rules did not give a ticket. You are signed in to the portal only.",
    "revoke-failed": "Signed out of the portal, but the rules owner sessions could not be ended: rules did not answer. "
                     "Sign in and log out again, or restart rules (that ends every owner session).",
}


# ---------------------------------------------------------------------------------------------------------- helpers

def _csp(domain: str) -> str:
    # form-action also governs the redirect after POST /login, which may lead to a service page on a subdomain
    hosts = f"https://{domain} http://{domain} https://*.{domain} http://*.{domain}"
    return ("default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
            f"form-action 'self' {hosts}")


def _client(req: Request) -> str:
    # Caddy's reverse_proxy replaces X-Forwarded-For from untrusted clients with the address it saw; the last entry is
    # the one Caddy added.
    xff = [p.strip() for p in req.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    return xff[-1] if xff else (req.client.host if req.client else "?")


def _scheme(req: Request) -> str:
    return "https" if req.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https" else "http"


def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v), quote=True)


class Portal:
    def __init__(self, config: Config, status, clock: Callable[[], float], owner=None):
        self.cfg, self.status, self.clock, self.owner = config, status, clock, owner
        self.sessions = auth.Sessions(auth.session_key(config.token, config.password), ttl=config.session_ttl, clock=clock)
        self.throttle = auth.Throttle(limit=LOGIN_LIMIT, window=LOGIN_WINDOW, clock=clock)

    # ------------------------------------------------------------------ access
    def header_ok(self, req: Request) -> bool:
        v = req.headers.get("x-codeintel-token")
        return bool(v) and hmac.compare_digest(v.encode(), self.cfg.token.encode())

    def session_ok(self, req: Request) -> bool:
        return self.sessions.valid(req.cookies.get(auth.COOKIE))

    def allowed(self, req: Request) -> bool:
        return self.header_ok(req) or self.session_ok(req)

    def same_origin(self, req: Request) -> bool:
        origin = req.headers.get("origin")
        if not origin:
            return True      # same-origin form posts from older browsers; SameSite=Lax keeps cross-site posts cookieless
        d = self.cfg.domain
        return origin.lower() in (f"https://{d}", f"http://{d}")

    def secure_headers(self, resp: Response, no_store: bool = True) -> Response:
        resp.headers["Content-Security-Policy"] = _csp(self.cfg.domain)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if no_store:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    def login_url(self, nxt: str) -> str:
        return f"https://{self.cfg.domain}/login?next={quote(nxt, safe='')}"

    # ------------------------------------------------------------------ routes
    async def healthz(self, req: Request) -> Response:
        return PlainTextResponse("ok")

    async def check(self, req: Request) -> Response:
        if self.allowed(req):
            return Response(status_code=200)
        if auth.wants_html(req.headers.get("accept")):
            host = req.headers.get("x-forwarded-host") or req.headers.get("host") or self.cfg.domain
            uri = req.headers.get("x-forwarded-uri") or "/"
            original = auth.safe_next(f"{_scheme(req)}://{host.split(',')[0].strip()}{uri}", self.cfg.domain)
            return RedirectResponse(self.login_url(original), status_code=302)
        return PlainTextResponse("codeintel: forbidden", status_code=403)

    def _login_page(self, nxt: str, error: str = "", code: int = 200, notice: str = "") -> Response:
        err = f'<p class="error" role="alert">{_e(error)}</p>' if error else ""
        note = f'<p class="error" role="status">{_e(notice)}</p>' if notice else ""
        owner_box = ('<label class="check"><input type="checkbox" name="owner" value="on"> also sign in as rules owner '
                     '(may change rules settings and exceptions)</label>' if self.owner is not None else "")
        body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>codeintel — sign in</title><link rel="stylesheet" href="/static/portal.css"></head>
<body class="login"><main class="login-box">
<h1>codeintel</h1>{note}
<form method="post" action="/login">
<label for="password">Password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
<input type="hidden" name="next" value="{_e(nxt)}">
{owner_box}
<button type="submit">Sign in</button>
</form>{err}
<p class="hint">The password is <code>CODEINTEL_PORTAL_PASSWORD</code> in <code>secrets.env</code> of the codeintel core.</p>
</main></body></html>"""
        return self.secure_headers(HTMLResponse(body, status_code=code))

    async def login_form(self, req: Request) -> Response:
        nxt = auth.safe_next(req.query_params.get("next"), self.cfg.domain)
        notice = OWNER_NOTICES.get(req.query_params.get("owner", ""), "")
        if self.session_ok(req) and not notice:
            return self.secure_headers(RedirectResponse(nxt, status_code=303))
        return self._login_page(nxt, notice=notice)

    def _password_checked(self, req: Request, password: str) -> str | None:
        """None if the password is right; otherwise "locked" or "wrong" (the throttle counts it). One throttle for the
        login and the owner step: brute force on either locks both for the client address."""
        who = _client(req)
        if self.throttle.locked(who):
            return "locked"
        if not auth.password_ok(password, self.cfg.password):
            self.throttle.failed(who)
            return "wrong"
        self.throttle.succeeded(who)
        return None

    async def _owner_redirect(self) -> str:
        """Where the browser goes for the owner step: the rules login page with a fresh ticket, or the notice."""
        try:
            return ownermod.login_url(self.cfg.domain, await self.owner.ticket())
        except ownermod.OwnerError:
            return "/?owner=failed"

    async def login(self, req: Request) -> Response:
        if not self.same_origin(req):
            return self.secure_headers(PlainTextResponse("codeintel: bad origin", status_code=403))
        form = await req.form()
        nxt = auth.safe_next(str(form.get("next") or ""), self.cfg.domain)
        bad = self._password_checked(req, str(form.get("password") or ""))
        if bad == "locked":
            return self._login_page(nxt, "Too many failed attempts. Wait 15 minutes.", 429)
        if bad == "wrong":
            return self._login_page(nxt, "Wrong password.", 401)
        target = nxt
        if form.get("owner") == "on" and self.owner is not None:
            target = await self._owner_redirect()
        resp = RedirectResponse(target, status_code=303)
        resp.set_cookie(auth.COOKIE, self.sessions.issue(), max_age=self.cfg.session_ttl, path="/",
                        domain=self.cfg.domain, secure=True, httponly=True, samesite="lax")
        return self.secure_headers(resp)

    async def owner_step(self, req: Request) -> Response:
        """The rules owner step of a signed-in browser. Only a portal session and the password in the form qualify: the
        agent key header is never a credential here (an agent must not reach the owner's rights)."""
        if not self.same_origin(req):
            return self.secure_headers(PlainTextResponse("codeintel: bad origin", status_code=403))
        if not self.session_ok(req):
            return self.secure_headers(PlainTextResponse("codeintel: sign in first", status_code=403))
        if self.owner is None:
            return self.secure_headers(PlainTextResponse("codeintel: the rules owner key is not configured", status_code=503))
        form = await req.form()
        bad = self._password_checked(req, str(form.get("password") or ""))
        if bad == "locked":
            return self.secure_headers(PlainTextResponse("codeintel: too many failed attempts, wait 15 minutes",
                                                         status_code=429))
        if bad == "wrong":
            return self.secure_headers(PlainTextResponse("codeintel: wrong password", status_code=401))
        return self.secure_headers(RedirectResponse(await self._owner_redirect(), status_code=303))

    async def logout(self, req: Request) -> Response:
        if not self.same_origin(req):
            return self.secure_headers(PlainTextResponse("codeintel: bad origin", status_code=403))
        target = "/login"
        # only a signed-in browser ends the owner sessions: the agent key or a stranger cannot do it through the portal
        if self.owner is not None and self.session_ok(req):
            try:
                await self.owner.revoke()
            except ownermod.OwnerError:
                target = "/login?owner=revoke-failed"
        resp = RedirectResponse(target, status_code=303)
        resp.delete_cookie(auth.COOKIE, path="/", domain=self.cfg.domain, secure=True, httponly=True, samesite="lax")
        return self.secure_headers(resp)

    async def owner_state(self) -> str:
        if self.owner is None:
            return "not configured"
        try:
            n = await self.owner.sessions()
        except ownermod.OwnerError:
            return "unknown"
        return f"on ({n} session{'s' if n != 1 else ''})" if n else "off"

    def _deny(self, req: Request, nxt: str) -> Response:
        if auth.wants_html(req.headers.get("accept")):
            return RedirectResponse(f"/login?next={quote(nxt, safe='')}", status_code=302)
        return PlainTextResponse("codeintel: forbidden", status_code=403)

    async def _bounded(self, coro, fallback):
        """`coro` within the page budget, else `fallback` (the collector keeps its own budget; this one also covers a
        collector or an owner client that does not keep it)."""
        try:
            return await asyncio.wait_for(coro, timeout=self.cfg.page_budget)
        except asyncio.TimeoutError:
            return fallback

    async def _page(self, req: Request) -> tuple[list[dict], str | None, dict, str]:
        """Projects, the selected one, its status and the owner state: the status and the owner state at the same time,
        each within the page budget; whatever does not answer in time is shown as unknown/timeout."""
        projects = await self._bounded(self.status.projects(), [])
        keys = [p["key"] for p in projects]
        want = req.query_params.get("project")
        project = want if want in keys else (keys[0] if keys else None)
        empty = {"project": project, "cards": {}, "freshness": {}}
        timed_out = {"project": project, "freshness": {},
                     "cards": {n: cards.timeout_card(n, self.cfg.page_budget) for n in CARD_ORDER}}
        data, owner = await asyncio.gather(
            self._bounded(self.status.status(project), timed_out) if project else _value(empty),
            self._bounded(self.owner_state(), "unknown"))
        fresh = data.get("freshness") or {}
        projects = [{**p, "stale": fresh.get(p["key"], p.get("stale"))} for p in projects]
        return projects, project, data, owner

    async def api_status(self, req: Request) -> Response:
        if not self.allowed(req):
            return self._deny(req, "/")
        projects, _, data, owner = await self._page(req)
        return self.secure_headers(JSONResponse({**data, "projects": projects, "owner": owner}))

    async def home(self, req: Request) -> Response:
        if not self.allowed(req):
            return self._deny(req, "/")
        projects, project, data, owner = await self._page(req)
        notice = OWNER_NOTICES.get(req.query_params.get("owner", ""), "")
        return self.secure_headers(HTMLResponse(self._home_page(projects, project, data.get("cards") or {},
                                                                signed_in=self.session_ok(req),
                                                                owner=owner, notice=notice)))

    # ------------------------------------------------------------------ rendering
    def _owner_box(self, state: str, signed_in: bool) -> str:
        step = ""
        if signed_in and self.owner is not None:
            step = ('<form method="post" action="/owner" class="owner-step">'
                    '<label for="owner-password">Password</label>'
                    '<input id="owner-password" name="password" type="password" autocomplete="current-password" required>'
                    '<button type="submit">Become rules owner</button></form>')
        return (f'<section class="owner"><strong>Rules owner: {_e(state)}</strong>'
                '<span class="hint"> — owner rights change rules settings and exceptions; they are a separate step, '
                'and logging out of the portal ends every owner session.</span>'
                f'{step}</section>')

    def _home_page(self, projects: list[dict], project: str | None, c: dict, signed_in: bool, owner: str = "",
                   notice: str = "") -> str:
        d = self.cfg.domain
        switch = "".join(
            f'<a class="proj{" current" if p["key"] == project else ""}" href="/?project={quote(p["key"], safe="")}">'
            f'{_e(p.get("title") or p["key"])}{_badge(p.get("stale"))}</a>' for p in projects) or "<em>no projects in the registry</em>"
        links = "".join(f'<a class="svc" href="https://{s}.{d}/">{s.capitalize()}</a>' for s in cards.LINKS)
        logout = ('<form method="post" action="/logout" class="logout"><button type="submit">Log out</button></form>'
                  if signed_in else "")
        body = "".join(_render(name, c.get(name) or {"ok": False, "error": "no data"}) for name in
                       CARD_ORDER)
        return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>codeintel</title><link rel="stylesheet" href="/static/portal.css"></head>
<body><header><h1>codeintel</h1><nav class="links">{links}</nav>{logout}</header>
{f'<p class="error notice" role="status">{_e(notice)}</p>' if notice else ""}
{self._owner_box(owner, signed_in)}
<nav class="projects" aria-label="Projects">{switch}</nav>
<main class="cards">{body}</main>
<footer>Read-only status, cached for a few seconds. Rules owner without the portal: bin/open-page.sh rules --owner.</footer>
</body></html>"""


async def _value(v):
    return v


def _badge(stale: Any) -> str:
    if stale is True:
        return ' <span class="badge warn">stale</span>'
    if stale is False:
        return ' <span class="badge ok">fresh</span>'
    return ""


def _rows(pairs: list[tuple[str, Any]]) -> str:
    return "<dl>" + "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in pairs if v is not None) + "</dl>"


def _render(name: str, card: dict) -> str:
    title = {"graph": "Graph", "rules": "Rules", "worklog": "Worklog", "docs": "Docs", "serena": "Serena"}[name]
    if not card.get("ok"):
        inner = f'<p class="error">{_e(card.get("error") or "unavailable")}</p>'
        cls = "bad"
    elif card.get("tracked") is False:
        inner, cls = "<p>This project is not configured in this service.</p>", "muted"
    elif name == "graph":
        cls = "warn" if card.get("stale") else "good"
        inner = _rows([("freshness", "stale" if card.get("stale") else "fresh"), ("branch", card.get("branch")),
                       ("commit", card.get("sha")), ("built", card.get("built_at")),
                       ("last success", card.get("last_success_at")),
                       ("failures in a row", card.get("consecutive_failures")),
                       ("watcher alive", card.get("watcher_alive")), ("reason", card.get("reason")),
                       ("last error", card.get("last_error"))])
    elif name == "rules":
        counts = card.get("counts") or {}
        new = card.get("new_critical") or 0
        cls = "warn" if new or counts.get("critical") else "good"
        suites = "".join(
            f'<li><span class="suite">{_e(s.get("suite"))}</span> run {_e(s.get("run_id"))}: {_e(s.get("status"))}'
            f'{" (stale)" if s.get("stale") else ""}, critical {_e(s.get("critical"))}'
            f' <span class="at">{_e(s.get("received_at"))}</span></li>' for s in card.get("suites") or [])
        inner = (_rows([("critical", counts.get("critical")), ("warning", counts.get("warning")),
                        ("new critical", f"{new}{'+' if card.get('new_critical_truncated') else ''}")])
                 + (f'<h3>Recent runs</h3><ul class="runs">{suites}</ul>' if suites else ""))
    elif name == "worklog":
        cls = "good"
        inner = _rows([("open records", card.get("open")), ("buffer, h", card.get("buffer_hours")),
                       ("buffer rows", card.get("rows")), ("done, h", card.get("done_hours")),
                       ("logged, h", card.get("logged_hours"))])
    elif name == "docs":
        cls = "good" if card.get("project_library_indexed") else "warn"
        libs = ", ".join(card.get("libraries") or []) or "none"
        inner = _rows([("project documents", f'{card.get("project_library")}: '
                                             f'{"indexed" if card.get("project_library_indexed") else "not indexed"}'),
                       ("libraries", libs)])
    else:
        cls = "good" if card.get("language_server") == "ready" else "warn"
        inner = _rows([("projects", ", ".join(card.get("projects") or []) or "none"), ("active", card.get("active")),
                       ("language server", card.get("language_server")), ("version", card.get("version"))])
    return f'<section class="card {cls}"><h2>{title}</h2>{inner}</section>'


def create_app(config: Config, status=None, clock: Callable[[], float] = time.time, owner=None) -> Starlette:
    status = status or cards.Collector(config.token, config.domain, config.upstreams, config.registry,
                                       budget=config.page_budget)
    if owner is None and config.owner_token:
        rules = (config.upstreams or {}).get("rules") or cards.DEFAULT_UPSTREAMS["rules"]
        owner = ownermod.RulesOwner(rules, config.domain, config.owner_token)
    p = Portal(config, status, clock, owner)
    routes = [
        Route("/healthz", p.healthz, methods=["GET"]),
        Route("/auth", p.check, methods=["GET", "HEAD"]),
        Route("/login", p.login_form, methods=["GET"]),
        Route("/login", p.login, methods=["POST"]),
        Route("/owner", p.owner_step, methods=["POST"]),
        Route("/logout", p.logout, methods=["POST"]),
        Route("/", p.home, methods=["GET"]),
        Route("/api/status", p.api_status, methods=["GET"]),
        Mount("/static", app=StaticFiles(directory=os.path.join(HERE, "static")), name="static"),
    ]
    app = Starlette(routes=routes)
    app.state.status = status
    app.state.portal = p
    return app


def main() -> None:
    import uvicorn
    config = Config.from_env(os.environ)
    uvicorn.run(create_app(config), host="0.0.0.0", port=PORT, log_level="info", access_log=False,
                proxy_headers=False)


if __name__ == "__main__":
    main()
