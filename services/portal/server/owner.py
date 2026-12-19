"""The portal's client of the rules owner endpoints, inside codeintel-net only.

The owner key goes only as ``Authorization: Bearer`` to ``codeintel-rules:8814`` (never through the dev-proxy, never the
agent key, never in an answer or an exception message):
  POST /api/owner-ticket    a one-time ticket (60 s); the browser redeems it on the rules login page (URL fragment)
  POST /api/owner-revoke    ends every owner session and unused ticket (portal logout)
  GET  /api/owner-sessions  how many owner sessions are alive (a count, no ids)
"""
from __future__ import annotations

import re

import httpx

_TICKET = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


class OwnerError(Exception):
    pass


def login_url(domain: str, ticket: str) -> str:
    """The rules login page with the ticket in the fragment: a fragment never reaches a server or a log."""
    return f"https://rules.{domain}/login#ticket={ticket}"


class RulesOwner:
    def __init__(self, base: str, domain: str, owner_key: str, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 8):
        self.base, self.domain, self._key = base.rstrip("/"), domain, owner_key
        self.transport, self.timeout = transport, timeout

    async def _call(self, method: str, path: str) -> dict:
        headers = {"Authorization": f"Bearer {self._key}", "Host": f"rules.{self.domain}", "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout, follow_redirects=False) as http:
                r = await http.request(method, f"{self.base}{path}", headers=headers)
        except httpx.HTTPError as e:
            raise OwnerError(f"rules did not answer ({type(e).__name__})") from None
        if r.status_code != 200:
            raise OwnerError(f"rules refused {path} (HTTP {r.status_code})")
        try:
            data = r.json()
        except ValueError:
            raise OwnerError(f"rules answered {path} with something that is not JSON") from None
        if not isinstance(data, dict):
            raise OwnerError(f"rules answered {path} with an unexpected shape")
        return data

    async def ticket(self) -> str:
        t = (await self._call("POST", "/api/owner-ticket")).get("ticket")
        if not isinstance(t, str) or not _TICKET.match(t):
            raise OwnerError("rules answered /api/owner-ticket without a usable ticket")
        return t

    async def revoke(self) -> dict:
        return await self._call("POST", "/api/owner-revoke")

    async def sessions(self) -> int:
        n = (await self._call("GET", "/api/owner-sessions")).get("sessions")
        if not isinstance(n, int) or n < 0:
            raise OwnerError("rules answered /api/owner-sessions without a count")
        return n
