"""Parsers of manifests and lock files for the stack of a commit (DESIGN 13.6).

``parse(format, path, data)`` returns ``(packages, note)``. A package carries its exact version and its source
``file:line`` (a lock file) or a range and ``file (діапазон, без lock-файла)`` (a manifest). A broken or unknown file gives
``[]`` and a note; discovery never fails on one. The ``root`` of a package is filled by the caller.
"""
from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable
from typing import Any

from domain.discovery.facts import PkgDep

RANGE_NOTE = "діапазон, без lock-файла"
_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(==|>=|<=|~=|!=|>|<|===)?\s*([^\s;,#\\]*)")
_GO_REQ = re.compile(r"^\s*(?:require\s+)?([\w.\-~]+\.[\w.\-~]+(?:/[\w.\-~]+)+)\s+(v[\w.\-+]+)")
_EXACT = re.compile(r"^\d+(\.\d+)*([-+][0-9A-Za-z.+-]+)?$")  # a bare version; "16.4.*", "^1.2" and ">=1" are ranges


def _line_index(text: str) -> Callable[[str], int]:
    """A function finding the first line (1-based) that holds a needle (or is exactly it); 0 when there is none."""
    lines = text.splitlines()

    def find(needle: str, exact: bool = False) -> int:
        for i, line in enumerate(lines):
            if (line.strip() == needle) if exact else (needle in line):
                return i + 1
        return 0
    return find


def _dep(ecosystem: str, name: str, version: str, exact: bool, source: str) -> PkgDep:
    return PkgDep(root="", ecosystem=ecosystem, name=name, version=version, exact=exact, source=source)


def _uv_lock(path: str, text: str) -> list[PkgDep]:
    find = _line_index(text)
    out = []
    for pkg in tomllib.loads(text).get("package", []):
        name, version = pkg.get("name"), pkg.get("version")
        if isinstance(name, str) and isinstance(version, str):
            line = find("name = " + json.dumps(name), exact=True)
            out.append(_dep("pypi", name, version, True, f"{path}:{line}"))
    return out


def _requirements(path: str, text: str) -> list[PkgDep]:
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith(("#", "-")):
            continue
        m = _REQ.match(line)
        if m and m.group(2):
            exact = m.group(2) in ("==", "===")
            out.append(_dep("pypi", m.group(1), m.group(3), exact, f"{path}:{i}" if exact else f"{path} ({RANGE_NOTE})"))
    return out


def _npm_lock(path: str, text: str) -> list[PkgDep]:
    """lockfileVersion 2 and 3 list ``packages`` (a top-level entry is ``node_modules/<name>``); version 1 has a
    ``dependencies`` tree whose first level is read."""
    find = _line_index(text)
    data = json.loads(text)
    out = []
    for key, val in (data.get("packages") or {}).items():
        if key.startswith("node_modules/") and key.count("node_modules/") == 1 and isinstance(val, dict):
            version = val.get("version")
            if isinstance(version, str):
                out.append(_dep("npm", key[len("node_modules/"):], version, True, f"{path}:{find(json.dumps(key))}"))
    if not data.get("packages"):
        for name, val in (data.get("dependencies") or {}).items():
            if isinstance(val, dict) and isinstance(val.get("version"), str):
                out.append(_dep("npm", name, val["version"], True, f"{path}:{find(json.dumps(name))}"))
    return out


def _package_json(path: str, text: str) -> list[PkgDep]:
    data: Any = json.loads(text)
    find = _line_index(text)
    out = []
    for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        for name, version in (data.get(section) or {}).items():
            if isinstance(version, str):
                exact = bool(_EXACT.match(version))
                out.append(_dep("npm", name, version, exact,
                                f"{path}:{find(json.dumps(name))}" if exact else f"{path} ({RANGE_NOTE})"))
    return out


def _go_mod(path: str, text: str) -> list[PkgDep]:
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("module", "go ", "toolchain", "replace", "exclude", "//")):
            continue
        m = _GO_REQ.match(line)
        if m:
            out.append(_dep("go", m.group(1), m.group(2), True, f"{path}:{i}"))
    return out


def _pyproject(path: str, text: str) -> list[PkgDep]:
    data = tomllib.loads(text)
    out = []
    specs = list((data.get("project") or {}).get("dependencies") or [])
    for group in ((data.get("project") or {}).get("optional-dependencies") or {}).values():
        specs += list(group)
    for spec in specs:
        m = _REQ.match(str(spec))
        if m and m.group(2):
            exact = m.group(2) in ("==", "===")
            out.append(_dep("pypi", m.group(1), m.group(3), exact, f"{path}" if exact else f"{path} ({RANGE_NOTE})"))
        elif m:
            out.append(_dep("pypi", m.group(1), "", False, f"{path} ({RANGE_NOTE})"))
    return out


_PARSERS: dict[str, Callable[[str, str], list[PkgDep]]] = {
    "uv-lock": _uv_lock, "requirements": _requirements, "npm-lock": _npm_lock, "package-json": _package_json,
    "go-mod": _go_mod, "pyproject": _pyproject}
FORMATS = tuple(_PARSERS)


def parse(fmt: str, path: str, data: bytes) -> tuple[list[PkgDep], str | None]:
    parser = _PARSERS.get(fmt)
    if parser is None:
        return [], f"{path}: unknown manifest format {fmt!r}"
    try:
        return parser(path, data.decode("utf-8", "replace")), None
    except (ValueError, tomllib.TOMLDecodeError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        return [], f"{path}: could not be parsed ({type(exc).__name__})"
