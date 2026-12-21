#!/usr/bin/env python3
"""codeintel-graph MCP server: read-only queries over the SCIP-derived Kuzu graphs, one per project.

Streamable HTTP on 0.0.0.0:8811/mcp. Databases are opened READ-ONLY, so the `cypher` tool cannot
modify anything. Projects come from the overlay registry codeintel-projects.yaml (projects.py);
every project-bound tool takes `project`, which is REQUIRED in practice: there is no default project and no
mutable "active project" (the server is shared by concurrent agents); a call without it is an error that
lists the registered projects. The Python default None only lets that error carry the project list.
Graph of project P = $CGC_DB_ROOT/P/<CURRENT sha>/graph.kuzu; watcher status
$CGC_STATUS_ROOT/P/status.json; repo refs $CGC_REPOS_ROOT/P/git.
"""
from __future__ import annotations

import functools
import inspect
import json
import os
import re
import sys
import threading
from datetime import datetime, timezone
from typing import Any

import kuzu
import projects
import runtime_reads
import testedges
from mcp import MCPError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings


class _Server(MCPServer):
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


DB_ROOT = os.environ.get("CGC_DB_ROOT", "/codeintel/db")
STATUS_ROOT = os.environ.get("CGC_STATUS_ROOT", "/codeintel/status")
REPOS_ROOT = os.environ.get("CGC_REPOS_ROOT", "/codeintel/repos")
REGISTRY_FILE = os.environ.get("CGC_PROJECTS", "/codeintel/projects.yaml")
ALLOWED_HOSTS = [h.strip() for h in os.environ.get(
    "GRAPH_ALLOWED_HOSTS",
    "graph.codeintel.localhost,graph.codeintel.localhost:*,codeintel-graph:*,graph:*,localhost:*,127.0.0.1:*",
).split(",") if h.strip()]

# (projects, default); loaded and validated at start (__main__), tests assign it directly
REG: tuple[dict[str, projects.Project], str | None] | None = None

_lock = threading.Lock()
_state: dict[str, dict[str, Any]] = {}   # project -> {"key": (sha, inode), "db": kuzu.Database}


def _registry() -> tuple[dict[str, projects.Project], str | None]:
    global REG
    if REG is None:
        REG = projects.load(REGISTRY_FILE)
    return REG


def _project(name: str | None) -> projects.Project:
    """The project named `name` (None -> ValueError listing the projects); unknown -> ValueError (an MCP tool error)."""
    reg, default = _registry()
    return projects.resolve(reg, default, name)


def _db_root(p: projects.Project) -> str:
    return os.path.join(DB_ROOT, p.name)


def _current_sha(p: projects.Project) -> str | None:
    try:
        with open(os.path.join(_db_root(p), "CURRENT"), encoding="utf-8") as f:
            return f.read().strip() or None
    except FileNotFoundError:
        return None


def _conn(p: projects.Project) -> kuzu.Connection:
    """Connection to the project's graph named by CURRENT; reopens when reindex.sh switches it."""
    sha = _current_sha(p)
    if sha is None:
        raise RuntimeError(f"no graph built yet for project {p.name!r}: run reindex.sh --project {p.name}")
    path = os.path.join(_db_root(p), sha, "graph.kuzu")
    key = (sha, os.stat(path).st_ino)  # a rebuilt graph for the same SHA is a new file
    with _lock:
        st = _state.setdefault(p.name, {"key": None, "db": None})
        if st["key"] != key:
            if st["db"] is not None:
                st["db"].close()
            st["db"] = kuzu.Database(path, read_only=True,
                                     buffer_pool_size=512 * 1024**2, max_num_threads=2)
            st["key"] = key
        return kuzu.Connection(st["db"])


def _rows(p: projects.Project, query: str, params: dict | None = None, limit: int = 200) -> list[dict]:
    con = _conn(p)
    # Kuzu rejects parameters the query does not use ("Parameter x not found").
    params = {k: v for k, v in (params or {}).items() if f"${k}" in query}
    try:
        res = con.execute(query, params)
        cols = res.get_column_names()
        out = []
        while res.has_next() and len(out) < limit:
            out.append(dict(zip(cols, res.get_next())))
        return out
    finally:
        con.close()


