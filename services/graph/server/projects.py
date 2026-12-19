#!/usr/bin/env python3
"""Project registry of the code-intelligence overlay (codeintel-projects.yaml in the private overlay,
$CODEINTEL_PRIVATE_DIR; the core ships codeintel-projects.example.yaml).

One registry for codeintel-graph, codeintel-docs and codeintel-serena; codeintel-worklog keeps its own
worklog/projects.yaml (Jira, working day). The keys (e.g. `demo`) are the same in both, so an
agent passes one `project` name to every MCP.

No secrets here: paths, branch, indexers, file names. An invalid registry stops the service with a
message naming the field (graph server at start, up.sh / reindex.sh / docs index.sh before any work).

Library + CLI (run inside the graph image, which has PyYAML; no Python on the host):
  projects.py <registry> check                 summary, exit 1 with the field on error
  projects.py <registry> names                 one name per line, registry order
  projects.py <registry> default               the registry default (optional key); exit 1 when none
  projects.py <registry> env <name>            shell assignments for reindex.sh (P_*), quoted
  projects.py <registry> services <name>       graph service directories of the project, one per line (safe-copy.sh)
  projects.py <registry> which <abs path>      project whose checkout or sibling work tree holds the path (exit 1: none)
  projects.py <registry> watch                 name<TAB>repo_path<TAB>branch per project
  projects.py <registry> docs                  name<TAB>repo_path<TAB>branch<TAB>library<TAB>paths(,)<TAB>options<TAB>libraries(,)
  projects.py <registry> compose-override      compose file: per-project .git mounts for the graph server
  projects.py <registry> layout <name>          the project's test layout as JSON (testedges.Layout)
  projects.py <registry> serena-override [--external]  compose file: Serena mirror roots (volumes, sync roots);
                                               --external: mirror volumes declared external (single compose project)
  projects.py <registry> serena-seed            root<TAB>pattern<TAB>languages(,)<TAB>ignored(,) per mirrored dir;
                                               a parent root itself with an empty pattern
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import posixpath
import re
import shlex
import sys
from dataclasses import dataclass, field

import yaml

_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")                 # same rule as worklog project ids
_SVC = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")     # a top-level directory of the repo
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_REL = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_./-]{0,255}$")
_MEM = re.compile(r"^[1-9][0-9]{0,2}[mg]$")
_LIB = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}@([A-Za-z0-9][A-Za-z0-9._+-]{0,63}|-)$")
INDEXERS = ("scip-python", "scip-go", "scip-typescript")
# Python minor versions a scip-python service may pin (`python:`); reindex.sh maps each to a pinned
# base image of the indexer. Needed when a lock holds wheels for one minor only.
PYTHONS = ("3.11",)
# Serena language server per graph indexer (the order of first appearance in graph.services is kept).
SERENA_LANG = {"scip-python": "python", "scip-go": "go", "scip-typescript": "typescript"}
SERENA_LANGS = ("python", "go", "typescript")
_GLOB = re.compile(r"^[A-Za-z0-9._*?/-]{1,128}$")
_VOL = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


def default_test_side(services, extra_suites) -> tuple[str, ...]:
    """Test-side files (tests and their helpers) by convention, when the registry sets no graph.test_layout:
    python service -> <svc>/tests/**.py; typescript -> <svc>/tests/**.ts(x) and <svc>/**.test.ts(x);
    go -> <svc>/**_test.go; an extra suite -> any .py/.ts(x) below it."""
    out = []
    for s in services:
        n = re.escape(s.name)
        if s.indexer == "scip-python":
            out.append(rf"^{n}/tests/.*\.py$")
        elif s.indexer == "scip-typescript":
            out += [rf"^{n}/tests/.*\.tsx?$", rf"^{n}/.*\.test\.tsx?$"]
        elif s.indexer == "scip-go":
            out.append(rf"^{n}/.*_test\.go$")
    for x in extra_suites:
        out.append(rf"^{re.escape(x)}/.*\.(py|tsx?)$")
    return tuple(out)


@dataclass(frozen=True)
class Service:
    name: str            # top-level directory; graph paths are "<name>/<relpath>"
    indexer: str
    memory: str = "3g"
    requirements: str = ""   # scip-python only: lock file inside the service directory
    python: str = ""         # scip-python only: minor version of the venv (PYTHONS); "" = image default 3.12


@dataclass(frozen=True)
class Docs:
    library: str                     # Grounded Docs library holding the project's own documents
    paths: tuple[str, ...]           # repo paths exported with git archive
    options: str                     # extra `scrape` options
    libraries: tuple[str, ...]       # shared libraries this project uses, "name@version" (from libraries.txt)


@dataclass(frozen=True)
class Project:
    name: str
    title: str
    repo_path: str
    branch: str
    services: tuple[Service, ...]
    runtime_readers: str | None      # path relative to the registry's directory, None = no runtime-reader rules
    cleanup_registry: str | None     # repo-relative path, None = no cleanup layer
    extra_suites: tuple[str, ...]    # top-level test dirs that are not indexed services (e.g. e2e)
    docs: Docs | None
    serena_worktrees: str | None     # glob of sibling work trees activated in Serena, e.g. "wt-*"
    raw: dict = field(default_factory=dict, compare=False, repr=False)
    test_side: tuple[str, ...] = ()  # regexes of test-side files (graph.test_layout.test_side or the convention)
    serena: dict = field(default_factory=dict, compare=False)   # mirror, languages, ignored_paths, mirror_excludes, volume

    @property
    def suites(self) -> tuple[str, ...]:
        return tuple(s.name for s in self.services) + self.extra_suites

    def layout(self) -> dict:
        """The test layout testedges uses (graph services, TypeScript services with the '@/' alias, test-side files)."""
        return {"services": [s.name for s in self.services],
                "ts_services": [s.name for s in self.services if s.indexer == "scip-typescript"],
                "test_side": list(self.test_side)}

    @property
    def mirror_root(self) -> str:
        return posixpath.dirname(self.repo_path)

    def public(self) -> dict:
        """The project's settings as agents see them (project_list / project_show)."""
        return {
            "name": self.name, "title": self.title, "repo_path": self.repo_path, "branch": self.branch,
            "graph": {"services": [{"name": s.name, "indexer": s.indexer} for s in self.services],
                      "runtime_readers": self.runtime_readers, "cleanup_registry": self.cleanup_registry,
                      "extra_suites": list(self.extra_suites)},
            "docs": None if self.docs is None else {
                "project_docs_library": self.docs.library, "paths": list(self.docs.paths),
                "libraries": list(self.docs.libraries)},
            "serena": {"activate_project": self.repo_path,
                       "worktrees": None if not self.serena_worktrees else
                       f"{self.repo_path.rsplit('/', 1)[0]}/{self.serena_worktrees}"},
        }


def _str(v, where: str, rx: re.Pattern, hint: str) -> str:
    if not isinstance(v, str) or not rx.match(v) or ".." in v.split("/"):
        raise ValueError(f"{where}: {hint}, маємо {v!r}")
    return v


def _service(p: str, i: int, c) -> Service:
    w = f"{p}.graph.services[{i}]"
    if not isinstance(c, dict):
        raise ValueError(f"{w}: очікується словник name + indexer")
    unknown = set(c) - {"name", "indexer", "memory", "requirements", "python"}
    if unknown:
        raise ValueError(f"{w}: невідомі поля {sorted(unknown)}")
    name = _str(c.get("name"), f"{w}.name", _SVC, "тека верхнього рівня репозиторію (без '/')")
    idx = c.get("indexer")
    if idx not in INDEXERS:
        raise ValueError(f"{w}.indexer: одне з {', '.join(INDEXERS)}, маємо {idx!r}")
    mem = c.get("memory", "3g")
    if not isinstance(mem, str) or not _MEM.match(mem):
        raise ValueError(f"{w}.memory: напр. 3g або 6g, маємо {mem!r}")
    req = c.get("requirements", "")
    if idx == "scip-python":
        req = _str(req or "requirements-lock.txt", f"{w}.requirements", _REL, "lock-файл у теці сервісу")
    elif req:
        raise ValueError(f"{w}.requirements: лише для scip-python")
    py = c.get("python", "")
    if py and idx != "scip-python":
        raise ValueError(f"{w}.python: лише для scip-python")
    if py and py not in PYTHONS:
        raise ValueError(f"{w}.python: одне з {', '.join(PYTHONS)}, маємо {py!r}")
    return Service(name, idx, mem, req, py)


def _project(pid: str, c) -> Project:
    if not isinstance(pid, str) or not _ID.match(pid):
        raise ValueError(f"id проєкту {pid!r}: малі латинські літери, цифри, дефіс (як у worklog)")
    p = f"projects.{pid}"
    if not isinstance(c, dict):
        raise ValueError(f"{p}: очікується словник")
    unknown = set(c) - {"title", "repo_path", "branch", "graph", "docs", "serena"}
    if unknown:
        raise ValueError(f"{p}: невідомі поля {sorted(unknown)}")
    repo = c.get("repo_path")
    if not isinstance(repo, str) or not repo.startswith("/") or repo.rstrip("/") != repo or ".." in repo.split("/") \
            or any(ch in repo for ch in "\n\t:'\""):
        raise ValueError(f"{p}.repo_path: абсолютний шлях головного чекауту (з каталогом .git), маємо {repo!r}")
    branch = _str(c.get("branch"), f"{p}.branch", _BRANCH, "гілка, яку індексує граф (напр. local)")
    g = c.get("graph")
    if not isinstance(g, dict):
        raise ValueError(f"{p}.graph: потрібен блок graph з services")
    unknown = set(g) - {"services", "runtime_readers", "cleanup_registry", "extra_suites", "test_layout"}
    if unknown:
        raise ValueError(f"{p}.graph: невідомі поля {sorted(unknown)}")
    raw_svcs = g.get("services")
    if not isinstance(raw_svcs, list) or not raw_svcs:
        raise ValueError(f"{p}.graph.services: непорожній список сервісів (name + indexer)")
    svcs = tuple(_service(p, i, s) for i, s in enumerate(raw_svcs))
    names = [s.name for s in svcs]
    if len(set(names)) != len(names):
        raise ValueError(f"{p}.graph.services: імена повторюються: {names}")
    rr = g.get("runtime_readers")
    rr = None if rr in (None, "") else _str(rr, f"{p}.graph.runtime_readers", _REL, "шлях відносно теки реєстру")
    cr = g.get("cleanup_registry")
    cr = None if cr in (None, "") else _str(cr, f"{p}.graph.cleanup_registry", _REL, "шлях відносно репозиторію")
    xs = g.get("extra_suites") or []
    if not isinstance(xs, list):
        raise ValueError(f"{p}.graph.extra_suites: список тек")
    xs = tuple(_str(x, f"{p}.graph.extra_suites", _SVC, "тека верхнього рівня") for x in xs)
    tl = g.get("test_layout")
    if tl is None:
        test_side = default_test_side(svcs, xs)
    else:
        if not isinstance(tl, dict) or set(tl) - {"test_side"}:
            raise ValueError(f"{p}.graph.test_layout: словник з полем test_side (список регулярних виразів)")
        ts = tl.get("test_side")
        if not isinstance(ts, list) or any(not isinstance(x, str) or not x for x in ts):
            raise ValueError(f"{p}.graph.test_layout.test_side: список регулярних виразів шляхів від кореня репо")
        for x in ts:
            try:
                re.compile(x)
            except re.error as e:
                raise ValueError(f"{p}.graph.test_layout.test_side: {x!r} не регулярний вираз ({e})") from None
        test_side = tuple(ts)
    d = c.get("docs")
    docs = None
    if d is not None:
        if not isinstance(d, dict):
            raise ValueError(f"{p}.docs: словник library + paths")
        unknown = set(d) - {"library", "paths", "options", "libraries"}
        if unknown:
            raise ValueError(f"{p}.docs: невідомі поля {sorted(unknown)}")
        lib = d.get("library", f"{pid}-docs")
        if lib != f"{pid}-docs":
            raise ValueError(f"{p}.docs.library: бібліотека документів проєкту зветься <project>-docs ({pid}-docs)")
        paths = d.get("paths")
        if not isinstance(paths, list) or not paths:
            raise ValueError(f"{p}.docs.paths: непорожній список шляхів репозиторію")
        paths = tuple(_str(x, f"{p}.docs.paths", _REL, "шлях відносно репозиторію").rstrip("/") for x in paths)
        opts = d.get("options", "")
        if not isinstance(opts, str) or any(ch in opts for ch in "\n\t;&|`$\\"):
            raise ValueError(f"{p}.docs.options: рядок опцій scrape без ; & | ` $ \\")
        libs = d.get("libraries") or []
        if not isinstance(libs, list):
            raise ValueError(f"{p}.docs.libraries: список name@version")
        libs = tuple(_str(x, f"{p}.docs.libraries", _LIB, "name@version з libraries.txt (version або -)")
                     for x in libs)
        docs = Docs(lib, paths, opts, libs)
    s = c.get("serena")
    wt = None
    if s is not None:
        if not isinstance(s, dict) or set(s) - {"worktrees", "mirror", "languages", "ignored_paths",
                                                "mirror_excludes", "volume"}:
            raise ValueError(f"{p}.serena: словник з полями worktrees, mirror, languages, ignored_paths, "
                             "mirror_excludes, volume")
        wt = s.get("worktrees")
        if wt is not None and (not isinstance(wt, str) or not re.match(r"^[A-Za-z0-9._-]*\*?[A-Za-z0-9._-]*$", wt)):
            raise ValueError(f"{p}.serena.worktrees: шаблон імені сусідніх тек, напр. wt-*")
    s = s or {}

    def _globs(key: str, rx: re.Pattern = _GLOB) -> tuple[str, ...] | None:
        v = s.get(key)
        if v is None:
            return None
        if not isinstance(v, list) or any(not isinstance(x, str) or not rx.match(x) for x in v):
            raise ValueError(f"{p}.serena.{key}: список шаблонів (літери, цифри, . _ - / * ?)")
        return tuple(v)

    base = posixpath.basename(repo)
    mirror = _globs("mirror", re.compile(r"^[A-Za-z0-9._*?-]{1,128}$"))
    if mirror is None:
        mirror = (base,) + ((wt,) if wt else ())
    langs = _globs("languages", re.compile(r"^[a-z]+$"))
    if langs is None:
        langs = tuple(dict.fromkeys(SERENA_LANG[x.indexer] for x in svcs))
    elif set(langs) - set(SERENA_LANGS):
        raise ValueError(f"{p}.serena.languages: лише {', '.join(SERENA_LANGS)}")
    vol = s.get("volume")
    if vol is not None and (not isinstance(vol, str) or not _VOL.match(vol)):
        raise ValueError(f"{p}.serena.volume: ім'я тому docker (малі літери, цифри, _ . -)")
    serena = {"mirror": mirror, "languages": langs, "ignored_paths": _globs("ignored_paths") or (),
              "mirror_excludes": _globs("mirror_excludes") or (), "volume": vol}
    return Project(pid, str(c.get("title") or pid), repo, branch, svcs, rr, cr, xs, docs, wt, c, test_side, serena)


def parse(data) -> tuple[dict[str, Project], str | None]:
    if not isinstance(data, dict):
        raise ValueError("codeintel-projects.yaml: очікується словник version + default + projects")
    if data.get("version") != 1:
        raise ValueError(f"version: підтримується 1, маємо {data.get('version')!r}")
    unknown = set(data) - {"version", "default", "projects"}
    if unknown:
        raise ValueError(f"невідомі поля верхнього рівня {sorted(unknown)}")
    raw = data.get("projects")
    if not isinstance(raw, dict) or not raw:
        raise ValueError("projects: потрібен словник з принаймні одним проєктом")
    projects = {pid: _project(pid, c) for pid, c in raw.items()}
    seen: dict[str, str] = {}
    for pr in projects.values():  # one checkout = one project: two names over one graph would mix freshness
        if pr.repo_path in seen:
            raise ValueError(f"projects.{pr.name}.repo_path: уже належить проєкту {seen[pr.repo_path]}")
        seen[pr.repo_path] = pr.name
    default = data.get("default")   # optional; absent -> None: a call without `project` is an error (no implicit project)
    if default is not None and default not in projects:
        raise ValueError(f"default: проєкту {default!r} немає серед {sorted(projects)}")
    mirror_roots(projects)          # projects under one parent directory must agree on its Serena volume
    return projects, default


def _volume_name(root: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", posixpath.basename(root).lower()).strip("-") or "root"
    return f"codeintel-serena-src-{slug[:32]}"


def mirror_roots(projects: dict[str, Project]) -> list[dict]:
    """Serena mirror roots: one per parent directory of the projects' checkouts (registry order). Each root is
    mounted read-only into the sync container and mirrored into its own volume, which Serena sees under the
    same absolute path. Projects sharing a parent share the root; their volume settings must agree."""
    roots: dict[str, dict] = {}
    for p in projects.values():
        r = roots.setdefault(p.mirror_root, {"root": p.mirror_root, "volume": None, "keep": [], "excludes": [],
                                             "projects": []})
        vol = p.serena.get("volume")
        if vol:
            if r["volume"] and r["volume"] != vol:
                raise ValueError(f"projects.{p.name}.serena.volume: тека {p.mirror_root} уже має том {r['volume']}")
            r["volume"] = vol
        r["keep"] += [m for m in p.serena["mirror"] if m not in r["keep"]]
        r["excludes"] += [m for m in p.serena["mirror_excludes"] if m not in r["excludes"]]
        r["projects"].append(p.name)
    out = []
    for i, r in enumerate(roots.values()):
        r["volume"] = r["volume"] or _volume_name(r["root"])
        r["index"] = i
        out.append(r)
    if len({r["volume"] for r in out}) != len(out):
        raise ValueError(f"serena: два корені дзеркала з одним томом: {[r['volume'] for r in out]}")
    return out


def serena_override(projects: dict[str, Project], external: bool = False) -> str:
    """Compose override for codeintel-serena: per root, the mirror volume mounted read-only at the root's absolute
    path in Serena; in the sync container the host root read-only at /src/<i> and the volume at /mirror/<i>;
    SYNC_ROOTS=<n> and SYNC_ROOT_<i>_KEEP / _EXCLUDES for sync.sh. external=True declares every mirror volume
    `external: true` (the single compose project reuses volumes another project created; up.sh creates missing ones)."""
    roots = mirror_roots(projects)
    serena_vols, sync_vols, env, vols = [], [], {"SYNC_ROOTS": str(len(roots))}, {}
    for r in roots:
        i = r["index"]
        serena_vols.append({"type": "volume", "source": r["volume"], "target": r["root"], "read_only": True})
        sync_vols += [{"type": "bind", "source": r["root"], "target": f"/src/{i}", "read_only": True,
                       "bind": {"create_host_path": False}},
                      {"type": "volume", "source": r["volume"], "target": f"/mirror/{i}"}]
        env[f"SYNC_ROOT_{i}_KEEP"] = " ".join(r["keep"])
        env[f"SYNC_ROOT_{i}_EXCLUDES"] = " ".join(r["excludes"])
        vols[r["volume"]] = {"name": r["volume"], "external": True} if external else {"name": r["volume"]}
    doc = {"services": {"codeintel-serena": {"volumes": serena_vols},
                        "codeintel-serena-sync": {"volumes": sync_vols, "environment": env}},
           "volumes": vols}
    return "# generated by services/serena/up.sh from codeintel-projects.yaml - do not edit\n" + \
        json.dumps(doc, indent=2) + "\n"


def serena_seed(projects: dict[str, Project]) -> list[str]:
    """Lines for seed-projects.sh: root<TAB>pattern<TAB>languages(,)<TAB>ignored(,). A project's mirrored
    patterns get its languages; each root itself gets one line with an empty pattern (no language servers)."""
    out = []
    for r in mirror_roots(projects):
        for name in r["projects"]:
            p = projects[name]
            for m in p.serena["mirror"]:
                out.append("\t".join([r["root"], m, ",".join(p.serena["languages"]),
                                      ",".join(p.serena["ignored_paths"])]))
        out.append("\t".join([r["root"], "", "", ""]))
    return out


def load(path: str) -> tuple[dict[str, Project], str | None]:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except FileNotFoundError:
        raise ValueError(f"немає реєстру проєктів {path}") from None
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: не YAML: {e}") from None
    return parse(data)


def resolve(projects: dict[str, Project], default: str | None, name: str | None) -> Project:
    """The project named `name`. Without a name: the registry `default` if it sets one, else ValueError listing
    the registered projects (the registry normally has no default). Unknown -> ValueError."""
    key = name or default
    if not key:
        raise ValueError(f"project is required; registered: {', '.join(sorted(projects))} "
                         "(codeintel-projects.yaml in the private overlay)")
    if key not in projects:
        raise ValueError(f"unknown project {key!r}; registered: {', '.join(sorted(projects))} "
                         "(codeintel-projects.yaml in the private overlay)")
    return projects[key]


def which(projects: dict[str, Project], path: str) -> Project:
    """The project whose tree contains `path`: the main checkout (`repo_path`) or, when the project sets
    serena.worktrees, a sibling work tree of it (`<parent of repo_path>/<pattern>`). Pure string logic
    (the path is not resolved against a file system), so it runs in the registry container.
    Checkouts win over work-tree patterns; no match or an ambiguous match -> ValueError."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError(f"which: потрібен абсолютний шлях, маємо {path!r}")
    p = "/" + posixpath.normpath(path).lstrip("/")   # normpath keeps a leading double slash

    def under(root: str) -> bool:
        return p == root or p.startswith(root.rstrip("/") + "/")

    hits = [pr for pr in projects.values() if under(pr.repo_path)]
    if not hits:
        for pr in projects.values():
            if not pr.serena_worktrees:
                continue
            parent = posixpath.dirname(pr.repo_path).rstrip("/")
            if p.startswith(parent + "/") and fnmatch.fnmatchcase(p[len(parent) + 1:].split("/")[0],
                                                                  pr.serena_worktrees):
                hits.append(pr)
    if len(hits) > 1:
        raise ValueError(f"which: {path!r} підходить кільком проєктам: {', '.join(h.name for h in hits)}")
    if not hits:
        raise ValueError(f"which: {path!r} не належить жодному проєкту реєстру ({', '.join(sorted(projects))})")
    return hits[0]


def digest(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def compose_override(projects: dict[str, Project], registry_sha: str) -> str:
    """Per-project mounts of the repo .git (refs only are read) + the registry digest, so `compose up`
    recreates the server when the registry changes (a file bind mount keeps the old inode otherwise)."""
    vols = [{"type": "bind", "source": f"{p.repo_path}/.git", "target": f"/codeintel/repos/{p.name}/git",
             "read_only": True, "bind": {"create_host_path": False}} for p in projects.values()]
    doc = {"services": {"codeintel-graph": {
        "environment": {"CGC_PROJECTS_SHA": registry_sha},
        "volumes": vols}}}
    return "# generated by services/graph/up.sh from codeintel-projects.yaml - do not edit\n" + \
        json.dumps(doc, indent=2) + "\n"


def _main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    path, cmd, args = argv[1], argv[2], argv[3:]
    try:
        projects, default = load(path)
        if cmd == "check":
            for p in projects.values():
                print(f"{p.name}{' (default)' if p.name == default else ''}: {p.repo_path} @ {p.branch}; "
                      f"graph {','.join(s.name for s in p.services)}; "
                      f"docs {p.docs.library if p.docs else '-'}")
        elif cmd == "names":
            print("\n".join(projects))
        elif cmd == "default":
            if default is None:
                raise ValueError("у реєстрі немає типового проєкту: `project` потрібен у кожному виклику")
            print(default)
        elif cmd == "env":
            p = resolve(projects, default, args[0] if args else None)
            svcs = " ".join(f"{s.name}:{s.indexer}:{s.memory}:{s.requirements}:{s.python}" for s in p.services)
            for k, v in (("P_NAME", p.name), ("P_REPO", p.repo_path), ("P_BRANCH", p.branch), ("P_SERVICES", svcs),
                         ("P_RUNTIME_READERS", p.runtime_readers or ""), ("P_CLEANUP", p.cleanup_registry or ""),
                         ("P_LAYOUT", json.dumps(p.layout(), sort_keys=True))):
                print(f"{k}={shlex.quote(v)}")
        elif cmd == "services":
            print("\n".join(s.name for s in resolve(projects, default, args[0] if args else None).services))
        elif cmd == "which":
            if len(args) != 1:
                raise ValueError("which: потрібен один абсолютний шлях")
            print(which(projects, args[0]).name)
        elif cmd == "watch":
            for p in projects.values():
                print(f"{p.name}\t{p.repo_path}\t{p.branch}")
        elif cmd == "docs":
            for p in projects.values():
                if p.docs:
                    d = p.docs
                    print("\t".join([p.name, p.repo_path, p.branch, d.library, ",".join(d.paths), d.options,
                                     ",".join(d.libraries)]))
        elif cmd == "compose-override":
            sys.stdout.write(compose_override(projects, digest(path)))
        elif cmd == "layout":
            print(json.dumps(resolve(projects, default, args[0] if args else None).layout(), sort_keys=True))
        elif cmd == "serena-override":
            if args not in ([], ["--external"]):
                raise ValueError(f"serena-override: unknown arguments {args} (only --external)")
            sys.stdout.write(serena_override(projects, external=args == ["--external"]))
        elif cmd == "serena-seed":
            print("\n".join(serena_seed(projects)))
        else:
            print(f"unknown command {cmd!r}", file=sys.stderr)
            return 2
    except ValueError as e:
        print(f"codeintel-projects: ПОМИЛКА: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
