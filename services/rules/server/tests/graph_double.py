"""A fake codeintel-graph for the tests (the real ``mcp`` package, MCPServer, streamable HTTP on loopback; no network).

It answers like the real server: ``graph_info(project)`` and ``cypher(query, limit, project) -> list[dict]`` (a list answer: one text
block per row plus the structured form), records every call and takes its answers from ``state``.
"""
from __future__ import annotations

import threading
import time

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError


class GraphDouble:
    def __init__(self, port: int):
        self.port = port
        self.url = f"http://127.0.0.1:{port}/mcp"
        self.calls: list[tuple[str, dict]] = []
        self.state: dict = {"info": {"sha": "a" * 40, "stale": False}, "refs": [], "file_refs": [], "fail": None}
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def reset(self) -> None:
        self.calls.clear()
        self.state.update(info={"sha": "a" * 40, "stale": False}, refs=[], file_refs=[], fail=None)

    def _build(self) -> MCPServer:
        mcp = MCPServer("graph-double")

        @mcp.tool()
        def graph_info(project: str | None = None) -> dict:
            self.calls.append(("graph_info", {"project": project}))
            if self.state["fail"]:
                raise ToolError(self.state["fail"])
            return dict(self.state["info"])

        @mcp.tool()
        def cypher(query: str, limit: int = 200, project: str | None = None) -> list[dict]:
            self.calls.append(("cypher", {"project": project, "query": query, "limit": limit}))
            rows = self.state["file_refs"] if "FILE_REFERENCES" in query else self.state["refs"]
            return rows[:limit]

        return mcp

    def start(self) -> None:
        self._server = uvicorn.Server(uvicorn.Config(self._build().streamable_http_app(), host="127.0.0.1", port=self.port,
                                                     log_level="warning"))
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:  # a condition with a bound, not a pause
            if self._server.started:
                return
            time.sleep(0.02)
        raise RuntimeError("the fake graph did not come up")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(10)
