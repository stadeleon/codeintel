"""The code graph (codeintel-graph) as a source of usage weights (DESIGN 15.2), read through its MCP endpoint.

Read only, and EVERY call carries ``project``. The query folds references to directories inside the database (a project
can have thousands of file pairs and ``cypher`` returns at most ``limit`` rows); an answer of exactly ``limit`` rows is
reported as ``truncated`` and never passed off as complete. A graph that does not answer, or does not know the project,
is ``unavailable``: the structure step then goes on with the imports alone.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from ports.discovery import GraphInfo, GraphUses

log = logging.getLogger("rules")
_TIMEOUT_S = 60


def _leaves(exc: BaseException) -> list[BaseException]:
    """The real errors under (nested) ExceptionGroups: an anyio task group wraps every failure of the MCP client in one."""
    inner = getattr(exc, "exceptions", None)
    if not inner:
        return [exc]
    return [leaf for sub in inner for leaf in _leaves(sub)]


def explain_failure(exc: BaseException) -> str:
    """A short reason for the page, in English: unreachable, timeout, auth, a missing endpoint or a failed server."""
    leaves = _leaves(exc)
    names = {type(e).__name__ for e in leaves}
    text = "; ".join(f"{type(e).__name__}: {str(e)[:100]}" for e in leaves[:2])
    status = next((getattr(getattr(e, "response", None), "status_code", None) for e in leaves
                   if getattr(getattr(e, "response", None), "status_code", None)), None)
    if isinstance(exc, asyncio.TimeoutError) or names & {"TimeoutError", "ReadTimeout", "ConnectTimeout", "TimeoutException"}:
        return f"timeout: the graph did not answer within {_TIMEOUT_S} s"
    if status in (401, 403):
        return f"auth: the graph refused access (HTTP {status})"
    if status == 404:
        return "not-found: no MCP endpoint at the graph URL (HTTP 404)"
    if status:
        return f"server-error: the graph answered HTTP {status}"
    if names & {"ConnectError", "ConnectionError", "ConnectionRefusedError", "gaierror", "OSError", "ConnectTimeout"}:
        return f"unreachable: cannot connect to the graph ({text})"
    return f"failed: {text}"


def _fold(column: str, depth: int) -> str:
    return f"regexp_extract({column}, '^((?:[^/]+/){{1,{int(depth)}}})', 1)"


def _literal(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _not_matching(exclude: str, *columns: str) -> str:
    """`` AND NOT regexp_matches(col, '…')`` for each column: the files of tests are no use of the code (DESIGN 15.2)."""
    return "".join(f" AND NOT regexp_matches({c}, {_literal(exclude)})" for c in columns) if exclude else ""


def references_query(depth: int, exclude: str = "") -> str:
    return (f"MATCH (a:Symbol)-[r:REFERENCES]->(b:Symbol) WHERE b.external = false AND r.file <> b.file"
            f"{_not_matching(exclude, 'r.file', 'b.file')} "
            f"RETURN {_fold('r.file', depth)} AS src, {_fold('b.file', depth)} AS dst, count(*) AS n")


def file_references_query(depth: int, exclude: str = "") -> str:
    return (f"MATCH (f:File)-[r:FILE_REFERENCES]->(s:Symbol) WHERE s.external = false AND f.path <> s.file"
            f"{_not_matching(exclude, 'f.path', 's.file')} "
            f"RETURN {_fold('f.path', depth)} AS src, {_fold('s.file', depth)} AS dst, count(*) AS n")


class McpGraph:
    def __init__(self, url: str):
        self._url = url

    def info(self, project: str) -> GraphInfo | None:
        try:
            return asyncio.run(asyncio.wait_for(self._info(project), _TIMEOUT_S))
        except Exception as exc:
            reason = explain_failure(exc)
            log.warning("graph of project %s does not answer: %s", project, reason)
            return GraphInfo(sha=None, stale=False, failure=reason)

    async def _info(self, project: str) -> GraphInfo:
        async with streamablehttp_client(self._url) as (read, write, _close):
            async with ClientSession(read, write) as session:
                await session.initialize()
                got = await self._call(session, "graph_info", {"project": project})
                return GraphInfo(sha=got.get("sha"), stale=bool(got.get("stale")))

    def uses(self, project: str, fold_depth: int, limit: int, exclude: str = "") -> GraphUses:
        try:
            return asyncio.run(asyncio.wait_for(self._uses(project, fold_depth, limit, exclude), _TIMEOUT_S))
        except Exception as exc:  # the graph is optional: whatever goes wrong, the structure step goes on without it
            log.warning("graph of project %s is unavailable: %s", project, explain_failure(exc))
            return GraphUses(pairs={}, status="unavailable", reason=explain_failure(exc))

    async def _uses(self, project: str, fold_depth: int, limit: int, exclude: str) -> GraphUses:
        async with streamablehttp_client(self._url) as (read, write, _close):
            async with ClientSession(read, write) as session:
                await session.initialize()
                info = await self._call(session, "graph_info", {"project": project})
                pairs: dict[tuple[str, str], int] = {}
                truncated = False
                for query in (references_query(fold_depth, exclude), file_references_query(fold_depth, exclude)):
                    rows = (await self._call(session, "cypher", {"project": project, "query": query, "limit": limit})
                            ).get("result", [])
                    truncated = truncated or len(rows) >= limit
                    for row in rows:
                        src, dst, n = str(row["src"]).rstrip("/"), str(row["dst"]).rstrip("/"), int(row["n"])
                        if src and dst:
                            pairs[(src, dst)] = pairs.get((src, dst), 0) + n
                return GraphUses(pairs=pairs, status="truncated" if truncated else "ok", sha=info.get("sha"),
                                 stale=bool(info.get("stale")),
                                 reason="the answer has exactly `limit` rows and may be cut" if truncated else None)

    @staticmethod
    async def _call(session: ClientSession, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await session.call_tool(tool, args)
        blocks = [getattr(c, "text", "") for c in result.content]
        if result.isError:
            raise RuntimeError(f"{tool}: {' '.join(blocks)[:200]}")
        doc = result.structuredContent  # a list answer comes as one block per row; the structured form keeps it whole
        if doc is None:
            doc = json.loads(blocks[0]) if len(blocks) == 1 else {"result": [json.loads(b) for b in blocks]}
        if not isinstance(doc, dict):
            raise RuntimeError(f"{tool}: unexpected answer")
        return doc
