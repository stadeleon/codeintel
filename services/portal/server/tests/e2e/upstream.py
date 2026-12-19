"""Fake codeintel services for caddy-sso.sh: one process listens on the ports of worklog, rules and graph and answers
with what it received (did the agent key header arrive, which cookies), never echoing a header value back.

It runs on uvicorn, as the real services do. A python http.server upstream behind Caddy's `flush_interval -1` cut POST
answers short now and then (18 of 300, measured), which is a property of that server, not of the snippet under test."""
import asyncio
import os

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

AGENT = os.environ["AGENT"]
OWNER = os.environ.get("OWNER", "")
PORTS = {8813: "worklog", 8814: "rules", 8811: "graph"}
TICKET = "e2eTicket_0123456789abcdefghijABCDEFGHIJ-xy"   # the shape of a real one (43 url-safe characters)
COUNTS = {"tickets": 0, "revokes": 0}


def app_for(name: str) -> Starlette:
    async def answer(req: Request):
        await req.body()
        path = req.url.path
        if name == "rules" and path.startswith("/_auth/owner"):
            return PlainTextResponse("owner: no", status_code=403)   # no owner session is valid here: the branch refuses
        if name == "rules" and path in ("/api/owner-ticket", "/api/owner-revoke", "/api/owner-sessions"):
            # the owner endpoints the portal calls inside the network: the owner key as Bearer only
            if not OWNER or req.headers.get("authorization") != f"Bearer {OWNER}":
                return PlainTextResponse("codeintel: forbidden", status_code=403)
            if path == "/api/owner-ticket":
                COUNTS["tickets"] += 1
                return JSONResponse({"ticket": TICKET, "expires_in": 60})
            if path == "/api/owner-revoke":
                COUNTS["revokes"] += 1
                return JSONResponse({"revoked_sessions": 1, "dropped_tickets": 0})
            return JSONResponse({"sessions": 1})
        if name == "rules" and path == "/_test/counts":   # read by checks.py straight from the network, not via Caddy
            return JSONResponse(COUNTS)
        return JSONResponse({"service": name, "path": req.url.path, "method": req.method,
                             "token_ok": req.headers.get("x-codeintel-token") == AGENT,
                             "cookies": sorted(req.cookies)})
    return Starlette(routes=[Route("/{p:path}", answer, methods=["GET", "POST", "HEAD"])])


async def main():
    servers = [uvicorn.Server(uvicorn.Config(app_for(n), host="0.0.0.0", port=p, log_level="warning"))
               for p, n in PORTS.items()]
    await asyncio.gather(*(s.serve() for s in servers))


asyncio.run(main())
