"""MCP tools for agents (ten). There is deliberately no tool that changes settings, overrides, the level, the catalogue
version or deletes data: that is the owner's job, on the page. This module never imports the settings service.

``discover_start`` only recounts discovery; whether the result reaches the settings is decided by the writing rule of the
service (DESIGN 13.8), which never overwrites what the owner set."""
from __future__ import annotations

import functools
import inspect
import json
from typing import Any

import anyio
from mcp import MCPError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from application.catalogue_queries import CatalogueQueries
from application.discover import Discover
from application.discovery_queries import DiscoveryQueries
from application.ingest_run import IngestRefused, RunIngest
from application.queries import Queries

_FINDING_KEYS = ("rule_id", "message", "path", "line", "symbol", "test_id", "value", "threshold", "unit")
_OUT_KEYS = ("run_id", "rule_id", "severity", "severity_source", "path", "line", "test_id", "message", "fingerprint",
             "suite", "branch", "outside_profile")



class McpToolServer(MCPServer):
    """MCPServer whose tools keep the mcp 1.x error contract: the text of the exception a tool raises reaches the
    caller («Error executing tool <name>: <text>»). SDK 2.x shows only «Error executing tool <name>» unless the tool
    raised ToolError, and our tools say why with ValueError & co. (e.g. an unknown project lists the projects).
    MCPError stays a protocol error (top-level JSON-RPC), as the SDK intends."""

    def tool(self, *args: Any, **kwargs: Any) -> Any:
        register = super().tool(*args, **kwargs)

        def decorate(fn: Any) -> Any:
            register(_reveal_errors(fn))
            return fn  # the module keeps the plain function: direct callers (tests) still see its own exceptions
        return decorate


def _reveal_errors(fn: Any) -> Any:
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(*a: Any, **kw: Any) -> Any:
            try:
                return await fn(*a, **kw)
            except (ToolError, MCPError):
                raise
            except Exception as exc:
                raise ToolError(str(exc)) from exc
    else:
        @functools.wraps(fn)
        def wrapper(*a: Any, **kw: Any) -> Any:
            try:
                return fn(*a, **kw)
            except (ToolError, MCPError):
                raise
            except Exception as exc:
                raise ToolError(str(exc)) from exc
    return wrapper


