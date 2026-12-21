#!/usr/bin/env python3
"""What is pinned in the core vs what is released now — read only, never upgrades anything.

    bin/check-updates.sh [--json] [--only pypi,npm,go,image,spec]

Pins are collected from the tree (nothing is listed by hand, so a new pin is checked the day it is written):
  pypi   name==X in every requirements.in (services/*/server, guards/py) and the Serena lock's serena-agent and mcp
  npm    @scope/name@X in Dockerfiles (npm install) and exact versions in guards/ts/package.json
  go     `go install <module>@vX` in Dockerfiles
  image  every image reference with a digest, plus FROM/image:/*_IMG=/*_IMAGE= references, in Dockerfiles, compose
         files, shell scripts and codeintel.mk (our own codeintel-* images and test fixtures are skipped)
  spec   the newest dated MCP specification revision (schema/<YYYY-MM-DD> of the spec repository)
Latest = the newest release without a pre-release mark (rc, beta, alpha, dev, next, canary, a/b suffixes). Images are
compared with tags of the same shape (same suffix: 3.12.16-slim-trixie vs X.Y.Z-slim-trixie); «line» is the newest
tag of the same major.minor. «age» = days since the latest was released (where the registry says): the core holds new
releases 14 days before pinning them (a younger one is an exception with its reason written next to the pin).
Sources: pypi.org JSON API, registry.npmjs.org, proxy.golang.org, Docker Hub, ghcr.io and mcr.microsoft.com
registries (anonymous), api.github.com (unauthenticated: 60 requests/hour, one used).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

UA = "codeintel-check-updates"
PRE = re.compile(r"(?:^|[.\-_+])(rc|beta|alpha|dev|next|canary|pre|preview|snapshot|nightly)|\d(a|b|rc)\d", re.I)
NUM = re.compile(r"^v?(\d+(?:\.\d+)*)(.*)$")
SKIP_DIRS = {".git", ".cache", "node_modules", "testdata", "fixture", "fixtures", "examples"}
IMAGE_FILES = re.compile(r"(^Dockerfile.*|.*\.(ya?ml|sh|mk))$")
DIGEST_REF = re.compile(r"((?:[a-z0-9-]+(?:\.[a-z0-9-]+)+/)?(?:[a-z0-9._-]+/)*[a-z0-9._-]+):([A-Za-z0-9][A-Za-z0-9._-]*)"
                        r"@sha256:[0-9a-f]{64}")
CONTEXT_REF = re.compile(r"(?:^\s*FROM\s+|\bimage:\s*|\b[A-Z_]*(?:IMG|IMAGE|BASE)[A-Z_]*\s*:?=\s*\"?(?:\$\{[A-Z_]+:-)?)"
                         r"((?:[a-z0-9-]+(?:\.[a-z0-9-]+)+/)?(?:[a-z0-9._-]+/)*[a-z0-9._-]+):([A-Za-z0-9][A-Za-z0-9._-]*)")
PIP_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;#\\]+)")
NPM_PIN = re.compile(r"(@[a-z0-9-]+/[a-z0-9._-]+|[a-z0-9][a-z0-9._-]*)@(\d+\.\d+\.\d+)\b")
GO_PIN = re.compile(r"go install\s+([a-z0-9.-]+\.[a-z]+/[^\s@]+)@(v[0-9][^\s]*)")
SPEC_REPO = "modelcontextprotocol/modelcontextprotocol"


@dataclass
class Pin:
    kind: str
    name: str
    version: str
    sources: list[str] = field(default_factory=list)


@dataclass
class Row:
    kind: str
    name: str
    pinned: str
    latest: str | None = None
    line: str | None = None       # the newest of the same major.minor (images only)
    behind: str = "?"
    age_days: int | None = None
    error: str | None = None
    sources: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ versions

def parse(v: str) -> tuple[tuple[int, ...], str] | None:
    """(numbers, suffix) of a version or tag: '3.12.16-slim-trixie' -> ((3, 12, 16), '-slim-trixie')."""
    m = NUM.match(v.strip())
    if not m:
        return None
    return tuple(int(x) for x in m.group(1).split(".")), m.group(2)


def is_pre(v: str) -> bool:
    """A pre-release: a mark (rc, beta, alpha, dev, next, canary, preview…) or PEP 440 a/b/rc right after a number."""
    return bool(PRE.search(v.lower()))


def newest(candidates: list[str], like: str | None = None, same_line: bool = False) -> str | None:
    """The newest stable version among `candidates`; with `like`, only tags of the same shape (suffix, number of
    components) — and with `same_line`, only the same major.minor."""
    ref = parse(like) if like else None
    best: tuple[tuple[int, ...], str] | None = None
    for c in candidates:
        p = parse(c)
        if p is None or is_pre(c):
            continue
        if ref is not None:
            if p[1] != ref[1] or len(p[0]) != len(ref[0]):
                continue
            if same_line and p[0][:2] != ref[0][:2]:
                continue
        if best is None or p[0] > best[0]:
            best = (p[0], c)
    return best[1] if best else None


def behind(pinned: str, latest: str | None) -> str:
    """'current', '2 major', '1 minor', '3 patch' (the first component that differs), 'newer' or '?'."""
    a, b = parse(pinned), parse(latest) if latest else None
    if a is None or b is None:
        return "?"
    x, y = list(a[0]), list(b[0])
    n = max(len(x), len(y))
    x += [0] * (n - len(x))
    y += [0] * (n - len(y))
    if x == y:
        return "current"
    if x > y:
        return "newer"
    for i, (p, q) in enumerate(zip(x, y)):
        if p != q:
            return f"{q - p} {('major', 'minor', 'patch')[i] if i < 3 else 'micro'}"
    return "?"


def age(when: str | None, now: datetime) -> int | None:
    if not when:
        return None
    try:
        t = datetime.fromisoformat(when.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return max(0, (now - t).days)


# ------------------------------------------------------------------ pins of the tree

def _walk(root: str):
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith(".") and x != "tests")
        for f in sorted(files):
            yield os.path.join(d, f)


def collect(root: str) -> list[Pin]:
    pins: dict[tuple[str, str, str], Pin] = {}

    def add(kind: str, name: str, version: str, where: str) -> None:
        key = (kind, name.lower() if kind == "pypi" else name, version)
        p = pins.setdefault(key, Pin(kind, name, version))
        if where not in p.sources:
            p.sources.append(where)

    for path in _walk(root):
        rel = os.path.relpath(path, root)
        base = os.path.basename(path)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except (UnicodeDecodeError, OSError):
            continue
        if base == "requirements.in":
            for n, line in enumerate(text.splitlines(), 1):
                m = PIP_PIN.match(line.strip())
                if m:
                    add("pypi", m.group(1), m.group(2), f"{rel}:{n}")
        if rel == os.path.join("services", "serena", "requirements-lock.txt"):
            for n, line in enumerate(text.splitlines(), 1):
                m = PIP_PIN.match(line.strip())
                if m and m.group(1).lower() in ("serena-agent", "mcp"):
                    add("pypi", m.group(1), m.group(2), f"{rel}:{n}")
        if base == "package.json" and rel.startswith("guards"):
            doc = json.loads(text)
            for section in ("dependencies", "devDependencies"):
                for name, ver in (doc.get(section) or {}).items():
                    if re.fullmatch(r"\d+\.\d+\.\d+", ver):
                        add("npm", name, ver, rel)
        if not IMAGE_FILES.match(base):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if base.startswith("Dockerfile") and "npm install" in text:
                for m in NPM_PIN.finditer(line):
                    if m.group(1).startswith("@"):
                        add("npm", m.group(1), m.group(2), f"{rel}:{n}")
            for m in GO_PIN.finditer(line):
                add("go", m.group(1), m.group(2), f"{rel}:{n}")
            for m in list(DIGEST_REF.finditer(line)) + list(CONTEXT_REF.finditer(line)):
                name, tag = m.group(1), m.group(2)
                if name.startswith("codeintel-") or "$" in name or name in ("scratch",):
                    continue
                add("image", name, tag, f"{rel}:{n}")
    return sorted(pins.values(), key=lambda p: (p.kind, p.name.lower(), p.version))


# ------------------------------------------------------------------ registries

Fetch = Callable[[str, dict[str, str] | None], tuple[Any, dict[str, str]]]


def http_fetch(url: str, headers: dict[str, str] | None = None) -> tuple[Any, dict[str, str]]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        return (json.loads(body) if body else None), {k.lower(): v for k, v in r.headers.items()}


def latest_pypi(name: str, fetch: Fetch) -> tuple[str | None, str | None]:
    doc, _ = fetch(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json", None)
    rel = {v: files for v, files in doc["releases"].items() if files and not all(f.get("yanked") for f in files)}
    v = newest(list(rel))
    return v, (rel[v][0].get("upload_time_iso_8601") or rel[v][0].get("upload_time")) if v else None


def latest_npm(name: str, fetch: Fetch) -> tuple[str | None, str | None]:
    doc, _ = fetch(f"https://registry.npmjs.org/{name.replace('/', '%2F')}", None)
    v = newest([x for x, meta in doc["versions"].items() if not meta.get("deprecated")])
    return v, (doc.get("time") or {}).get(v)


def latest_go(module: str, fetch: Fetch) -> tuple[str | None, str | None]:
    path = module
    while path.count("/") >= 2:  # `<module>/cmd/<tool>`: the module is a prefix of the install path
        try:
            doc, _ = fetch(f"https://proxy.golang.org/{path.lower()}/@latest", None)
            return doc.get("Version"), doc.get("Time")
        except urllib.error.HTTPError:
            path = path.rsplit("/", 1)[0]
    raise LookupError(f"no module found for {module}")


def _registry_tags(registry: str, repo: str, fetch: Fetch) -> list[str]:
    headers: dict[str, str] | None = None
    if registry == "ghcr.io":
        tok, _ = fetch(f"https://ghcr.io/token?scope=repository:{repo}:pull", None)
        headers = {"Authorization": f"Bearer {tok['token']}"}
    tags: list[str] = []
    url: str | None = f"https://{registry}/v2/{repo}/tags/list?n=1000"
    seen: set[str] = set()
    while url and url not in seen and len(seen) < 50:  # a registry that repeats its `next` link cannot loop us forever
        seen.add(url)
        doc, hdr = fetch(url, headers)
        tags += doc.get("tags") or []
        link = hdr.get("link", "")
        m = re.search(r"<([^>]+)>;\s*rel=\"next\"", link)
        url = (f"https://{registry}{m.group(1)}" if m.group(1).startswith("/") else m.group(1)) if m else None
    return tags


def _hub_tags(repo: str, suffix: str, fetch: Fetch) -> tuple[list[str], dict[str, str]]:
    if "/" not in repo:
        repo = f"library/{repo}"
    q = f"&name={urllib.parse.quote(suffix)}" if suffix else ""
    url: str | None = f"https://hub.docker.com/v2/repositories/{repo}/tags?page_size=100&ordering=last_updated{q}"
    tags, when, pages = [], {}, 0
    while url and pages < 10:
        doc, _ = fetch(url, None)
        for t in doc.get("results") or []:
            tags.append(t["name"])
            when[t["name"]] = t.get("tag_last_pushed") or t.get("last_updated")
        url, pages = doc.get("next"), pages + 1
    return tags, when


def latest_image(name: str, tag: str, fetch: Fetch) -> tuple[str | None, str | None, str | None]:
    """(latest of the same shape, latest of the same major.minor, when the latest was pushed)."""
    first = name.split("/", 1)[0]
    p = parse(tag)
    suffix = p[1] if p else ""
    if "." in first:
        tags, when = _registry_tags(first, name.split("/", 1)[1], fetch), {}
    else:
        tags, when = _hub_tags(name, suffix, fetch)
    return newest(tags, like=tag), newest(tags, like=tag, same_line=True), when.get(newest(tags, like=tag) or "")


def latest_spec(fetch: Fetch) -> tuple[str | None, str | None]:
    doc, _ = fetch(f"https://api.github.com/repos/{SPEC_REPO}/contents/schema", None)
    dated = sorted(e["name"] for e in doc if e.get("type") == "dir" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", e["name"]))
    return (dated[-1], dated[-1]) if dated else (None, None)


# ------------------------------------------------------------------ the check

def check(pins: list[Pin], fetch: Fetch = http_fetch, now: datetime | None = None, spec: bool = True,
          workers: int = 8) -> list[Row]:
    now = now or datetime.now(timezone.utc)

    def one(p: Pin) -> Row:
        r = Row(p.kind, p.name, p.version, sources=p.sources)
        try:
            if p.kind == "pypi":
                r.latest, when = latest_pypi(p.name, fetch)
            elif p.kind == "npm":
                r.latest, when = latest_npm(p.name, fetch)
            elif p.kind == "go":
                r.latest, when = latest_go(p.name, fetch)
            else:
                r.latest, r.line, when = latest_image(p.name, p.version, fetch)
            r.behind = behind(p.version, r.latest)
            r.age_days = age(when, now)
        except Exception as exc:  # one registry down never hides the other rows
            r.error = f"{type(exc).__name__}: {str(exc)[:120]}"
        return r

    with ThreadPoolExecutor(max_workers=workers) as ex:
        rows = list(ex.map(one, pins))
    if spec:
        r = Row("spec", "MCP specification", "-", sources=[f"github.com/{SPEC_REPO}/schema"])
        try:
            r.latest, when = latest_spec(fetch)
            r.behind = "-"
            r.age_days = age(when, now)
        except Exception as exc:
            r.error = f"{type(exc).__name__}: {str(exc)[:120]}"
        rows.append(r)
    return rows


def render(rows: list[Row]) -> str:
    head = ("kind", "name", "pinned", "latest", "behind", "age", "line (images)", "where")
    data = [(r.kind, r.name, r.pinned, r.latest or ("ERROR " + (r.error or "?")), r.behind if not r.error else "?",
             "" if r.age_days is None else f"{r.age_days}d", r.line if r.kind == "image" and r.line != r.latest else "",
             r.sources[0] + (f" (+{len(r.sources) - 1})" if len(r.sources) > 1 else "")) for r in rows]
    width = [max(len(str(x)) for x in col) for col in zip(head, *data)]
    out = ["  ".join(str(x).ljust(w) for x, w in zip(head, width)).rstrip()]
    out += ["  ".join(str(x).ljust(w) for x, w in zip(row, width)).rstrip() for row in data]
    stale = sum(1 for r in rows if r.behind not in ("current", "-", "?", "newer") and not r.error)
    errors = sum(1 for r in rows if r.error)
    out.append(f"\n{len(rows)} checked: {stale} behind, {errors} not answered. Read only: nothing was changed; an "
               "upgrade is a deliberate change of its own (pin, lock, tests).")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--json", action="store_true", help="rows as JSON instead of a table")
    ap.add_argument("--only", default="", help="comma-separated kinds: pypi,npm,go,image,spec")
    a = ap.parse_args(argv)
    kinds = {k for k in a.only.split(",") if k}
    pins = [p for p in collect(a.root) if not kinds or p.kind in kinds]
    rows = check(pins, spec=not kinds or "spec" in kinds)
    print(json.dumps([asdict(r) for r in rows], indent=1) if a.json else render(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
