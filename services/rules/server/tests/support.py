"""Shared test seam of the rules service.

Every test that needs the running service goes through this module, so the wiring contract lives in ONE place:

    main.create_app(*, data_dir, registry_path, mappings_dir, catalogue_dir, repos_dir, token,
                    config=None, clock=None) -> ASGI app

* ``data_dir``      writable volume: ``catalogue.db``, ``projects/<key>.db``, ``raw/<key>/<run_id>.<ext>.gz``
* ``registry_path`` ``codeintel-projects.yaml`` (identity of projects comes only from it)
* ``mappings_dir``  ``mappings/<key>.yaml`` (read only)
* ``catalogue_dir`` git working tree of ``dev-rules`` (read only; the service reads ``HEAD`` with git)
* ``repos_dir``     ``<repos_dir>/<key>/git`` is the ``.git`` directory of project ``<key>`` (read only)
* ``token``         the proxy token (compared in constant time)
* ``config``        optional dict shaped like ``rules.yaml`` (``retention``, ``ingest``) merged over the defaults
* ``clock``         object with ``now() -> datetime`` (timezone-aware UTC); defaults to the real clock

A registry or config error makes ``create_app`` raise ``ValueError`` naming the offending field.

The tests never sleep: time comes from ``FakeClock``.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

TESTS = Path(__file__).resolve().parent
TESTDATA = TESTS / "testdata"
CATALOGUE_SHA = "5a0d2d7"  # dev-rules commit the fixtures are copied from (why/how in every rule, groups of areas, ext.group)
CATALOGUE_WHYHOW_SHA = "b8d532e"  # the snapshot that added `why` and `how` and nothing else yet (areas without groups, `code:` keys)
CATALOGUE_WHYHOW_FIXTURE = TESTDATA / "catalogue" / CATALOGUE_WHYHOW_SHA
CATALOGUE_OLD_SHA = "1bf2b6f"  # the previous snapshot: no `why`/`how` at all, used for version-change and hash tests
CATALOGUE_OLD_FIXTURE = TESTDATA / "catalogue" / CATALOGUE_OLD_SHA
CATALOGUE_FIXTURE = TESTDATA / "catalogue" / CATALOGUE_SHA

HOST = "http://rules.codeintel.localhost"
TOKEN = "proxy-token-for-tests"
OWNER_TOKEN = "owner-token-for-tests"  # the owner key: sent ONLY in the header below to get a one-time ticket
OWNER_COOKIE = "codeintel_owner"  # holds a random session id (never the key)
OWNER_HEADER = "Authorization"  # the owner key travels as `Authorization: Bearer <key>` (Caddy redacts that header in its log)
TICKET_PATH = "/api/owner-ticket"
MCP_ACCEPT = "application/json, text/event-stream"

REGISTRY_YAML = """\
version: 1
projects:
  sample:
    title: Sample
    repo_path: /Users/test/Sample
    branch: dev
    graph:
      services:
        - {name: server, indexer: scip-python}
        - {name: web, indexer: scip-typescript}
  demo:
    title: Demo
    repo_path: /Users/test/Demo
    branch: local
    graph:
      services:
        - {name: api, indexer: scip-python}
