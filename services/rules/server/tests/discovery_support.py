"""Shared seam of the discovery tests (PLAN phase 2A, DESIGN 13).  The contracts the tests rely on live HERE, in one place.

Catalogue fixture: ``testdata/catalogue/363c36b`` (dev-rules 363c36b: markers of process and facets, ``ext.discovery``,
profile ``services-monorepo``, ARCH-030, 150 rules).  ``5a0d2d7`` is the catalogue WITHOUT discovery data.

TreeFacts (``domain.discovery.propose.TreeFacts``): the adapter's output and the domain's input.  ``TreeFacts.from_json(dict)``
and ``facts.to_json() -> dict`` round-trip this JSON (it is also the format of ``testdata/discovery/*.json``):

    {"commit": sha, "branch": str,
     "paths": [every path of the commit, sorted; ignore globs are NOT applied by the adapter],
     "deps": {"<manifest dir, "." for the repo root>": [{"name", "version", "exact": bool, "source": "file:line", "ecosystem": npm|pypi|go}]},
     "frameworks": {"<ecosystem>": [package names that are shown as frameworks (stack.yaml)]},
     "grep": [{"regex": str, "in": [globs], "files": [names of files that match; secrets already excluded]}],
     "closed_world": {"<path of a file matched by an arch-test marker>": <number of lines that match the closed_world regex>},
     "authors": [{"commits": m, "distinct": n}],
     "registry": ["graph" | "docs" | "serena", ...], "overlay": ["worklog"?],
     "ext_languages": {".py": "python", ...}}

The domain itself drops grep files under ``ignore`` and ``content_ignore`` (they are data of the catalogue).

``propose(facts, catalogue) -> Discovered`` with ``.proposal`` (dict: ``profile``, ``approaches`` sorted list, ``dims``
{``process``: sorted list} (``{}`` when the catalogue has no process markers), ``facets`` sorted list, ``level``),
``.evidence`` (dict: ``entries`` [§13.5 items], ``profile`` {``fallback``: bool}, ``level`` {``level``, ``roots``:
[{``path``, ``checks``: {check id: {``files``: [...], ``closed_world_files``: [...]}}}], ``reason``: str}, ``notes``: [str]),
``.stack_summary`` (dict: ``roots`` [{``path``, ``languages`` [{``language``, ``files``, ``share``}], ``frameworks``
[{``name``, ``version``, ``source``}], ``manifests``}], ``languages`` [same shape as per root]), ``.proposal_hash`` (sha256 hex).

Runtime seam of the composed service: ``main.create_app(...)`` returns an object with ``.discovery`` (``run(project, trigger)
-> dict(discovery_id, status, commit, deduped, settings_effect)``, ``join()`` waits for queued background runs - no sleeping,
``poller.step() -> list`` does one poll cycle when ``discovery.poll_s`` of the (fake) clock has passed).  Paths of the data
the discovery reads come from ``config["discovery"]``: ``stack_file``, ``secret_excludes_file``, ``worklog_projects_file``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

import yaml

from support import TESTDATA, Env, FakeClock, Repo, read_tree

CAT_DISCOVERY_SHA = "363c36b"
CAT_DISCOVERY = TESTDATA / "catalogue" / CAT_DISCOVERY_SHA
CAT_NO_DISCOVERY = TESTDATA / "catalogue" / "5a0d2d7"
DISCO_DATA = TESTDATA / "discovery"
LOCKFILES = TESTDATA / "lockfiles"
SECRET_EXCLUDES = DISCO_DATA / "secret-excludes.txt"
SAMPLE_SNAPSHOT = "sample-6042c4c"
DEMO_SNAPSHOT = "demo-7c1896b"

EXT_LANGUAGES = {".py": "python", ".ts": "typescript", ".tsx": "typescript", ".js": "javascript", ".go": "go"}


def doc_exists(_ref: str) -> bool:
    return True


def catalogue_index(fixture: Path = CAT_DISCOVERY) -> dict:
    return yaml.safe_load((fixture / "rules" / "index.yaml").read_text(encoding="utf-8"))


@lru_cache(maxsize=4)
def _parsed(fixture: Path):
    from domain.catalogue import parse_catalogue

    return parse_catalogue(catalogue_index(fixture), doc_exists)


def parse_cat(fixture: Path = CAT_DISCOVERY):
    """(Catalogue, warnings) of a fixture; cached, the catalogue is immutable."""
    return _parsed(fixture)


def snapshot(name: str) -> dict:
    return json.loads((DISCO_DATA / f"{name}.json").read_text(encoding="utf-8"))


def facts_of(data: dict):
    from domain.discovery.propose import TreeFacts

    return TreeFacts.from_json(copy.deepcopy(data))


def propose(data: dict, fixture: Path = CAT_DISCOVERY):
    from domain.discovery.propose import propose as run

    return run(facts_of(data), parse_cat(fixture)[0])


# ---------------------------------------------------------------- synthetic trees

def facts_json(paths=(), *, deps=None, grep=None, closed_world=None, authors=None, registry=(), overlay=()) -> dict:
    return {"commit": "0" * 40, "branch": "main", "paths": sorted(paths), "deps": deps or {}, "frameworks": {},
            "grep": grep or [], "closed_world": closed_world or {},
            "authors": authors if authors is not None else [{"commits": 200, "distinct": 1}],
            "registry": list(registry), "overlay": list(overlay), "ext_languages": EXT_LANGUAGES}


def sources(directory: str, n: int, ext: str = ".py") -> list[str]:
    return [f"{directory}/src/m{i}{ext}" for i in range(n)]


def code_root(directory: str, manifest: str = "pyproject.toml", n: int = 10, ext: str = ".py") -> list[str]:
    """A code root: its manifest and ``n`` source files (10 is the threshold of the catalogue)."""
    return [f"{directory}/{manifest}", *sources(directory, n, ext)]


def grep_hit(regex: str, include: list[str], files: list[str]) -> dict:
    return {"regex": regex, "in": include, "files": sorted(files)}


@lru_cache(maxsize=1)
def _ext() -> dict:
    return catalogue_index()["ext"]


def content_marker(facet_id: str, index: int = 0) -> dict:
    """The ``{content, in, ...}`` marker number ``index`` of a facet of the real catalogue (never retyped in a test)."""
    item = next(f for f in _ext()["facets"] if f["id"] == facet_id)
    return [m for m in item["markers"] if isinstance(m, dict) and "content" in m][index]


def grep_for(facet_id: str, files: list[str], index: int = 0) -> dict:
    m = content_marker(facet_id, index)
    return grep_hit(m["content"], m["in"], files)


# ---------------------------------------------------------------- git

def commit_as(repo: Repo, files: dict[str, str | bytes | None], email: str, message: str = "c") -> str:
    """Commit with a chosen author address (``support.git`` fixes it)."""
    for rel, body in files.items():
        target = repo.path / rel
        if body is None:
            target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
    env = dict(os.environ, GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL=email,
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    for args in (["add", "-A"], ["commit", "-q", "--allow-empty", "-m", message]):
        subprocess.run(["git", "-c", "safe.directory=*", "-c", "commit.gpgsign=false", *args], cwd=str(repo.path), env=env,
                       capture_output=True, check=True)
    return repo.head()


def stat_snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """Every file under ``root`` (the ``.git`` directory included) as ``path -> (mtime_ns, size)``."""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[p.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size)
    return out


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- an Sample-shaped and a Demo-shaped repository

SAMPLE_FILES = {
    "openspec/config.yaml": "schema: spec-driven\n",
    "openspec/specs/a/spec.md": "# a\n",
    ".claude/agents/architect.md": "x\n", ".claude/agents/dev.md": "x\n",
    ".claude/hooks/guard-push.sh": "x\n", ".claude/hooks/test-guards.sh": "x\n",
    "server/pyproject.toml": "[project]\nname='s'\n", "server/contexts/live/public.py": "",
    "server/contexts/live/domain/a.py": "", "server/contexts/live/ports/p.py": "", "server/contexts/live/application/u.py": "",
    "server/contexts/live/adapters/driving/h.py": "", "server/contexts/live/adapters/driven/d.py": "",
    "server/contexts/live/adapters/driven/e.py": "", "server/shared/x.py": "",
    "server/tests/test_architecture.py": "# DELIBERATE: every file belongs to exactly one layer\n",
    "web/package.json": '{"name": "w"}\n', "web/src/architecture.test.ts": "// unknown file fails the build\n",
    "web/src/a.ts": "", "web/dist-graph.test.ts": "",
    "compose.yml": "services: {}\n", "Dockerfile": "FROM scratch\n",
}


def sample_shaped(repo: Repo) -> str:
    files = dict(SAMPLE_FILES)
    for i in range(10):
        files[f"server/contexts/live/domain/m{i}.py"] = ""
        files[f"web/src/m{i}.ts"] = ""
    return repo.commit(files, "sample-shaped")


def demo_shaped(repo: Repo) -> str:
    files = {"openspec/config.yaml": "x\n", ".claude/agents/a.md": "x\n", ".claude/agents/b.md": "x\n",
             ".claude/hooks/guard-delivery.sh": "x\n", "api/requirements.txt": "fastapi\n", "gateway/go.mod": "module x\n",
             "frontend/package.json": '{"name": "f"}\n', "api/app/routers/r.py": "", "api/app/services/s.py": "",
             "api/app/models/m.py": ""}
    for i in range(10):
        files[f"api/app/routers/r{i}.py"] = ""
        files[f"gateway/cmd/m{i}.go"] = ""
        files[f"frontend/src/c{i}.ts"] = ""
    return repo.commit(files, "demo-shaped")


# ---------------------------------------------------------------- the composed service with discovery

class DiscoEnv:
    """``Env`` with the discovery catalogue imported, the data files of the discovery in a temp dir and a real discovery
    config.  ``self.env`` is the ordinary ``support.Env``; use ``self.client`` and ``Env.H`` as everywhere else."""

    def __init__(self, *, discovery: dict | None = None, catalogue: Path = CAT_DISCOVERY, owner_session: bool = True):
        import tempfile

        self._tmp_holder = tempfile.TemporaryDirectory()
        files = Path(self._tmp_holder.name)
        shutil.copy(SECRET_EXCLUDES, files / "secret-excludes.txt")
        (files / "worklog-projects.yaml").write_text("default: demo\nprojects:\n  sample: {}\n  demo: {}\n", encoding="utf-8")
        stack = Path(os.environ.get("RULES_DISCOVERY_DIR", "/discovery")) / "stack.yaml"
        shutil.copy(stack, files / "stack.yaml")
        cfg = {"discovery": {"enabled": True, "poll_s": 300, "keep": 200, "max_file_bytes": 1_048_576, "max_grep_files": 500,
                             "author_commits": 200, "stack_file": str(files / "stack.yaml"),
                             "secret_excludes_file": str(files / "secret-excludes.txt"),
                             "worklog_projects_file": str(files / "worklog-projects.yaml")}}
        cfg["discovery"].update(discovery or {})
        self.clock = FakeClock()
        self.env = Env(config=cfg, clock=self.clock)
        self.catalogue_dir = catalogue
        if catalogue != CAT_NO_DISCOVERY:
            self.env.catalogue_repo.commit(read_tree(catalogue), "discovery data")
        self.sample = self.env.project_repo("sample")
        self.demo = self.env.project_repo("demo")
        self.client = None
        self.owner_session = owner_session

    def start(self, **kw):
        self.client = self.env.start(**kw)
        self.H = Env.H
        self.HO = self.env.HO
        return self.client

    @property
    def app(self):
        return self.client.app

    @property
    def discovery(self):
        return self.client.app.discovery

    def import_catalogue(self):
        return self.env.import_catalogue()

    def db(self, project: str = "sample") -> Path:
        return self.env.project_db(project)

    def sql(self, project: str, query: str, *args):
        import sqlite3

        con = sqlite3.connect(f"file:{self.db(project)}?mode=ro", uri=True)
        try:
            return con.execute(query, args).fetchall()
        finally:
            con.close()

    def close(self):
        self.env.close()
        self._tmp_holder.cleanup()


# ---------------------------------------------------------------- the CommitTree port and its git adapter (PLAN Task D3)

COMMIT_TREE_SEAM = """\
Seam of the git adapter (``adapters.driven.git_commit_tree.GitCommitTree`` implements ``ports.discovery.CommitTree``)::

    GitCommitTree(git_dir, *, secrets=SecretPaths(load_secret_patterns(secret_excludes_file)), max_file_bytes, max_grep_files)

