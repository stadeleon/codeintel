"""Collect a ``TreeFacts`` snapshot (the JSON the discovery domain tests read) from a commit of a real repository.

Read-only: ``git ls-tree``, ``git cat-file``, ``git grep -l``, ``git log --format=%aE`` (only the NUMBER of distinct
authors is kept).  Nothing is checked out, nothing is written to the repository, no file content is stored: only paths,
dependency names with versions, the names of files that match a content marker and per-file counts of closed-world lines.

Run in the service image (no python on the host), the repository's ``.git`` mounted read-only:

    docker run --rm --network none -v <server dir>:/opt/rules:ro -v <repo>/.git:/g:ro -v <out dir>:/out \
        -e PYTHONPATH=/opt/rules --entrypoint python codeintel-rules:0.2.0 \
        /opt/rules/tests/testdata/discovery/collect_snapshot.py /g <sha> /out/<name>.json <branch> <registry blocks> <overlay>

The snapshot is the contract of ``TreeFacts.from_json`` (see tests/discovery_support.py).  The dependency list keeps only
the packages a marker or the stack vocabulary names, so the file stays small.
"""
from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

from domain.globs import glob_match

HERE = Path(__file__).resolve().parent
# dev-rules 363c36b: the catalogue fixture whose markers and ``ext.discovery`` block drive the collection
EXT = yaml.safe_load((HERE.parent / "catalogue" / "363c36b" / "rules" / "index.yaml").read_text(encoding="utf-8"))["ext"]
SECRET_PATHSPEC = [":(exclude).env*", ":(exclude)secrets.env", ":(exclude)deploy/**", ":(exclude)*.pem", ":(exclude)*.key",
                   ":(exclude)_data/**", ":(exclude).claude/**"]
EXT_LANGUAGES = {".py": "python", ".ts": "typescript", ".tsx": "typescript", ".js": "javascript", ".jsx": "javascript",
                 ".go": "go", ".rs": "rust", ".java": "java"}
KEEP = {"react", "vue", "svelte", "next", "@angular/core", "i18next", "react-intl", "next-intl", "@formatjs/intl", "fastapi",
        "django", "flask", "starlette", "aiohttp", "express", "fastify", "@nestjs/core", "onnxruntime", "torch", "tensorflow",
        "transformers", "funasr", "onnxruntime-web", "@mediapipe/tasks-vision", "@huggingface/transformers", "sqlalchemy",
        "alembic", "asyncpg", "psycopg", "pymysql", "redis", "boto3", "pg", "mysql2", "ioredis", "prisma",
        "github.com/go-sql-driver/mysql", "github.com/jackc/pgx/v5", "github.com/redis/go-redis/v9", "vite", "pydantic",
        "playwright", "github.com/coder/websocket", "github.com/coder/websocket", "nhooyr.io/websocket"}


def git(gdir: str, *args: str) -> bytes:
    return subprocess.run(["git", "-c", "safe.directory=*", f"--git-dir={gdir}", *args], capture_output=True, check=True,
                          env={"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}).stdout


def content_markers(node):
    if isinstance(node, dict):
        if "content" in node and "in" in node:
            yield node
        for v in node.values():
            yield from content_markers(v)
    elif isinstance(node, list):
        for v in node:
            yield from content_markers(v)


def line_of(text: str, needle: str) -> int:
    for i, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return i
    return 0


def deps_of(gdir: str, sha: str, path: str) -> list[dict]:
    text = git(gdir, "cat-file", "blob", f"{sha}:{path}").decode("utf-8", "replace")
    base = path.rsplit("/", 1)[-1]
    out: list[dict] = []
    if base == "uv.lock":
        for pkg in tomllib.loads(text).get("package", []):
            out.append({"name": pkg["name"], "version": pkg.get("version"), "exact": True, "ecosystem": "pypi",
                        "source": f"{path}:{line_of(text, 'name = ' + chr(34) + pkg['name'] + chr(34))}"})
    elif base.startswith("requirements") and "lock" in base:
        for i, line in enumerate(text.splitlines(), 1):
            m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;\\]+)", line)
            if m:
                out.append({"name": m.group(1).lower(), "version": m.group(2), "exact": True, "ecosystem": "pypi",
                            "source": f"{path}:{i}"})
    elif base == "package-lock.json":
        for key, val in json.loads(text).get("packages", {}).items():
            if key.startswith("node_modules/") and key.count("node_modules/") == 1:
                name = key[len("node_modules/"):]
                out.append({"name": name, "version": val.get("version"), "exact": True, "ecosystem": "npm",
                            "source": f"{path}:{line_of(text, chr(34) + key + chr(34))}"})
    elif base == "package.json":
        data = json.loads(text)
        for sect in ("dependencies", "devDependencies"):
            for name, ver in data.get(sect, {}).items():
                out.append({"name": name, "version": ver, "exact": bool(re.fullmatch(r"\d+(\.\d+)*", ver)), "ecosystem": "npm",
                            "source": f"{path} (діапазон, без lock-файла)" if not re.fullmatch(r"\d+(\.\d+)*", ver) else f"{path}:{line_of(text, chr(34) + name + chr(34))}"})
    elif base == "go.mod":
        for i, line in enumerate(text.splitlines(), 1):
            m = re.match(r"^\s*(?:require\s+)?([\w.\-]+\.[\w.\-]+/[\w.\-/]+)\s+(v[\w.\-+]+)", line)
            if m:
                out.append({"name": m.group(1), "version": m.group(2), "exact": True, "ecosystem": "go", "source": f"{path}:{i}"})
    return [d for d in out if d["name"] in KEEP]


