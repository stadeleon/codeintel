"""JSON API routes. The adapter only translates HTTP to application calls; it knows no storage."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

import anyio
import yaml
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from application.import_catalogue import DirtyTree, HeadMismatch
from application.catalogue_queries import CatalogueQueries
from application.discover import Discover
from application.discovery_queries import DiscoveryQueries
from application.ingest_run import IngestRefused, RunIngest
from application.project_admin import BadInput, ProjectAdmin, Refused
from application.queries import Queries
from domain.catalogue import CatalogueError
from ports.catalogue import SourceError
from ports.projects import UnknownProject

_SHA = re.compile(r"^[0-9a-f]{40}$")


def _bad(field: str, message: str, status: int = 422) -> JSONResponse:
    return JSONResponse({"error": message, "field": field}, status_code=status)


def register_catalogue_routes(mcp: MCPServer, import_catalogue: Callable[[str, bool], dict[str, Any]]) -> None:
    @mcp.custom_route("/api/catalogue/import", methods=["POST"])
    async def catalogue_import(req: Request) -> Response:
        try:
            body = await req.json()
        except ValueError:
            return _bad("body", "the body must be a JSON object")
        if not isinstance(body, dict):
            return _bad("body", "the body must be a JSON object")
        sha, dirty = body.get("sha"), body.get("dirty", False)
        if not isinstance(sha, str) or not _SHA.match(sha):
            return _bad("sha", "must be a 40-character lowercase hex commit SHA")
        if not isinstance(dirty, bool):
            return _bad("dirty", "must be a boolean")
        try:
            result = await anyio.to_thread.run_sync(lambda: import_catalogue(sha, dirty))
        except CatalogueError as exc:
            return JSONResponse({"error": "the catalogue breaks the contract",
                                 "errors": [{"path": p, "message": m} for p, m in exc.errors]}, status_code=422)
        except (DirtyTree, HeadMismatch) as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except SourceError as exc:
            return JSONResponse({"error": str(exc)}, status_code=503)
        return JSONResponse(result)


def _refused(exc: IngestRefused) -> JSONResponse:
    body: dict[str, Any] = {"error": exc.message}
    if exc.field:
        body["field"] = exc.field
    return JSONResponse(body, status_code=exc.status)


async def _json_body(req: Request) -> Any:
    try:
        return await req.json()
    except ValueError:
        return None


async def _respond(work: Callable[[], Any]) -> Response:
    """Run blocking application code off the event loop and turn its refusals into HTTP answers."""
    try:
        result = await anyio.to_thread.run_sync(work)
    except UnknownProject as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except IngestRefused as exc:
        return _refused(exc)
    except BadInput as exc:
        return JSONResponse({"error": exc.message, "field": exc.field}, status_code=422)
    except Refused as exc:
        return JSONResponse({"error": exc.message}, status_code=exc.status)
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    if isinstance(result, Response):
        return result
    return JSONResponse(result)


def register_project_routes(mcp: MCPServer, *, ingest: RunIngest, queries: Queries, admin: ProjectAdmin,
                            catalogue: CatalogueQueries, max_bytes: int, read_raw: Callable[[str, str], bytes | None],
                            raw_exists: Callable[[str, str], bool],
                            project_keys: Callable[[], list[str]], discover: Discover | None = None,
                            discovery: DiscoveryQueries | None = None) -> None:
    @mcp.custom_route("/api/projects/{project}/runs", methods=["POST"])
    async def post_run(req: Request) -> Response:
        project = req.path_params["project"]
        try:
            ingest.require_project(project)
            declared = req.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes + 65536:
                raise IngestRefused(413, f"the request is {declared} bytes; the report limit is {max_bytes}")
            # read the body ourselves with a cap: a chunked upload has no Content-Length to check
            chunks: list[bytes] = []
            size = 0
            async for chunk in req.stream():
                size += len(chunk)
                if size > max_bytes + 65536:
                    raise IngestRefused(413, f"the request is larger than the report limit of {max_bytes} bytes")
                chunks.append(chunk)
            body = b"".join(chunks)

            async def replay() -> dict[str, Any]:
                return {"type": "http.request", "body": body, "more_body": False}

            form = await Request(req.scope, replay).form()
            meta_text = form.get("meta")
            if not isinstance(meta_text, str):
                raise IngestRefused(422, "the multipart field `meta` (a JSON object) is required", "meta")
            try:
                meta = json.loads(meta_text)
            except ValueError as exc:
                raise IngestRefused(422, f"`meta` is not valid JSON: {exc}", "meta") from exc
            part = form.get("report")
            report = await part.read() if part is not None and not isinstance(part, str) else None
            await form.close()  # the replayed upload files are released here, not left to the garbage collector
        except IngestRefused as exc:
            return _refused(exc)
        return await _respond(lambda: ingest.ingest(project, meta, report))

    @mcp.custom_route("/api/projects", methods=["GET"])
    async def projects_list(_: Request) -> Response:
        return await _respond(lambda: {"projects": queries.list_projects()})

    @mcp.custom_route("/api/projects/{project}", methods=["GET"])
    async def project_detail(req: Request) -> Response:
        return await _respond(lambda: queries.project_show(req.path_params["project"]))

    @mcp.custom_route("/api/projects/{project}/summary", methods=["GET"])
    async def summary(req: Request) -> Response:
        return await _respond(
            lambda: queries.summary(req.path_params["project"], req.query_params.get("branch") or None))

    @mcp.custom_route("/api/projects/{project}/settings", methods=["GET", "PUT"])
    async def settings(req: Request) -> Response:
        project = req.path_params["project"]
        if req.method == "GET":
            return await _respond(lambda: admin.view(project))
        body = await _json_body(req)
        return await _respond(lambda: admin.save(project, body))


    if discover is not None and discovery is not None:
        @mcp.custom_route("/api/projects/{project}/discoveries", methods=["GET", "POST"])
        async def discoveries(req: Request) -> Response:
            project = req.path_params["project"]
            if req.method == "GET":
                raw = req.query_params.get("limit")
                if raw is not None and not raw.isdigit():
                    return _bad("limit", "limit must be a positive integer")
                return await _respond(lambda: discovery.history(project, int(raw) if raw else 50))

            def recount() -> Response:
                queries.require_project(project)
                result = discover.run(project, "page")
                return JSONResponse(result, status_code=200 if result["deduped"] or result["status"] in (
                    "disabled", "skipped") else 202)
            return await _respond(recount)

        @mcp.custom_route("/api/projects/{project}/discoveries/{discovery_id:int}", methods=["GET", "PUT"])
        async def discovery_detail(req: Request) -> Response:
            project, did = req.path_params["project"], req.path_params["discovery_id"]
            if req.method == "GET":
                return await _respond(lambda: discovery.get(project, did))
            body = await _json_body(req)  # PUT: the host part (discover.sh); it can change nothing but that part
            if discovery.structure is None:
                return _bad("discovery", "the structure step is not configured", 404)
            host = discovery.structure
            return await _respond(lambda: host.put_host(project, did, body))

        @mcp.custom_route("/api/projects/{project}/stack/{key:path}/decision", methods=["POST"])
        async def stack_decision(req: Request) -> Response:
            body = await _json_body(req)
            if discovery.structure is None:
                return _bad("discovery", "the structure step is not configured", 404)
            owner = discovery.structure
            return await _respond(lambda: owner.decide_stack(req.path_params["project"], req.path_params["key"], body))

        @mcp.custom_route("/api/projects/{project}/settings/apply-discovery", methods=["POST"])
        async def settings_apply_discovery(req: Request) -> Response:
            body = await _json_body(req)
            return await _respond(lambda: admin.apply_discovery(req.path_params["project"], body))

        @mcp.custom_route("/api/projects/{project}/settings/reset-to-discovery", methods=["POST"])
        async def settings_reset_to_discovery(req: Request) -> Response:
            return await _respond(lambda: admin.reset_to_discovery(req.path_params["project"]))

    @mcp.custom_route("/api/projects/{project}/settings/preview", methods=["POST"])
    async def settings_preview(req: Request) -> Response:
        body = await _json_body(req)
        return await _respond(lambda: admin.preview(req.path_params["project"], body))

    @mcp.custom_route("/api/projects/{project}/settings.yaml", methods=["GET"])
    async def settings_yaml(req: Request) -> Response:
        def work() -> Response:
            text = yaml.safe_dump(admin.snapshot(req.path_params["project"]), allow_unicode=True, sort_keys=False)
            return Response(text, media_type="text/yaml; charset=utf-8")
        return await _respond(work)

    @mcp.custom_route("/api/projects/{project}/overrides", methods=["POST"])
    async def overrides_add(req: Request) -> Response:
        body = await _json_body(req)
        return await _respond(lambda: admin.add_override(req.path_params["project"], body))

    @mcp.custom_route("/api/projects/{project}/overrides/{override_id:int}", methods=["DELETE"])
    async def overrides_delete(req: Request) -> Response:
        def work() -> dict[str, Any]:
            admin.delete_override(req.path_params["project"], req.path_params["override_id"])
            return {"ok": True}
        return await _respond(work)

    @mcp.custom_route("/api/projects/{project}/catalogue-upgrade", methods=["POST"])
    async def catalogue_upgrade(req: Request) -> Response:
        body = await _json_body(req)
        return await _respond(lambda: admin.upgrade(req.path_params["project"], body))

    @mcp.custom_route("/api/projects/{project}/results", methods=["DELETE"])
    async def results_delete(req: Request) -> Response:
        body = await _json_body(req)
        return await _respond(lambda: admin.delete_results(req.path_params["project"], body))

    @mcp.custom_route("/api/projects/{project}/runs", methods=["GET"])
    async def runs_list(req: Request) -> Response:
        q = req.query_params
        return await _respond(lambda: {"runs": queries.runs_list(
            req.path_params["project"], q.get("branch") or None, q.get("suite") or None)})

    @mcp.custom_route("/api/projects/{project}/runs/{run_id:int}", methods=["GET"])
    async def run_detail(req: Request) -> Response:
        return await _respond(lambda: queries.run_detail(req.path_params["project"], req.path_params["run_id"],
                                                         raw_exists=raw_exists))

    @mcp.custom_route("/api/projects/{project}/runs/{run_id:int}/raw", methods=["GET"])
    async def run_raw(req: Request) -> Response:
        def work() -> Response:
            data = queries.raw_report(req.path_params["project"], req.path_params["run_id"], read_raw)
            return Response(data, media_type="application/octet-stream")
        return await _respond(work)

    @mcp.custom_route("/api/projects/{project}/findings", methods=["GET"])
    async def findings(req: Request) -> Response:
        q = req.query_params
        return await _respond(lambda: queries.findings(
            req.path_params["project"], branch=q.get("branch") or None, severity=q.get("severity") or None,
            rule_id=q.get("rule_id") or None, path_prefix=q.get("path_prefix") or None,
            new_only=q.get("new_only", "").lower() in ("1", "true", "yes"), include_outside=True))

    @mcp.custom_route("/api/catalogue", methods=["GET"])
    async def catalogue_listing(_: Request) -> Response:
        return await _respond(lambda: catalogue.listing())

    @mcp.custom_route("/api/catalogue/versions/{version:int}", methods=["GET"])
    async def catalogue_version(req: Request) -> Response:
        return await _respond(lambda: catalogue.listing(req.path_params["version"]))

    @mcp.custom_route("/api/catalogue/rules/{rule_id}", methods=["GET"])
    async def catalogue_rule(req: Request) -> Response:
        def work() -> dict[str, Any]:
            card = catalogue.rule(req.path_params["rule_id"])
            card["applies_in"] = [queries.rule_usage(p, card["id"]) for p in sorted(project_keys())]
            return card
        return await _respond(work)