def register_mcp_tools(mcp: MCPServer, *, queries: Queries, catalogue: CatalogueQueries, ingest: RunIngest,
                       mcp_max_bytes: int, discover: Discover | None = None,
                       discovery: DiscoveryQueries | None = None) -> None:
    async def run(fn: Any) -> Any:
        return await anyio.to_thread.run_sync(fn)

    @mcp.tool()
    async def project_list() -> dict[str, Any]:
        """The projects of the registry with their profile, approaches, strictness, pinned catalogue version and
        the counters of their main branch."""
        return await run(lambda: {"projects": queries.list_projects()})

    @mcp.tool()
    async def project_show(project: str) -> dict[str, Any]:
        """Settings of `project` (read only), its exceptions, the suites of its mapping file and mapping warnings."""
        return await run(lambda: queries.project_show(project))

    @mcp.tool()
    async def rules_for(project: str, paths: list[str] | None = None, kinds: list[str] | None = None,
                        include: str = "applicable") -> dict[str, Any]:
        """The rules that apply to `project` with their effective severity. Call it at the start of a task with the
        paths you will touch: you get the rules that apply there plus the project-wide ones. `kinds` filters by check
        kind; include="all" returns every rule of the pinned version and marks which apply."""
        return await run(lambda: {"rules": queries.rules_for(project, paths=paths, kinds=kinds, include=include)})

    @mcp.tool()
    async def rule_get(id: str, version: int | None = None) -> dict[str, Any]:
        """One catalogue rule: statement, severity per level, check kinds, document, why and how (when the catalogue has them) and its history across
        versions. `version` defaults to the latest."""
        return await run(lambda: catalogue.rule(id, version))

    @mcp.tool()
    async def catalogue_info() -> dict[str, Any]:
        """Imported catalogue versions (commit SHA, rule count, rules per level) and the latest one."""
        return await run(catalogue.info)

    @mcp.tool()
    async def run_submit(project: str, suite: str, branch: str, commit: str, dirty: bool,
                         findings: list[dict[str, Any]], tool_error: int | None = None) -> dict[str, Any]:
        """Send the result of your own checks as findings (rule_id, message, path?, line?, test_id?). The severity
        always comes from the project's catalogue and level, never from you. An empty list is `invalid`, not green;
        `tool_error` (exit code) with no findings records that the tool died. Limit: about 1 MB of findings."""
        size = len(json.dumps(findings, ensure_ascii=False).encode("utf-8"))
        if size > mcp_max_bytes:
            raise ValueError(f"the findings are {size} bytes; the MCP limit is {mcp_max_bytes} bytes: "
                             "send large reports over HTTP (bin/rules-report.sh)")
        clean = [{k: f[k] for k in _FINDING_KEYS if k in f} for f in findings if isinstance(f, dict)]
        meta = {"suite": suite, "tool": "agent", "format": "canonical-json", "branch": branch, "commit": commit,
                "dirty": dirty, "trigger": "agent"}
        report: bytes | None = None
        if tool_error is not None:
            meta["tool_error"] = tool_error
        else:
            report = json.dumps({"tool": "agent", "tests_total": len(clean), "findings": clean}).encode("utf-8")
        try:
            result = await run(lambda: ingest.ingest(project, meta, report))
        except IngestRefused as exc:
            raise ValueError(exc.message) from exc
        return {"run_id": result["run_id"], "status": result["status"], "counts": result["counts"],
                "reason": result["reason"]}

    @mcp.tool()
    async def findings(project: str, branch: str | None = None, run_id: int | None = None,
                       severity: str | None = None, rule_id: str | None = None, path_prefix: str | None = None,
                       new_only: bool = False, limit: int = 100) -> dict[str, Any]:
        """Findings of `project`: the state of `branch` (default: the project's main branch) or one `run_id`.
        Filter by severity, rule, path prefix; `new_only` keeps what the previous run of the suite did not have."""
        def work() -> dict[str, Any]:
            out = queries.findings(project, branch=branch, run_id=run_id, severity=severity, rule_id=rule_id,
                                   path_prefix=path_prefix, new_only=new_only, limit=limit)
            return {"findings": [{k: f.get(k) for k in _OUT_KEYS} for f in out["findings"]],
                    "truncated": out["truncated"]}
        return await run(work)

    @mcp.tool()
    async def run_compare(project: str, base: str, head: str) -> dict[str, Any]:
        """Compare the state of two branches of `project` by finding fingerprints: `new` (in `head` only), `fixed`
        (in `base` only) and `unchanged`. The state of a branch is the last run of every suite on it. Call it before
        a merge with base = the project's main branch and head = the ticket branch, and name new critical findings."""
        return await run(lambda: queries.run_compare(project, base, head))
    if discover is not None and discovery is not None:
        @mcp.tool()
        async def discover_start(project: str) -> dict[str, Any]:
            """Recount discovery for `project`: the settings that follow from the head of its registry branch (type, approaches,
            process, facets, level, stack). Returns {discovery_id, status, commit, deduped, settings_effect}. You do not choose
            any value: discovery writes the settings by itself only while they were set by discovery and never overwrites what
            the owner set (`settings_effect` is then `pending`)."""
            return await run(lambda: discover.run(project, "mcp"))

        @mcp.tool()
        async def discover_status(project: str, discovery_id: int | None = None) -> dict[str, Any]:
            """The state of discovery for `project` (the latest record, or `discovery_id`): proposal, counts of the evidence,
            `set_by` of the settings and what discovery sees that the owner has not taken (`pending`)."""
            return await run(lambda: discovery.status(project, discovery_id))