def main() -> None:
    gdir, sha, out_path, branch, registry, overlay = sys.argv[1:7]
    paths = sorted(p for p in git(gdir, "ls-tree", "-r", "-z", "--name-only", sha).decode().split("\0") if p)
    d = EXT["discovery"]
    manifests = {}
    for p in paths:
        base = p.rsplit("/", 1)[-1]
        if base in ("uv.lock", "package-lock.json", "package.json", "go.mod") or (base.startswith("requirements") and "lock" in base):
            manifests[p] = deps_of(gdir, sha, p)
    deps: dict[str, list[dict]] = {}
    # a lock file wins over a manifest range in the same directory (package.json range is used only when no lock file exists)
    for p, items in manifests.items():
        root = p.rsplit("/", 1)[0] if "/" in p else "."
        base = p.rsplit("/", 1)[-1]
        lock_here = any(q.rsplit("/", 1)[0 if "/" in q else 0] == root and q.endswith("package-lock.json") for q in manifests) if base == "package.json" else False
        if base == "package.json" and lock_here:
            continue
        deps.setdefault(root, []).extend(items)
    grep = []
    seen = set()
    for m in list(content_markers(EXT)):
        key = (m["content"], tuple(m["in"]))
        if key in seen:
            continue
        seen.add(key)
        spec = [f":(glob){g}" for g in m["in"]] + SECRET_PATHSPEC
        r = subprocess.run(["git", "-c", "safe.directory=*", f"--git-dir={gdir}", "grep", "-l", "-E", "-I", "-e", m["content"], sha, "--", *spec],
                           capture_output=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        files = sorted(line.split(":", 1)[1] for line in r.stdout.decode().splitlines())
        grep.append({"regex": m["content"], "in": list(m["in"]), "files": files})
    cw_re = re.compile(d["checks"][0]["closed_world"]["content"])
    closed = {}
    for p in paths:
        if any(glob_match(g, p) for g in d["checks"][0]["markers"]) and not p.startswith(".claude/"):
            body = git(gdir, "cat-file", "blob", f"{sha}:{p}").decode("utf-8", "replace")
            closed[p] = sum(1 for line in body.splitlines() if cw_re.search(line))
    mm = git(gdir, "-c", f"mailmap.blob={sha}:.mailmap", "log", "-n", "200", "--format=%aE", sha).decode().split()
    snap = {"commit": sha, "branch": branch, "paths": paths, "deps": {k: sorted(v, key=lambda x: (x["ecosystem"], x["name"])) for k, v in sorted(deps.items())},
            "grep": grep, "closed_world": closed, "authors": [{"commits": 200, "distinct": len(set(mm))}],
            "registry": sorted(registry.split(",")), "overlay": sorted(x for x in overlay.split(",") if x),
            "ext_languages": EXT_LANGUAGES,
            "frameworks": {e: sorted({d["name"] for v in deps.values() for d in v if d["ecosystem"] == e}) for e in ("go", "npm", "pypi")}}
    Path(out_path).write_text(json.dumps(snap, indent=0, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    print(len(paths), "paths;", sum(len(g["files"]) for g in grep), "grep hits;", len(closed), "closed-world files;", {k: len(v) for k, v in deps.items()})


if __name__ == "__main__":
    main()
