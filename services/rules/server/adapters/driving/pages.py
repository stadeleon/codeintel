"""Pages for the browser: the shell (top bar, project header, tabs) and static assets. Data comes from the JSON API.

The pages carry no inline script or style, so the Content-Security-Policy can be ``default-src 'self'``.
"""
from __future__ import annotations

import html
import os
import re
from collections.abc import Callable

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
_ASSET = re.compile(r"^[a-z0-9][a-z0-9.-]*\.(?:css|js)$")
_RULE_ID = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")

# (path of the tab, label, phase in which it becomes active; 1 = active now)
_TABS = (("", "Огляд", 1), ("/findings", "Знахідки", 1), ("/trends", "Тренди", 3),
         ("/recommendations", "Рекомендації", 3), ("/discovery", "Структура й стек", 1), ("/settings", "Налаштування", 1))
_TAB_FOR_PAGE = {"overview": "", "run": "", "findings": "/findings", "trends": "/trends",
                 "recommendations": "/recommendations", "discovery": "/discovery", "settings": "/settings"}
_PHASE_HINT = {2: "З'явиться у другій фазі", 3: "З'явиться у третій фазі"}
_PAGE_PHASE = {"trends": 3, "recommendations": 3}


def login_page() -> bytes:
    with open(os.path.join(STATIC, "login.html"), "rb") as fh:
        return fh.read()


def _e(value: str) -> str:
    return html.escape(value, quote=True)


def _project_head(key: str, title: str, page: str) -> str:
    active = _TAB_FOR_PAGE.get(page, "")
    tabs = []
    for suffix, label, phase in _TABS:
        if phase > 1:
            tabs.append(f'<a class="tab" aria-disabled="true" role="link" tabindex="0" title="{_e(_PHASE_HINT[phase])}">'
                        f'{_e(label)}</a>')
        else:
            current = ' aria-current="page"' if suffix == active else ""
            tabs.append(f'<a class="tab" href="/p/{_e(key)}{suffix}"{current}>{_e(label)}</a>')
    return (
        '<div class="project-head"><div class="project-head-in">'
        '<nav class="crumbs" aria-label="Шлях"><a href="/">Проєкти</a><span aria-hidden="true">/</span>'
        f'<span class="here">{_e(title)}</span></nav>'
        f'<div class="title-row"><h1>{_e(title)}</h1><span class="key-tag">{_e(key)}</span></div>'
        '<ul class="chips" id="chips" aria-label="Налаштування проєкту"></ul>'
        f'<nav class="tabs" aria-label="Розділи проєкту">{"".join(tabs)}</nav>'
        '</div></div>')


def register_pages(mcp: MCPServer, projects: Callable[[], dict[str, str]]) -> None:
    """``projects`` returns ``{key: title}`` of the registry; a page of an unknown project is a 404."""
    with open(os.path.join(STATIC, "shell.html"), encoding="utf-8") as fh:
        shell = fh.read()

    def render(title: str, page: str, *, nav: str = "", key: str = "", project_title: str = "", rule: str = "",
               run: str = "") -> Response:
        script = ""
        if os.path.isfile(os.path.join(STATIC, "pages", f"{page}.js")):
            script = f'<script src="/static/pages/{page}.js"></script>'
            loading = '<p class="loading" id="loading">Завантаження…</p>'
        else:
            phase = _PAGE_PHASE.get(page)
            hint = _PHASE_HINT.get(phase, "Цього екрана ще немає")
            loading = f'<div class="empty"><p class="strong">{_e(hint)}</p></div>'
        body = (shell.replace("{{title}}", _e(title)).replace("{{page}}", _e(page)).replace("{{project}}", _e(key))
                .replace("{{rule}}", _e(rule)).replace("{{run}}", _e(run))
                .replace("{{nav_projects}}", ' aria-current="page"' if nav == "projects" else "")
                .replace("{{nav_catalogue}}", ' aria-current="page"' if nav == "catalogue" else "")
                .replace("{{project_head}}", _project_head(key, project_title, page) if key else "")
                .replace("{{page_script}}", script).replace("{{loading}}", loading))
        return HTMLResponse(body, headers={"Content-Security-Policy": CSP, "Cache-Control": "no-cache"})

    def not_found(what: str) -> Response:
        return PlainTextResponse(f"codeintel rules: {what} not found", status_code=404)

    @mcp.custom_route("/api/session", methods=["GET"])
    async def session(req: Request) -> Response:
        """Who is looking: the pages show the settings as read-only without the owner session."""
        return JSONResponse({"owner": bool(req.scope.get("state", {}).get("owner"))})

    @mcp.custom_route("/", methods=["GET"])
    async def main_page(_: Request) -> Response:
        return render("Проєкти — codeintel правила", "main", nav="projects")

    @mcp.custom_route("/catalogue", methods=["GET"])
    async def catalogue_page(_: Request) -> Response:
        return render("Каталог правил — codeintel правила", "catalogue", nav="catalogue")

    @mcp.custom_route("/catalogue/rules/{rule_id}", methods=["GET"])
    async def rule_page(req: Request) -> Response:
        rule_id = req.path_params["rule_id"]
        if not _RULE_ID.match(rule_id):
            return not_found("rule")
        return render(f"{rule_id} — картка правила", "rule", nav="catalogue", rule=rule_id)

    def project_page(page: str, label: str):
        async def handler(req: Request) -> Response:
            key = req.path_params["key"]
            known = projects()
            if key not in known:
                return not_found(f"project {key!r}")
            return render(f"{known[key]} — {label}", page, nav="projects", key=key, project_title=known[key])
        return handler

    for path, page, label in (("", "overview", "огляд"), ("/findings", "findings", "знахідки"),
                              ("/trends", "trends", "тренди"), ("/recommendations", "recommendations", "рекомендації"),
                              ("/discovery", "discovery", "структура й стек"), ("/settings", "settings", "налаштування")):
        mcp.custom_route(f"/p/{{key}}{path}", methods=["GET"])(project_page(page, label))

    @mcp.custom_route("/p/{key}/runs/{run_id:int}", methods=["GET"])
    async def run_page(req: Request) -> Response:
        key = req.path_params["key"]
        known = projects()
        if key not in known:
            return not_found(f"project {key!r}")
        run_id = str(req.path_params["run_id"])
        return render(f"Прогін #{run_id} — {known[key]}", "run", nav="projects", key=key, project_title=known[key],
                      run=run_id)

    def asset(sub: str):
        async def handler(req: Request) -> Response:
            name = req.path_params["name"]
            path = os.path.join(STATIC, sub, name)
            if not _ASSET.match(name) or not os.path.isfile(path):
                return not_found("asset")
            return FileResponse(path, headers={"Cache-Control": "no-cache"})
        return handler

    mcp.custom_route("/static/{name}", methods=["GET"])(asset(""))
    mcp.custom_route("/static/pages/{name}", methods=["GET"])(asset("pages"))