``git_dir`` is the ``.git`` directory (``--git-dir``; never a working tree); ``secret_excludes_file`` is the rsync-style list
of ``secret-excludes.txt`` (first matching line wins, ``+ name`` re-includes, a trailing ``/`` is a directory, a pattern
without ``/`` matches the base name at any depth).  Methods (a failure is ``ports.catalogue.SourceError`` with English text,
never with file contents; a SHA or branch that is not what it must be is rejected before git sees it):

    head(branch) -> sha | None          paths(sha) -> tuple[str, ...]     sorted, NUL-split, every path of the commit
    read(sha, path) -> bytes | None     None: excluded path, ``.claude/``, larger than max_file_bytes, or not in the commit
    grep_files(sha, regex, include_globs, exclude_globs) -> tuple[str, ...]   names only, sorted, <= max_grep_files
    author_count(sha, commits) -> int   distinct author addresses of the last ``commits`` commits, after the commit's .mailmap
"""


def make_commit_tree(repo: Repo, *, max_file_bytes: int = 1_048_576, max_grep_files: int = 500, git_dir: Path | None = None):
    from adapters.driven.git_commit_tree import GitCommitTree, SecretPaths, load_secret_patterns

    secrets = SecretPaths(load_secret_patterns(str(SECRET_EXCLUDES)))
    return GitCommitTree(str(git_dir or repo.path / ".git"), secrets=secrets, max_file_bytes=max_file_bytes,
                         max_grep_files=max_grep_files)
