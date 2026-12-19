"""Read-only status of the codeintel services for the portal's cards.

Every service is asked inside codeintel-net (container:port), with the agent token header and the public host name as
`Host` (the services' DNS-rebinding checks expect it). Only reading tools are called: graph `graph_info`/`project_list`,
rules `project_list`/`findings` and GET /api/projects/<p>/summary, worklog `work_list`/`buffer_summary`/`project_list`,
docs `list_libraries`, serena `get_current_config`. A service that fails becomes a card with `ok: false` and a short
reason; the others are unaffected. Answers are cached per project for `ttl` seconds.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Callable

import httpx
import yaml

PROTOCOL = "2025-06-18"
CLIENT = {"name": "codeintel-portal", "version": "1"}
DEFAULT_UPSTREAMS = {"graph": "http://codeintel-graph:8811", "rules": "http://codeintel-rules:8814",
                     "worklog": "http://codeintel-worklog:8813", "docs": "http://codeintel-docs:6280",
                     "serena": "http://codeintel-serena:9121"}
LINKS = ("worklog", "rules")     # services with a browser page
PAGE_BUDGET = 10                 # seconds for the whole status of a page (all cards at once), README «Status cards»


class UpstreamError(Exception):
    pass


def _short(e: BaseException) -> str:
    msg = str(e) or type(e).__name__
    return msg if len(msg) <= 200 else msg[:197] + "..."


def _messages(resp: httpx.Response) -> list[dict]:
    """JSON-RPC messages of a streamable-HTTP answer: plain JSON or an event stream of `data:` lines."""
    if "text/event-stream" in resp.headers.get("content-type", ""):
        out = []
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                try:
                    out.append(json.loads(line[5:].strip()))
                except ValueError:
                    continue
        return out
    try:
        data = resp.json()
    except ValueError as e:
        raise UpstreamError(f"not JSON (HTTP {resp.status_code})") from e
    return data if isinstance(data, list) else [data]


class Mcp:
    """A minimal MCP client over streamable HTTP: initialize -> initialized -> tools/call ..., session closed at the end."""

    def __init__(self, name: str, base: str, http: httpx.AsyncClient, headers: dict[str, str]):
        self.name, self.url, self.http, self.headers = name, base.rstrip("/") + "/mcp", http, dict(headers)
        self.headers.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        self.sid: str | None = None
        self.next_id = 0

    async def _post(self, body: dict) -> httpx.Response:
        h = dict(self.headers)
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        r = await self.http.post(self.url, headers=h, content=json.dumps(body))
        if r.status_code >= 400:
            raise UpstreamError(f"{self.name}: HTTP {r.status_code}")
        return r

    async def _request(self, method: str, params: dict) -> dict:
        self.next_id += 1
        rid = self.next_id
        r = await self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        for m in _messages(r):
            if m.get("id") == rid:
                if "error" in m:
                    raise UpstreamError(f"{self.name}: {_short(Exception(m['error'].get('message', 'error')))}")
                return m.get("result") or {}
        raise UpstreamError(f"{self.name}: no answer to {method}")

    async def __aenter__(self) -> "Mcp":
        r = await self._post({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                              "params": {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": CLIENT}})
        self.sid = r.headers.get("mcp-session-id")
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    async def __aexit__(self, *exc) -> None:
        if self.sid:
            try:
                await self.http.delete(self.url, headers={**self.headers, "Mcp-Session-Id": self.sid})
            except httpx.HTTPError:
                pass

    async def call(self, tool: str, args: dict | None = None) -> Any:
        res = await self._request("tools/call", {"name": tool, "arguments": args or {}})
        text = "".join(c.get("text", "") for c in res.get("content") or [] if isinstance(c, dict))
        if res.get("isError"):
            raise UpstreamError(f"{self.name}: {_short(Exception(text or 'tool error'))}")
        try:
            return json.loads(text)
        except ValueError:
            return text


def _registry(path: str | None) -> list[dict] | None:
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError):
        return None
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return None
    out = []
    for key, entry in projects.items():
        entry = entry if isinstance(entry, dict) else {}
        out.append({"key": str(key), "title": str(entry.get("title") or key), "branch": entry.get("branch")})
    return out


def _libraries(text: Any) -> list[str]:
    return sorted(m.group(1) for m in re.finditer(r"^\s*-\s+(\S+)\s*$", str(text), re.M))


def _serena(text: Any) -> dict:
    lines = str(text).splitlines()
    out: dict[str, Any] = {"projects": [], "version": None, "language_server": None, "active": None}
    in_list = False
    for line in lines:
        if in_list:
            if not line.strip() or ":" in line:
                in_list = False
            else:
                out["projects"].append(line.strip())
                continue
        if line.startswith("Available projects:"):
            in_list = True
        elif line.startswith("Serena version:"):
            out["version"] = line.split(":", 1)[1].strip()
        elif line.startswith("Language server status:"):
            out["language_server"] = line.split(":", 1)[1].strip()
        elif line.startswith("Active project:"):
            out["active"] = line.split(":", 1)[1].strip()
    return out


def timeout_card(svc: str, budget: float) -> dict:
    return {"ok": False, "timeout": True, "error": f"{svc}: no answer within {budget:g} s (timeout)"}


class Collector:
    """Status of every service for one project. All cards and the graph's freshness list are asked AT THE SAME TIME under
    one page budget (`budget`, wall time): what has not answered when it ends becomes a «timeout» card, the rest is kept,
    and the page renders. `timeout` is the per-request limit of the HTTP client."""

    def __init__(self, token: str, domain: str, upstreams: dict[str, str] | None = None, registry: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, clock: Callable[[], float] = time.monotonic,
                 ttl: float = 20, timeout: float = 8, budget: float | None = None):
        self.token, self.domain = token, domain
        self.up = {**DEFAULT_UPSTREAMS, **(upstreams or {})}
        self.registry, self.transport, self.clock, self.ttl, self.timeout = registry, transport, clock, ttl, timeout
        self.budget = PAGE_BUDGET if budget is None else budget
        self._cache: dict[str, tuple[float, Any]] = {}

    # ---------------------------------------------------------------- plumbing
    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, timeout=self.timeout, follow_redirects=False)

    def _headers(self, svc: str) -> dict[str, str]:
        return {"X-Codeintel-Token": self.token, "Host": f"{svc}.{self.domain}"}

    def _mcp(self, svc: str, http: httpx.AsyncClient) -> Mcp:
        return Mcp(svc, self.up[svc], http, self._headers(svc))

    async def _card(self, svc: str, fn) -> dict:
        """One card; the page budget (status) bounds it from outside, the HTTP client's timeout each request inside."""
        try:
            async with self._http() as http:
                card = await fn(http)
            return {"ok": True, **card}
        except httpx.TimeoutException:
            return {"ok": False, "timeout": True, "error": f"{svc}: no answer within {self.timeout:g} s (timeout)"}
        except httpx.HTTPError as e:
            return {"ok": False, "error": f"{svc} did not answer ({type(e).__name__})"}
        except UpstreamError as e:
            return {"ok": False, "error": _short(e)}
        except Exception as e:  # noqa: BLE001 — a card never breaks the page
            return {"ok": False, "error": f"{svc}: {_short(e)}"}

    async def _cached(self, key: str, make):
        hit = self._cache.get(key)
        if hit and self.clock() - hit[0] < self.ttl:
            return hit[1]
        value = await make()
        self._cache[key] = (self.clock(), value)
        return value

    # ---------------------------------------------------------------- projects
    async def _graph_projects(self) -> list[dict] | None:
        async def fetch(http):
            async with self._mcp("graph", http) as m:
                return await m.call("project_list")
        card = await self._card("graph", lambda http: _wrap(fetch(http)))
        if not card["ok"] or not isinstance(card.get("value"), dict):
            return None
        return [p for p in card["value"].get("projects") or [] if isinstance(p, dict) and p.get("name")]

    async def projects(self) -> list[dict]:
        """The project switcher: the registry file (no network). Only without a registry the graph's list is asked, and
        then inside the page budget. Freshness badges come with status() (`freshness`), inside its budget."""
        reg = _registry(self.registry)
        if reg is not None:
            return reg

        async def make():
            try:
                graph = await asyncio.wait_for(self._graph_projects(), timeout=self.budget)
            except asyncio.TimeoutError:
                graph = None
            return [{"key": p["name"], "title": p.get("title") or p["name"], "branch": p.get("branch")}
                    for p in graph or []]
        return await self._cached("*projects", make)

    # ---------------------------------------------------------------- cards
    async def _graph(self, http, project: str) -> dict:
        async with self._mcp("graph", http) as m:
            gi = await m.call("graph_info", {"project": project})
        if not isinstance(gi, dict):
            raise UpstreamError(f"graph: {_short(Exception(str(gi)))}")
        return {"stale": gi.get("stale"), "sha": (gi.get("sha") or "")[:12] or None, "branch": gi.get("branch"),
                "built_at": gi.get("built_at"), "last_success_at": gi.get("last_success_at"),
                "consecutive_failures": gi.get("consecutive_failures"), "last_error": gi.get("last_error"),
                "watcher_alive": gi.get("watcher_alive"), "reason": gi.get("reason")}

    async def _rules(self, http, project: str) -> dict:
        async with self._mcp("rules", http) as m:
            listing = await m.call("project_list")
            entry = next((p for p in (listing or {}).get("projects", []) if p.get("key") == project), None)
            if entry is None:
                return {"tracked": False}
            new = await m.call("findings", {"project": project, "severity": "critical", "new_only": True, "limit": 50})
        r = await http.get(f"{self.up['rules'].rstrip('/')}/api/projects/{project}/summary", headers=self._headers("rules"))
        if r.status_code >= 400:
            raise UpstreamError(f"rules: summary HTTP {r.status_code}")
        suites = sorted((s for s in r.json().get("suites") or [] if isinstance(s, dict)),
                        key=lambda s: s.get("received_at") or "", reverse=True)
        return {"tracked": True, "counts": entry.get("summary") or {},
                "new_critical": len((new or {}).get("findings") or []),
                "new_critical_truncated": bool((new or {}).get("truncated")),
                "suites": [{k: s.get(k) for k in ("suite", "run_id", "status", "stale", "received_at")} | {
                    "critical": (s.get("counts") or {}).get("critical", 0)} for s in suites[:8]]}

    async def _worklog(self, http, project: str) -> dict:
        async with self._mcp("worklog", http) as m:
            listing = await m.call("project_list")
            ids = [p.get("id") for p in (listing or {}).get("projects", []) if isinstance(p, dict)]
            if project not in ids:
                return {"tracked": False}
            open_rows = await m.call("work_list", {"project": project, "status": "open"})
            buf = await m.call("buffer_summary", {"project": project})
        return {"tracked": True, "open": len((open_rows or {}).get("rows") or []),
                "buffer_hours": (buf or {}).get("buffer_hours"), "done_hours": (buf or {}).get("done_hours"),
                "logged_hours": (buf or {}).get("logged_hours"), "rows": len((buf or {}).get("rows") or [])}

    async def _docs(self, http, project: str, library: str | None) -> dict:
        async with self._mcp("docs", http) as m:
            libs = _libraries(await m.call("list_libraries"))
        lib = library or f"{project}-docs"
        return {"libraries": libs, "project_library": lib, "project_library_indexed": lib in libs}

    async def _serena_card(self, http) -> dict:
        async with self._mcp("serena", http) as m:
            return _serena(await m.call("get_current_config"))

    async def status(self, project: str) -> dict:
        """Every card and the freshness list at once, under one page budget; cached for `ttl` like any answer (a hung
        service then costs one page load the whole budget, not every one)."""
        async def make():
            jobs = {
                "graph": self._card("graph", lambda h: self._graph(h, project)),
                "rules": self._card("rules", lambda h: self._rules(h, project)),
                "worklog": self._card("worklog", lambda h: self._worklog(h, project)),
                "docs": self._card("docs", lambda h: self._docs(h, project, None)),
                "serena": self._card("serena", self._serena_card),
                "*freshness": self._graph_projects(),
            }
            tasks = {name: asyncio.ensure_future(job) for name, job in jobs.items()}
            done, pending = await asyncio.wait(tasks.values(), timeout=self.budget)
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            out: dict[str, Any] = {}
            for name, t in tasks.items():
                out[name] = t.result() if t in done and not t.cancelled() and t.exception() is None else None
            fresh = out.pop("*freshness")
            cards_ = {name: card if card is not None else timeout_card(name, self.budget) for name, card in out.items()}
            freshness = {p["name"]: p.get("stale") for p in fresh or []}
            return {"project": project, "cards": cards_, "freshness": freshness}
        return await self._cached(f"status:{project}", make)


async def _wrap(coro) -> dict:
    return {"value": await coro}
