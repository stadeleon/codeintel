"""codeintel-rules: composition root. MCP (Streamable HTTP /mcp), pages and JSON API on one port (8814).

Everything the service touches is passed in (``create_app``), so tests build the same app on temporary directories.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from adapters.driven.config_yaml import Config, load_raw_config, parse_config
from adapters.driven.branch_poller import BranchPollerThread
from adapters.driven.git_commit_tree import GitCommitTree, SecretPaths, load_secret_patterns
from adapters.driven.git_tree import GitTree
from adapters.driven.git_repo import GitHistory
from adapters.driven.guard_inventory import GuardFilesInventory
from adapters.driven.bindings_yaml import YamlBindings
from adapters.driven.graph_mcp_client import McpGraph
from adapters.driven.import_scanner import ImportScanner
from adapters.driven.lockfiles import parse as parse_manifest
from adapters.driven.mappings_yaml import MappingsYaml
from adapters.driven.overlay_facts import OverlayFactsFromFiles
from adapters.driven.parsers.canonical import CanonicalParser
from adapters.driven.parsers.depcruise_json import DepcruiseJsonParser
from adapters.driven.parsers.go_test_json import GoTestJsonParser
from adapters.driven.parsers.import_linter_text import ImportLinterTextParser
from adapters.driven.parsers.junit import JUnitParser
from adapters.driven.parsers.sarif import SarifParser
from adapters.driven.raw_store_fs import FsRawStore
from adapters.driven.registry_yaml import YamlRegistry
from adapters.driven.sqlite_catalogue_store import SqliteCatalogueStore
from adapters.driven.sqlite_project_store import SqliteProjectStore
from adapters.driven.stack_yaml import YamlStackSource
from adapters.driven.system_clock import SystemClock
from adapters.driven.tool_exceptions_files import GuardFiles
from adapters.driven.yaml_catalogue_source import YamlCatalogueSource
from adapters.driving.auth import TokenGuard
from adapters.driving.http_api import register_catalogue_routes, register_project_routes
from adapters.driving.mcp_tools import McpToolServer, register_mcp_tools
from adapters.driving.pages import login_page, register_pages
from application.catalogue_queries import CatalogueQueries
from application.catalogues import CatalogueCache
from application.discover import Discover, DiscoveryOptions
from application.discovery_queries import DiscoveryQueries
from application.import_catalogue import import_catalogue
from application.ingest_run import RunIngest
from application.project_admin import ProjectAdmin
from application.queries import Queries
from application.structure_step import StructureStep
from application.structure_queries import StructureQueries
from application.settings import SettingsService
from ports.catalogue import Clock

log = logging.getLogger("rules")
PORT = 8814


def _allowed_hosts() -> list[str]:
    env = os.environ.get("RULES_ALLOWED_HOSTS")
    if env:
        return [h.strip() for h in env.split(",") if h.strip()]
    return ["rules.codeintel.localhost", "rules.codeintel.localhost:*", "codeintel-rules:*", "rules:*",
            "localhost:*", "127.0.0.1:*"]


def _discovery(cfg: Config, *, projects: dict[str, Any], store: SqliteProjectStore, repos_dir: str,
               catalogues: CatalogueCache, settings: SettingsService, clock: Clock) -> Discover:
    """The discovery service. Without a ``discovery`` block of rules.yaml it is off (no record, no write)."""
    dc = cfg.discovery
    if dc is None or not dc.enabled:
        options = DiscoveryOptions(enabled=False)
        secrets = SecretPaths(())
        stack_path, worklog_path, max_file, max_grep = "", None, 1, 1
    else:
        options = DiscoveryOptions(enabled=True, poll_s=dc.poll_s, keep=dc.keep, author_commits=dc.author_commits,
                                   max_failed_attempts=dc.max_failed_attempts)
        secrets = SecretPaths(load_secret_patterns(dc.secret_excludes_file))  # fails fast: no list, no reading
        stack_path, worklog_path, max_file, max_grep = dc.stack_file, dc.worklog_projects_file, dc.max_file_bytes, dc.max_grep_files

    def tree_for(project: str) -> GitCommitTree:
        return GitCommitTree(os.path.join(repos_dir, project, "git"), secrets=secrets, max_file_bytes=max_file,
                             max_grep_files=max_grep)
    return Discover(projects=lambda: projects, store=store, tree_for=tree_for,
                    overlay=OverlayFactsFromFiles(lambda: projects, worklog_path), stack=YamlStackSource(stack_path),
                    parse_manifest=parse_manifest, catalogues=catalogues, settings=settings, clock=clock,
                    options=options)


def create_app(*, data_dir: str, registry_path: str, mappings_dir: str, catalogue_dir: str, repos_dir: str,
               token: str, owner_token: str | None = None, config: dict[str, Any] | None = None,
               clock: Clock | None = None):
    """Build the ASGI app. A registry or config error raises ValueError naming the field."""
    cfg: Config = parse_config(config)
    clock = clock or SystemClock()
    projects = YamlRegistry().load(registry_path)
    os.makedirs(os.path.join(data_dir, "projects"), exist_ok=True)
    project_store = SqliteProjectStore(data_dir, clock, projects)  # a file per registry project, created here
    for key, problem in project_store.broken().items():
        log.error("database of project %s is unusable: %s", key, problem)
    for key, report in project_store.migrations.items():  # P7: what the migration did to existing settings rows
        log.warning("migration of project %s: schema v%d -> v%d; %d existing settings row(s) are now set_by=owner",
                    key, report["from"], report["to"], report["settings_rows_owner"])
    catalogue_store = SqliteCatalogueStore(os.path.join(data_dir, "catalogue.db"))
    catalogue_source = YamlCatalogueSource(GitTree(catalogue_dir))
    hosts = _allowed_hosts()
    mcp = McpToolServer(
        "codeintel-rules",
        instructions="Architecture rules catalogue, per-project settings and check results. "
                     "Every tool takes a required `project`; there are no tools that change settings.",
    )
    # transport options (SDK 2.x: on the app); one app serves both protocol eras (MCP-Protocol-Version header)
    http_options: dict[str, Any] = dict(
        streamable_http_path="/mcp", stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts,
            allowed_origins=[f"http://{h}" for h in hosts]))

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> Response:
        return JSONResponse({"ok": True, "catalogue_versions": catalogue_store.version_count()})

    catalogues = CatalogueCache(catalogue_store)
    settings = SettingsService(project_store, clock)
    discover = _discovery(cfg, projects=projects, store=project_store, repos_dir=repos_dir, catalogues=catalogues,
                          settings=settings, clock=clock)

    def import_and_recount(sha: str, dirty: bool) -> dict[str, Any]:
        result = import_catalogue(catalogue_source, catalogue_store, clock, sha, dirty)
        if result.get("created"):
            discover.on_catalogue_imported()  # a new catalogue version is a new input of discovery
        return result

    register_catalogue_routes(mcp, import_and_recount)
    git = GitHistory(repos_dir)
    mappings = MappingsYaml(mappings_dir)
    guard_files = GuardFiles(os.environ.get("RULES_GUARDS_DIR", "/guards"))  # the overlay's guard files, read-only
    raw_store = FsRawStore(data_dir, max_age_days=cfg.raw_days)  # also deletes what is older than retention.raw_days
    ingest = RunIngest(
        projects=lambda: list(projects), settings=settings, catalogues=catalogues, mappings=mappings.load,
        parsers={"junit": JUnitParser(), "sarif": SarifParser(), "go-test-json": GoTestJsonParser(),
                 "canonical-json": CanonicalParser(), "import-linter-text": ImportLinterTextParser(),
                 "depcruise-json": DepcruiseJsonParser()},
        runs=project_store, raw=raw_store, git=git, clock=clock, max_bytes=cfg.ingest_max_bytes,
        runs_per_branch=cfg.runs_per_branch, main_branch=lambda p: projects[p].branch if p in projects else None,
        on_ingested=discover.on_run_ingested, exceptions=guard_files)
    dc = cfg.discovery
    if dc is not None and dc.enabled and dc.structure.enabled:  # the structure step after every successful discovery (DESIGN 15)
        bindings = YamlBindings(dc.structure.bindings_file)
        if bindings.available():
            discover.configure_structure(StructureStep(
                projects=lambda: projects, store=project_store, tree_for=discover.tree, bindings=bindings,
                scanner=ImportScanner(), graph=McpGraph(os.environ.get("RULES_GRAPH_URL") or dc.structure.graph_url),
                graph_limit=dc.structure.graph_limit, mappings=mappings.load, catalogues=catalogues,
                stack=discover.stack_config, clock=clock,
                submit=lambda p, meta, report, h: ingest.ingest(p, meta, report, mapping_hash_override=h),
                excepted=ingest.edge_excepted, exceptions_digest=ingest.exceptions_digest))
        else:
            log.warning("structure step is off: %s does not exist", dc.structure.bindings_file)
    queries = Queries(projects=projects, settings=settings, catalogues=catalogues, runs=project_store, git=git,
                      mappings=mappings.load, clock=clock, exceptions=guard_files)
    admin = ProjectAdmin(queries=queries, settings=settings, catalogues=catalogues)
    catalogue_queries = CatalogueQueries(catalogue_store, catalogues)
    structure_queries = StructureQueries(projects=lambda: projects, store=project_store, settings=settings,
                                         catalogues=catalogues, runs=project_store, clock=clock,
                                         guards=GuardFilesInventory(os.environ.get("RULES_GUARDS_DIR", "/guards"), os.environ.get("RULES_SEMGREP_DIR", "/semgrep")),
                                         mappings=mappings.load, checked_rules=queries.checked_rules)
    discovery_queries = DiscoveryQueries(projects=lambda: projects, store=project_store, settings=settings,
                                         structure=structure_queries)

    register_project_routes(mcp, ingest=ingest, queries=queries, admin=admin, catalogue=catalogue_queries,
                            max_bytes=cfg.ingest_max_bytes, read_raw=raw_store.get, raw_exists=raw_store.exists,
                            project_keys=lambda: list(projects), discover=discover, discovery=discovery_queries)
    register_mcp_tools(mcp, queries=queries, catalogue=catalogue_queries, ingest=ingest,
                       mcp_max_bytes=cfg.mcp_max_bytes, discover=discover, discovery=discovery_queries)

    register_pages(mcp, lambda: {key: ref.title for key, ref in projects.items()})

    log.info("projects: %s; raw reports kept %s days", ", ".join(sorted(projects)), cfg.raw_days)
    guard = TokenGuard(mcp.streamable_http_app(**http_options), token, login_page=login_page(), owner_token=owner_token)
    guard.discovery = discover  # type: ignore[attr-defined]  # the poller thread (main) and the tests reach discovery here
    discover.start()  # every project of the registry is counted once; a repeat start is `deduped`
    return guard


def main() -> None:
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    raw = load_raw_config(os.environ.get("RULES_CONFIG", "/rules.yaml"))  # fails fast, naming the field
    app = create_app(
        data_dir=os.environ.get("RULES_DATA", "/data"),
        registry_path=os.environ.get("RULES_REGISTRY", "/registry/codeintel-projects.yaml"),
        mappings_dir=os.environ.get("RULES_MAPPINGS_DIR", "/mappings"),
        catalogue_dir=os.environ.get("RULES_CATALOGUE_DIR", "/catalogue"),
        repos_dir=os.environ.get("RULES_REPOS_DIR", "/repos"),
        token=os.environ.get("CODEINTEL_PROXY_TOKEN", ""),
        owner_token=os.environ.get("CODEINTEL_OWNER_TOKEN") or None,  # unset: the settings stay read-only for everyone
        config={k: v for k, v in raw.items() if k != "catalogue"})
    poller = BranchPollerThread(app.discovery.poller.step)
    poller.start()
    try:
        uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info", access_log=False)
    finally:
        poller.stop()


if __name__ == "__main__":
    main()