"""
# project key -> branch of the registry (the "main" branch of the project)
BRANCHES = {"sample": "dev", "demo": "local"}


class FakeClock:
    """Deterministic clock; the tests advance it instead of sleeping."""

    def __init__(self, start: datetime | None = None):
        self._now = start or datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kw) -> None:
        self._now += timedelta(**kw)


def git(cwd: Path | str, *args: str, env_extra: dict | None = None) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.test", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.test", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
               **(env_extra or {}))
    r = subprocess.run(["git", "-c", "safe.directory=*", "-c", "commit.gpgsign=false", *args], cwd=str(cwd),
                       env=env, capture_output=True, text=True, check=True)
    return r.stdout.strip()


class Repo:
    """A throw-away git repository (working tree) with a helper to commit files."""

    def __init__(self, path: Path, branch: str):
        self.path = path
        path.mkdir(parents=True, exist_ok=True)
        git(path, "init", "-q", "-b", branch)

    def commit(self, files: dict[str, str | None], message: str = "c") -> str:
        """Write (``str``) or delete (``None``) files and commit; returns the commit SHA (40 hex)."""
        for rel, body in files.items():
            target = self.path / rel
            if body is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "--allow-empty", "-m", message)
        return self.head()

    def head(self) -> str:
        return git(self.path, "rev-parse", "HEAD")

    def checkout_new_branch(self, name: str) -> None:
        git(self.path, "checkout", "-q", "-b", name)

    def checkout(self, name: str) -> None:
        git(self.path, "checkout", "-q", name)


class Env:
    """A complete on-disk environment for ``create_app``; one per test (cheap: a few small files)."""

    def __init__(self, *, with_catalogue_repo: bool = True, registry_yaml: str = REGISTRY_YAML,
                 config: dict | None = None, clock: FakeClock | None = None):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.root = root
        self.data_dir = root / "data"
        self.mappings_dir = root / "mappings"
        self.repos_dir = root / "repos"
        self.catalogue_dir = root / "dev-rules"
        self.registry_path = root / "codeintel-projects.yaml"
        for d in (self.data_dir, self.mappings_dir, self.repos_dir):
            d.mkdir()
        self.registry_path.write_text(registry_yaml, encoding="utf-8")
        self.config = config
        self.owner_token: str | None = OWNER_TOKEN  # None: no owner key is configured (settings stay read-only for everybody)
        self.clock = clock or FakeClock()
        self.catalogue_repo: Repo | None = None
        self.catalogue_sha: str | None = None
        if with_catalogue_repo:
            self.catalogue_repo = Repo(self.catalogue_dir, "main")
            self.catalogue_sha = self.catalogue_repo.commit(read_tree(CATALOGUE_FIXTURE), "catalogue")
        else:
            self.catalogue_dir.mkdir()
        self.repos: dict[str, Repo] = {}
        self.client = None
        self.HO: dict | None = None  # the owner session of the client ``start`` made: agent key + the cookie of a real ticket login

    # ---- project repositories -------------------------------------------------
    def project_repo(self, key: str) -> Repo:
        """Git repository of project ``key`` (branch from the registry), exposed at ``repos/<key>/git``."""
        if key not in self.repos:
            repo = Repo(self.root / "work" / key, BRANCHES[key])
            (self.repos_dir / key).mkdir(exist_ok=True)
            os.symlink(repo.path / ".git", self.repos_dir / key / "git")
            self.repos[key] = repo
        return self.repos[key]

    # ---- app -----------------------------------------------------------------
    def app(self):
        import main  # the composition root of the service under test

        return main.create_app(data_dir=str(self.data_dir), registry_path=str(self.registry_path),
                               mappings_dir=str(self.mappings_dir), catalogue_dir=str(self.catalogue_dir),
                               repos_dir=str(self.repos_dir), token=TOKEN, owner_token=self.owner_token, config=self.config,
                               clock=self.clock)

    def start(self, **client_kw):
        """Start the app in a TestClient (lifespan on). Closed by ``close``."""
        from starlette.testclient import TestClient

        client_kw.setdefault("base_url", HOST)
        self.client = TestClient(self.app(), **client_kw)
        self.client.__enter__()
        if self.owner_token:
            self.HO = owner_session(self.client, self.owner_token)
        return self.client

    def close(self) -> None:
        if self.client is not None:
            self.client.__exit__(None, None, None)
            self.client = None
        self._tmp.cleanup()

    # ---- helpers -------------------------------------------------------------
    H = {"X-Codeintel-Token": TOKEN}

    def sha256_of(self, path: Path) -> str:
        import hashlib

        return hashlib.sha256(path.read_bytes()).hexdigest()

    def import_catalogue(self):
        r = self.client.post("/api/catalogue/import", headers=self.H,
                             json={"sha": self.catalogue_repo.head(), "dirty": False})
        assert r.status_code == 200, r.text
        return r.json()

    def project_db(self, key: str) -> Path:
        return self.data_dir / "projects" / f"{key}.db"


def read_tree(root: Path) -> dict[str, str]:
    """All files under ``root`` as ``relative path -> text`` (used to seed temporary repositories)."""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = p.read_text(encoding="utf-8")
    return out


def copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst)


# ---------------------------------------------------------------- MCP over Streamable HTTP (stateless, JSON)

def mcp_rpc(client, method: str, params: dict | None = None, *, headers: dict | None = None, rid: int = 1):
    hdr = dict(Env.H, Accept=MCP_ACCEPT, **(headers or {}))
    body = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        body["params"] = params
    r = client.post("/mcp", headers=hdr, json=body)
    assert r.status_code == 200, r.text
    text = r.text
    if "data:" in text:  # SSE framing fallback
        text = next(line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
        return json.loads(text)
    return r.json()


def mcp_initialize(client) -> None:
    mcp_rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "t", "version": "1"}})


# ---------------------------------------------------------------- the two protocol eras (MCP spec 2026-07-28)
# Handshake era (up to 2025-11-25): `initialize`, then requests. Modern era (2026-07-28): no handshake, every request
# carries the version in the MCP-Protocol-Version header and in params._meta (wire measured with the mcp 2.x client).
LEGACY_VERSION = "2025-11-25"
MODERN_VERSION = "2026-07-28"


def modern_meta() -> dict:
    return {"io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
            "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {}}


def mcp_modern_raw(client, method: str, params: dict | None = None, *, token: bool = True, rid: int = 1):
    """One stateless 2026-07-28 request as the SDK client sends it; returns the HTTP response."""
    hdr = {"Accept": MCP_ACCEPT, "MCP-Protocol-Version": MODERN_VERSION, "Mcp-Method": method}
    if token:
        hdr.update(Env.H)
    if method == "tools/call" and params:
        hdr["Mcp-Name"] = params["name"]
    p = dict(params or {})
    p["_meta"] = {**modern_meta(), **p.get("_meta", {})}
    return client.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": rid, "method": method, "params": p})


def mcp_modern(client, method: str, params: dict | None = None, *, rid: int = 1) -> dict:
    r = mcp_modern_raw(client, method, params, rid=rid)
    assert r.status_code == 200, r.text
    text = r.text
    if "data:" in text:
        text = next(line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
        return json.loads(text)
    return r.json()


def mcp_tools(client) -> list[dict]:
    mcp_initialize(client)
    return mcp_rpc(client, "tools/list", rid=2)["result"]["tools"]


def mcp_call(client, name: str, args: dict, *, expect_error: bool = False):
    """Call a tool. Returns the decoded JSON of the first text content, or the error text when ``expect_error``."""
    res = mcp_rpc(client, "tools/call", {"name": name, "arguments": args}, rid=3)
    if "error" in res:  # JSON-RPC level error (e.g. argument validation)
        assert expect_error, res
        return res["error"]["message"]
    result = res["result"]
    text = result["content"][0]["text"]
    if expect_error:
        assert result.get("isError"), result
        return text
    assert not result.get("isError"), result
    return json.loads(text)


# ---------------------------------------------------------------- settings seam (application level, no HTTP)

def make_settings(env: Env):
    """Contract used by the store/settings tests (PLAN Task 7).

        SqliteProjectStore(data_dir: str, clock, projects: dict[str, ProjectRef])   (adapters.driven.sqlite_project_store)
            - one SQLite file per project: ``<data_dir>/projects/<key>.db``; ``close()``
            - construction never fails because ONE file is damaged: that project raises on access, the others work
        SettingsService(store, clock)                                               (application.settings)
            get(project) -> state: .selection (Selection), .catalogue_version (int|None), .confirmed (bool),
                                   .overrides (list: .id .rule_id .action .severity .paths .reason .created_at)
            save(project, selection, catalogue_version) -> None
            add_override(project, override) -> id          (ValueError: empty reason / bad action / bad severity)
            delete_override(project, override_id) -> None  (LookupError for an unknown id)
            history(project) -> list[dict] oldest first; each: kind ("settings"|"catalogue_upgrade"|"reset_results"),
                                   by ("page"), at (ISO time from the clock), before / after (dicts, see tests)
            upgrade_catalogue(project, version) -> None
            reset_results(project) -> None
        An unknown project raises ValueError listing the registry keys.
    """
    from adapters.driven.registry_yaml import YamlRegistry
    from adapters.driven.sqlite_project_store import SqliteProjectStore
    from application.settings import SettingsService

    projects = YamlRegistry().load(str(env.registry_path))
    store = SqliteProjectStore(data_dir=str(env.data_dir), clock=env.clock, projects=projects)
    return store, SettingsService(store=store, clock=env.clock)


def owner_session(client, key: str = OWNER_TOKEN) -> dict[str, str]:
    """Log in as the owner the way ``bin/open-page.sh --owner`` does: the key goes in a header to the ticket endpoint, the
    ticket is burnt at ``/login?ticket=``.  Returns request headers (agent key + the session cookie).  The cookie is taken
    off the client's jar again so that the client itself stays the plain agent client."""
    import re

    t = client.post(TICKET_PATH, headers=bearer(key))
    assert t.status_code == 200, t.text
    r = client.post("/api/owner-login", json={"ticket": t.json()["ticket"]})
    assert r.status_code == 200, r.text
    sid = re.search(rf"{OWNER_COOKIE}=([^;]+)", r.headers["set-cookie"]).group(1)
    client.cookies.clear()
    return {"X-Codeintel-Token": TOKEN, "Cookie": f"{OWNER_COOKIE}={sid}"}


def bearer(key: str) -> dict[str, str]:
    """The header the owner key travels in: ``Authorization: Bearer <key>``."""
    return {OWNER_HEADER: f"Bearer {key}"}