# ---- freshness (2026-11-19): is the graph the project's current branch (registry `branch`)? ----
# The watcher (bin/reindex-if-changed.sh, launchd, every 5 min) writes <status root>/<project>/status.json
# after every run; the branch itself is read live from the project's .git (mounted read-only), so a merge
# shows up as stale at once, not after the next watcher run.
WATCHER_MAX_AGE = int(os.environ.get("CGC_WATCHER_MAX_AGE", "1200"))   # 4 missed 5-min runs
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _git_dir(p: projects.Project) -> str:
    return os.path.join(REPOS_ROOT, p.name, "git")


def _status_file(p: projects.Project) -> str:
    return os.path.join(STATUS_ROOT, p.name, "status.json")


def _local_sha(p: projects.Project) -> str | None:
    git, ref = _git_dir(p), f"refs/heads/{p.branch}"
    try:
        with open(os.path.join(git, *ref.split("/")), encoding="utf-8") as f:
            s = f.read().strip()
            return s if _SHA_RE.match(s) else None
    except OSError:
        pass
    try:
        with open(os.path.join(git, "packed-refs"), encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref and _SHA_RE.match(parts[0]):
                    return parts[0]
    except OSError:
        pass
    return None


def _watcher_status(p: projects.Project) -> dict:
    try:
        with open(_status_file(p), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _age(iso: str | None) -> int | None:
    try:
        t = datetime.strptime(iso or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return int((datetime.now(timezone.utc) - t).total_seconds())


def _freshness(p: projects.Project) -> dict:
    graph, local, st = _current_sha(p), _local_sha(p), _watcher_status(p)
    age = _age(st.get("updated_at"))
    alive = age is not None and age <= WATCHER_MAX_AGE
    stale = local is None or graph != local
    behind = st.get("behind_commits") if (st.get("graph_sha") == graph and st.get("local_sha") == local) else None
    fails = st.get("consecutive_failures") or 0
    if local is None:
        reason = (f"{p.branch} SHA unknown ({_git_dir(p)} not readable): freshness cannot be verified")
    elif not stale:
        reason = f"graph = {p.branch}"
    elif fails:
        reason = f"reindex failing: {fails} in a row, last error: {st.get('last_error') or '?'}"
    elif not alive:
        reason = "watcher silent (launchd local.codeintel.reindex not running?)"
    else:
        reason = "reindex pending or running (watcher polls every 5 min; a full run takes ~2.5 min)"
    return {
        "stale": stale,
        "graph_sha": graph,
        # key kept from the single-project server: "local" = the project's indexed branch (`branch`)
        "behind_local": {"sha": local, "commits": behind},
        "branch": p.branch,
        "last_success_at": st.get("last_success_at"),
        "consecutive_failures": fails,
        "last_error": st.get("last_error"),
        "lag_since": st.get("lag_since") if stale else None,
        "watcher_updated_at": st.get("updated_at"),
        "watcher_alive": alive,
        "reason": reason,
    }


def _stale_warning(fr: dict) -> str | None:
    br = fr.get("branch") or "local"
    if fr["stale"]:
        b = fr["behind_local"]
        n = b["commits"]
        return (f"GRAPH IS STALE: built from {str(fr['graph_sha'])[:12]}, `{br}` is {str(b['sha'])[:12]}"
                f" ({'unknown number of' if n is None else n} commits behind). Tests reaching code changed "
                f"in those commits may be MISSING from this result. Reason: {fr['reason']}. Wait for "
                "graph_info.stale=false (or `make codeintel-reindex`) or add tests by grep.")
    if not fr["watcher_alive"]:
        return (f"graph = {br}, but the freshness watcher has been silent since "
                f"{fr['watcher_updated_at'] or 'never'}: a later merge into `{br}` would not be reindexed.")
    return None


_LANG = {"scip-python": "Python", "scip-go": "Go", "scip-typescript": "TypeScript"}


def _registry_example() -> str:
    """'; e.g. <first project> = <services> [<language>], ...' from the registry, so the instructions name a real
    project of this installation; empty when the registry cannot be read (the tools then report the error)."""
    try:
        projects_, _ = projects.load(REGISTRY_FILE)
    except (ValueError, OSError):
        return ""
    p = next(iter(projects_.values()))
    groups: dict[str, list[str]] = {}
    for s in p.services:
        groups.setdefault(_LANG[s.indexer], []).append(s.name)
    parts = [f"{' and '.join(names) if len(names) == 2 else ', '.join(names)} [{lang}]" for lang, names in groups.items()]
    return f"; e.g. {p.name} = {', '.join(parts)}"


mcp = _Server(
    "codeintel-graph",
    instructions=(
        f"Code graphs of the projects in the overlay registry (project_list{_registry_example()}), each built from SCIP "
        "indexes of one commit of the project's branch (see graph_info). Every tool needs `project` (the "
        "registry has no default; omitting it or an unknown name is an error listing the projects). "
        "Edges are SCIP references: REFERENCES(Symbol->Symbol) = the target is used inside the "
        "source's body; SCIP does not distinguish a call from other uses. HTTP calls between "
        "services (e.g. the worker calling an API route) are NOT in the graph."
    ),
)

PORT = 8811
# Transport options (SDK 2.x: on the app, not on the server). Stateless: no Mcp-Session-Id for handshake-era clients;
# clients of 2026-07-28 are sessionless anyway. One app serves both eras (routed by the MCP-Protocol-Version header).
HTTP_OPTIONS: dict[str, Any] = {
    "streamable_http_path": "/mcp",
    "stateless_http": True,
    "transport_security": TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=ALLOWED_HOSTS,
        allowed_origins=[f"http://{h}" for h in ALLOWED_HOSTS] + [f"https://{h}" for h in ALLOWED_HOSTS],
    ),
}


def http_app():
    """The ASGI app `__main__` serves (and the tests): MCP over Streamable HTTP at /mcp."""
    return mcp.streamable_http_app(**HTTP_OPTIONS)

_SYM = "s.id AS id, s.name AS name, s.kind AS kind, s.service AS service, s.file AS file, s.line AS line"


@mcp.tool()
def project_list() -> dict:
    """Projects of the registry (codeintel-projects.yaml): name, title, repo_path, branch, graph services,
    current graph SHA and whether it is stale."""
    reg, _ = _registry()
    out = []
    for p in reg.values():
        fr = _freshness(p)
        out.append({"name": p.name, "title": p.title, "repo_path": p.repo_path, "branch": p.branch,
                    "services": [s.name for s in p.services], "graph_sha": fr["graph_sha"], "stale": fr["stale"],
                    "docs_library": p.docs.library if p.docs else None})
    return {"projects": out}


@mcp.tool()
def project_show(project: str | None = None) -> dict:
    """Settings of one project (no secrets): repo_path, branch, graph services and indexers, runtime-reader
    rules and cleanup registry paths, docs library and shared libraries (codeintel-docs), Serena paths
    (activate_project), plus graph freshness."""
    p = _project(project)
    return {**p.public(), "freshness": _freshness(p)}


@mcp.tool()
def graph_info(project: str | None = None) -> dict:
    """Which commit the project's graph describes, whether it is STALE against the project's branch
    (registry `branch`), indexer versions, row counts and the schema.

    project: registry name (project_list); REQUIRED (omitted: an error listing the registered projects).
    Freshness: `stale` (graph SHA != live refs/heads/<branch>), `behind_local` {sha, commits} (the branch,
    key name kept), `branch`, `last_success_at`, `consecutive_failures`, `last_error`, `watcher_alive`,
    `reason`. Check `stale` before tests_for_change: a stale graph misses tests for code merged since it
    was built."""
    p = _project(project)
    fr = _freshness(p)
    meta = {r["key"]: r["value"] for r in _rows(p, "MATCH (m:Meta) RETURN m.key AS key, m.value AS value")}
    meta = {"project": p.name, **{k: v for k, v in fr.items() if k != "graph_sha"}, **meta}
    w = _stale_warning(fr)
    if w:
        meta = {"warning": w, **meta}
    meta["schema"] = (
        "File(path,service,relpath,language); Symbol(id,name,kind,service,file,line,end_line,callable,"
        "external,display,signature,doc); DEFINES(File->Symbol,line); CONTAINS(Symbol->Symbol); "
        "REFERENCES(Symbol->Symbol,file,line,col,is_import); FILE_REFERENCES(File->Symbol,line,col,"
        "is_import); IMPLEMENTS(Symbol->Symbol); Meta(key,value); "
        "test layer: File.indexed; Dir(path); TEST_READS_FILE(File->File,line,via); TEST_READS_DIR(File->Dir,line,via,pattern) "
        "[via: text | ast-path | data-module:<file> | rule:<kind> | declared; pattern 'glob:*.py|rglob:x', '' = all below; "
        "counts in text_edges_by_via, runtime_readers, runtime_passes]; "
        "ReadGap(key,test,literal,line); CleanupMode(name,description); CleanupTable(name,mode,reason,triggers); "
        "ConnSite(qualname,module,opens,resolved,tests); SITE_IS(ConnSite->Symbol); "
        "TEST_CALLS_ROUTE(File->File,line,method,template,route,endpoint) [count in test_edges.test_calls_route, "
        "route table in http_routes]; "
        "TEST_CLEANUP(File->CleanupMode,test_id,reason,tables); "
        "TEST_DEPENDS_ON_CONNECTION(File->Symbol,depth,via,site,opens,mode); RegistryGap(key,kind,ref,file,detail)"
    )
    return meta


@mcp.tool()
def find_symbol(name: str, service: str | None = None, exact: bool = True, include_external: bool = False,
                limit: int = 50, project: str | None = None) -> list[dict]:
    """Find symbols by name (exact, or substring with exact=false). service: a graph service of the project
    (e.g. api|web). project: registry name; REQUIRED (omitted: an error listing the projects)."""
    p = _project(project)
    where = ["s.name = $n" if exact else "s.name CONTAINS $n"]
    if service:
        where.append("s.service = $svc")
    if not include_external:
        where.append("s.external = false")
    q = f"MATCH (s:Symbol) WHERE {' AND '.join(where)} RETURN {_SYM}, s.display AS display ORDER BY s.file, s.line"
    return _rows(p, q, {"n": name, "svc": service}, limit)


@mcp.tool()
def who_calls(name: str, service: str | None = None, include_imports: bool = False, include_tests: bool = True,
              limit: int = 200, project: str | None = None) -> dict:
    """Who references (calls or otherwise uses) the symbol(s) named `name` - one level.

    Returns callers (enclosing function/method/class + file:line of the use) and module-level
    uses. SCIP does not tell a call from another use; imports are excluded unless include_imports.
    Cross-service HTTP calls are not visible here. project: registry name; REQUIRED (omitted: an error listing the projects)."""
    p = _project(project)
    where = ["t.name = $n", "t.external = false"]
    if service:
        where.append("t.service = $svc")
    if not include_imports:
        where.append("r.is_import = false")
    tw = " AND ".join(where)
    callers = _rows(p,
        f"MATCH (c:Symbol)-[r:REFERENCES]->(t:Symbol) WHERE {tw} "
        "RETURN c.name AS caller, c.kind AS caller_kind, c.service AS service, r.file AS file, r.line AS line, "
        "t.id AS target ORDER BY r.file, r.line", {"n": name, "svc": service}, limit)
    module_level = _rows(p,
        f"MATCH (f:File)-[r:FILE_REFERENCES]->(t:Symbol) WHERE {tw} "
        "RETURN f.path AS file, r.line AS line, r.is_import AS is_import, t.id AS target ORDER BY f.path, r.line",
        {"n": name, "svc": service}, limit)
    if not include_tests:
        callers = [c for c in callers if "/tests/" not in c["file"] and "test" not in c["file"].rsplit("/", 1)[-1]]
        module_level = [m for m in module_level if "/tests/" not in m["file"]]
    targets = find_symbol(name, service, project=p.name)
    return {"targets": targets, "callers": callers, "module_level": module_level}


@mcp.tool()
def callees(name: str, service: str | None = None, only_callables: bool = True, limit: int = 300,
            project: str | None = None) -> list[dict]:
    """What the function/method/class named `name` references in its body (callables only by default).
    project: registry name; REQUIRED (omitted: an error listing the projects)."""
    p = _project(project)
    where = ["c.name = $n", "c.external = false", "r.is_import = false"]
    if service:
        where.append("c.service = $svc")
    if only_callables:
        where.append("t.callable = true")
    return _rows(p,
        f"MATCH (c:Symbol)-[r:REFERENCES]->(t:Symbol) WHERE {' AND '.join(where)} "
        "RETURN DISTINCT t.name AS callee, t.kind AS kind, t.service AS service, t.file AS defined_in, "
        "t.external AS external, r.file AS file, r.line AS line ORDER BY r.file, r.line",
        {"n": name, "svc": service}, limit)


@mcp.tool()
def file_outline(path: str, project: str | None = None) -> list[dict]:
    """Symbols defined in a file. path = '<service>/<relpath>', e.g. 'api/app/routers/internal.py'.
    project: registry name; REQUIRED (omitted: an error listing the projects)."""
    p = _project(project)
    return _rows(p, "MATCH (f:File {path: $p})-[d:DEFINES]->(s:Symbol) WHERE s.kind <> 'Parameter' "
                 f"RETURN {_SYM}, s.end_line AS end_line ORDER BY s.line", {"p": path}, 2000)


_BIG = 100000


def _norm_path(p: str) -> str:
    p = p.strip()
    for pre in ("/repo/", "./"):
        if p.startswith(pre):
            p = p[len(pre):]
    return os.path.normpath(p) if p else p


def _ancestors(path: str) -> list[str]:
    out, p = [], os.path.dirname(path)
    while p and p not in (".", "/"):
        out.append(p)
        p = os.path.dirname(p)
    return out


def _symbol_users(p: projects.Project, files: list[str]) -> dict[str, set[str]]:
    """{using file: {defining file, ...}} for every file that references a symbol defined in `files`
    (inside a definition body or at module level; imports included - an import is a dependency)."""
    if not files:
        return {}
    out: dict[str, set[str]] = {}
    for r in _rows(p, "MATCH (f:File)-[:DEFINES]->(s:Symbol) WHERE f.path IN $files AND s.kind <> 'Parameter' "
                   "MATCH (c:Symbol)-[r:REFERENCES]->(s) RETURN DISTINCT r.file AS user, f.path AS def",
                   {"files": files}, _BIG):
        out.setdefault(r["user"], set()).add(r["def"])
    for r in _rows(p, "MATCH (f:File)-[:DEFINES]->(s:Symbol) WHERE f.path IN $files AND s.kind <> 'Parameter' "
                   "MATCH (u:File)-[:FILE_REFERENCES]->(s) RETURN DISTINCT u.path AS user, f.path AS def",
                   {"files": files}, _BIG):
        out.setdefault(r["user"], set()).add(r["def"])
    for f in files:  # a file using its own symbols is not a dependant
        if f in out:
            out[f].discard(f)
            if not out[f]:
                del out[f]
    return out


def _via_note(via: str | None) -> str:
    """How the edge was found: nothing for a literal / folded path in the test itself."""
    return "" if not via or via == "text" else f" (via {via})"


def _text_readers(p: projects.Project, files: list[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    if not files:
        return out
    for r in _rows(p, "MATCH (t:File)-[e:TEST_READS_FILE]->(f:File) WHERE f.path IN $files "
                   "RETURN t.path AS test, f.path AS target, e.via AS via", {"files": files}, _BIG):
        out.setdefault(r["test"], set()).add(f"reads-file:{r['target']}" + _via_note(r["via"]))
    anc = sorted({a for f in files for a in _ancestors(f)})
    if anc:
        for r in _rows(p, "MATCH (t:File)-[e:TEST_READS_DIR]->(d:Dir) WHERE d.path IN $dirs "
                       "RETURN t.path AS test, d.path AS target, e.via AS via, e.pattern AS pattern", {"dirs": anc}, _BIG):
            hit = [f for f in files if runtime_reads.pattern_matches(r["pattern"] or "", r["target"], f)]
            if hit:
                pat = f" {r['pattern']}" if r["pattern"] else ""
                out.setdefault(r["test"], set()).add(f"reads-dir:{r['target']}{pat}" + _via_note(r["via"]))
    # literals that resolved to nothing at index time: a file created by this change may be one
    for r in _rows(p, "MATCH (g:ReadGap) RETURN g.test AS test, g.literal AS lit", None, _BIG):
        lit = r["lit"].lstrip("./")
        if lit.startswith("@/"):
            lit = lit[2:]
        for f in files:
            if f == lit or f.endswith("/" + lit) or any(f.endswith("/" + lit + e) for e in (".ts", ".tsx", ".py")):
                out.setdefault(r["test"], set()).add(f"read-gap:{r['lit']}")
    return out


def _route_callers(p: projects.Project, files: list[str]) -> dict[str, set[str]]:
    """Tests that call, over HTTP, a route declared in a changed file (TEST_CALLS_ROUTE). One reason per
    (test, router file) listing up to 3 call templates and the number of the rest."""
    out: dict[str, set[str]] = {}
    if not files:
        return out
    calls: dict = {}
    for r in _rows(p, "MATCH (t:File)-[e:TEST_CALLS_ROUTE]->(f:File) WHERE f.path IN $files "
                   "RETURN t.path AS test, f.path AS target, e.method AS method, e.route AS route "
                   "ORDER BY test, target, route, method", {"files": files}, _BIG):
        calls.setdefault((r["test"], r["target"]), []).append(f"http:{r['method']} {r['route']}")
    for (test, target), vias in calls.items():
        vias = sorted(set(vias))
        more = f" +{len(vias) - 3}" if len(vias) > 3 else ""
        out.setdefault(test, set()).add(f"calls-route:{target} (via {', '.join(vias[:3])}{more})")
    return out


def _connection_dependants(p: projects.Project, files: list[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    if not files:
        return out
    for r in _rows(p, "MATCH (t:File)-[e:TEST_DEPENDS_ON_CONNECTION]->(s:Symbol) WHERE s.file IN $files "
                   "RETURN t.path AS test, e.site AS site, e.depth AS depth, e.mode AS mode", {"files": files}, _BIG):
        out.setdefault(r["test"], set()).add(f"connection:{r['site']} (depth {r['depth']}, {r['mode']})")
    return out


def _sites_in(p: projects.Project, files: list[str]) -> list[dict]:
    """Own-connection sites of the cleanup registry defined in the changed files (resolved or not)."""
    if not files:
        return []
    rows = _rows(p, "MATCH (c:ConnSite)-[:SITE_IS]->(s:Symbol) WHERE s.file IN $files "
                 "RETURN DISTINCT c.qualname AS site, c.opens AS opens, c.tests AS tests", {"files": files}, _BIG)
    rows += _rows(p, "MATCH (g:RegistryGap) WHERE g.kind = 'site' AND g.file IN $files "
                  "RETURN g.ref AS site, g.detail AS opens, -1 AS tests", {"files": files}, _BIG)
    return rows


def _suite(p: projects.Project, path: str) -> str:
    """Top-level test suite: a graph service of the project or one of its extra_suites (e.g. e2e)."""
    head = path.split("/", 1)[0]
    return head if head in p.suites else "other"


@mcp.tool()
def tests_for_change(files: list[str], hops: int = 1, limit: int = 2000, http: bool = True,
                     project: str | None = None) -> dict:
    """Tests to run for a change: give the changed repo paths (git diff --name-only <base>...HEAD).

    A test file is selected when it
      1. references ANY symbol defined in a changed file (file level, not symbol level; hops=2 also
         follows one non-test file in between);
      2. reads a changed file, or a directory above it, as text (TEST_READS_FILE / TEST_READS_DIR, a glob
         pattern on the edge narrows the directory; `via` says how the read was found: a literal, the
         AST evaluator, a data module, or a rule of runtime-readers.json such as `fastapi-app` for guards
         that walk the whole app), or
         holds a path literal that resolved to nothing at index time and now matches a changed path;
      3. reaches (REFERENCES through non-test code) an own-connection site of the api cleanup registry
         defined in a changed file (TEST_DEPENDS_ON_CONNECTION); such sites are also listed in
         `cleanup_sites_changed` - then check cleanup_registry_for(file=...) and re-tune those tests;
      5. calls over HTTP a route declared in a changed file (TEST_CALLS_ROUTE: the route table of
         api/app/main.py built statically, URL templates of api/tests and e2e matched exactly, in
         Starlette order; reason `calls-route:<file> (via http:<METHOD> <route>)`); http=False drops it;
      4. is itself changed.
    Helpers under tests/ selected this way are expanded to the tests that use them; a changed or
    selected conftest.py selects its whole directory (`whole_dirs`).
    The graph is the last indexed `local` commit (graph_info): files new on a branch are in
    `not_in_graph` - for them only rules 2 (directories, gaps) and 4 apply.
    If the graph is behind `local` (graph_info.stale) the result starts with `warning` and the set
    may be INCOMPLETE; `freshness` is always included.
    project: registry name (project_list); REQUIRED (omitted: an error listing the projects). Paths are relative to that
    project's repository; the result names the project it was computed for.
    """
    p = _project(project)
    lay = testedges.Layout.from_dict(p.layout())   # test-side files of THIS project (graph.test_layout)
    changed = sorted({_norm_path(f) for f in files if f and f.strip()})
    known = {r["p"] for r in _rows(p, "MATCH (f:File) WHERE f.path IN $files RETURN f.path AS p", {"files": changed}, _BIG)}
    sel: dict[str, set[str]] = {}

    def merge(d: dict[str, set[str]]):
        for k, v in d.items():
            sel.setdefault(k, set()).update(v)

    for f in changed:
        if testedges.is_test_side(f, lay):
            sel.setdefault(f, set()).add("changed")
    frontier, seen = list(changed), set(changed)
    for hop in range(max(1, min(hops, 3))):
        users = _symbol_users(p, frontier)
        merge({u: {f"symbol:{d}" + (f" (hop {hop + 1})" if hop else "") for d in ds}
               for u, ds in users.items() if testedges.is_test_side(u, lay)})
        frontier = [u for u in users if not testedges.is_test_side(u, lay) and u not in seen]
        seen.update(frontier)
        if not frontier:
            break
    merge(_text_readers(p, changed))
    merge(_connection_dependants(p, changed))
    if http:
        merge(_route_callers(p, changed))
    # helpers (tests/ files that are not runnable tests) -> the tests that use them
    whole_dirs: set[str] = set()
    helpers_done: set[str] = set()
    for _ in range(3):
        helpers = [h for h in sel if not testedges.is_runnable(h, lay) and h not in helpers_done]
        if not helpers:
            break
        helpers_done.update(helpers)
        for h in helpers:
            if os.path.basename(h) == "conftest.py":
                whole_dirs.add(os.path.dirname(h))
        users = _symbol_users(p, helpers)
        merge({u: {f"helper:{d}" for d in ds} for u, ds in users.items() if testedges.is_test_side(u, lay)})
        # Not expanded by text reads: a SELECTED helper did not change, so a test reading its text (an
        # own-directory walk such as test_processlist_own_schema) has nothing new to read. A CHANGED helper
        # is in `changed` and its readers are found above (2026-11-19: with own-directory walks in the
        # graph this expansion selected every api/tests walker for any router change).
    tests = sorted(t for t in sel if testedges.is_runnable(t, lay))
    by_suite: dict[str, int] = {}
    for t in tests:
        by_suite[_suite(p, t)] = by_suite.get(_suite(p, t), 0) + 1
    fr = _freshness(p)
    w = _stale_warning(fr)
    return {
        **({"warning": w} if w else {}),
        "project": p.name,
        "graph_sha": _current_sha(p),
        "freshness": fr,
        "changed": changed,
        "not_in_graph": [f for f in changed if f not in known],
        "count": len(tests),
        "by_suite": by_suite,
        "whole_dirs": sorted(whole_dirs),
        "tests": [{"file": t, "reasons": sorted(sel[t])} for t in tests[:max(1, limit)]],
        "helpers": sorted(h for h in sel if not testedges.is_runnable(h, lay)),
        # own-connection code changed: the tests reaching it are selected above, but their cleanup
        # may need RE-TUNING, not just a run -> cleanup_registry_for(file=...)
        "cleanup_sites_changed": _sites_in(p, changed),
    }


@mcp.tool()
def cleanup_registry_for(symbol: str | None = None, file: str | None = None, limit: int = 500,
                         project: str | None = None) -> dict:
    """Which api tests to RE-TUNE (cleanup mode, tables) when code that opens its own DB connection changes.

    symbol: function/method name or qualname ('_process', 'ClickScheduler._process',
    'app.services.click_scheduler.ClickScheduler._process'); file: repo path
    ('api/app/services/click_scheduler.py'). Returns the matching own-connection sites of the
    registry (api/tests/cleanup_registry.json) with every test that reaches them (depth = REFERENCES
    hops through non-test code, via = the chain), the registry `tests` entries of those tests, and
    the tables outside the default mode. With neither argument: the registry summary.
    project: registry name; REQUIRED (omitted: an error listing the projects); the registry path is the project's
    graph.cleanup_registry (codeintel-projects.yaml)."""
    p = _project(project)
    meta = {r["k"]: r["v"] for r in _rows(p, "MATCH (m:Meta) WHERE m.key IN ['cleanup_registry', 'graph_schema'] "
                                          "RETURN m.key AS k, m.value AS v")}
    tables = _rows(p, "MATCH (t:CleanupTable) RETURN t.name AS `table`, t.mode AS mode, t.reason AS reason, "
                   "t.triggers AS triggers ORDER BY t.name", None, 500)
    if not symbol and not file:
        return {
            "project": p.name,
            "registry": meta.get("cleanup_registry", "absent"),
            "modes": _rows(p, "MATCH (m:CleanupMode) RETURN m.name AS mode, m.description AS description", None, 50),
            "tables": tables,
            "sites": _rows(p, "MATCH (c:ConnSite) RETURN c.qualname AS site, c.opens AS opens, c.resolved AS resolved, "
                           "c.tests AS tests ORDER BY c.tests DESC", None, limit),
            "listed_tests": _rows(p, "MATCH (t:File)-[e:TEST_CLEANUP]->(m:CleanupMode) RETURN t.path AS test_file, "
                                  "e.test_id AS test, m.name AS mode, e.reason AS reason, e.tables AS tables",
                                  None, limit),
        }
    where, params = [], {}
    if symbol:
        where.append("(c.qualname = $sym OR c.qualname ENDS WITH $dsym)")
        params.update(sym=symbol, dsym="." + symbol)
    if file:
        where.append("s.file = $file")
        params["file"] = _norm_path(file)
    sites = _rows(p, f"MATCH (c:ConnSite)-[:SITE_IS]->(s:Symbol) WHERE {' AND '.join(where)} "
                  "RETURN DISTINCT c.qualname AS site, c.opens AS opens, s.file AS file, s.line AS line", params, limit)
    out = []
    for st in sites:
        tests = _rows(p, "MATCH (t:File)-[e:TEST_DEPENDS_ON_CONNECTION]->(s:Symbol) WHERE e.site = $site "
                      "RETURN t.path AS test, min(e.depth) AS depth, min(e.via) AS via, min(e.mode) AS mode "
                      "ORDER BY depth, test", {"site": st["site"]}, limit)
        out.append({**st, "tests": tests})
    files = sorted({t["test"] for st in out for t in st["tests"]})
    listed = _rows(p, "MATCH (t:File)-[e:TEST_CLEANUP]->(m:CleanupMode) WHERE t.path IN $files RETURN t.path AS "
                   "test_file, e.test_id AS test, m.name AS mode, e.reason AS reason, e.tables AS tables",
                   {"files": files}, limit) if files else []
    gw, gp = ["g.kind = 'site'"], {}
    if symbol:
        gw.append("g.ref ENDS WITH $sym")
        gp["sym"] = symbol
    if file:
        gw.append("g.file = $file")
        gp["file"] = _norm_path(file)
    gaps = _rows(p, f"MATCH (g:RegistryGap) WHERE {' AND '.join(gw)} RETURN g.ref AS site, g.file AS file, "
                 "g.detail AS opens", gp, limit)
    w = _stale_warning(_freshness(p))
    return {**({"warning": w} if w else {}), "project": p.name,
            "registry": meta.get("cleanup_registry", "absent"), "sites": out, "listed_tests": listed,
            "tables_not_default": tables, "unresolved_sites": gaps}


@mcp.tool()
def cypher(query: str, limit: int = 200, project: str | None = None) -> list[dict]:
    """Run a read-only Cypher query (Kuzu dialect) against the graph; see graph_info for the schema.
    The database is opened read-only: writes fail. project: registry name; REQUIRED (omitted: an error listing the projects)."""
    p = _project(project)
    return _rows(p, query, None, max(1, min(limit, 2000)))


if __name__ == "__main__":
    try:   # an invalid registry stops the server with the field named (docker logs codeintel-graph)
        _registry()
    except ValueError as e:
        print(f"codeintel-graph: ПОМИЛКА реєстру проєктів: {e}", file=sys.stderr)
        sys.exit(2)
    print("codeintel-graph: projects " + ", ".join(_registry()[0]), file=sys.stderr)
    import uvicorn
    uvicorn.run(http_app(), host="0.0.0.0", port=PORT, log_level="info")
