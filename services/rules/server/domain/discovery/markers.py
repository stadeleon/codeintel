"""Discovery markers: the grammar of DESIGN 13.3 as types, their parsing and a plain-data description.

A marker is data that comes from the catalogue (``profiles[].markers``, ``approaches[].markers``,
``ext.process[].markers``, ``ext.facets[].markers``). The service knows only the kinds below; an unknown kind is a
warning of the import and the marker is treated as one that did not fire (``Unknown``). Pure Python, no I/O.
"""
from __future__ import annotations

import re
import typing as t
from dataclasses import dataclass

ECOSYSTEMS = ("npm", "pypi", "go")


class Sink(t.Protocol):
    """Where parsing problems go: ``error`` breaks the import, ``warn`` does not."""

    def error(self, path: str, message: str) -> None: ...

    def warn(self, path: str, message: str) -> None: ...


@dataclass(frozen=True)
class Glob:
    pattern: str  # a trailing "/" makes it a directory glob


@dataclass(frozen=True)
class PathMin:
    path: str
    min: int = 1


@dataclass(frozen=True)
class PathDistinct:
    path: str
    min_distinct: int


@dataclass(frozen=True)
class Dep:
    names: tuple[str, ...]
    ecosystem: str


@dataclass(frozen=True)
class Content:
    regex: str
    globs: tuple[str, ...]
    min_files: int = 1


@dataclass(frozen=True)
class LanguagesMin:
    min: int


@dataclass(frozen=True)
class AuthorsMin:
    min: int
    commits: int


@dataclass(frozen=True)
class Registry:
    name: str


@dataclass(frozen=True)
class Overlay:
    name: str


@dataclass(frozen=True)
class Any:
    items: tuple[Marker, ...]


@dataclass(frozen=True)
class All:
    items: tuple[Marker, ...]


@dataclass(frozen=True)
class Unknown:
    raw: str  # a readable form of the marker that this version does not know


Marker = t.Union[Glob, PathMin, PathDistinct, Dep, Content, LanguagesMin, AuthorsMin, Registry, Overlay, Any, All,
                 Unknown]


def _int_ge1(value: t.Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _strings(value: t.Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(x, str) and x for x in value)


def parse_marker(raw: t.Any, path: str, sink: Sink) -> Marker | None:
    """Parse one marker. Returns None when it is invalid (an error is reported at the field)."""
    if isinstance(raw, str):
        if not raw:
            sink.error(path, "a glob marker must not be empty")
            return None
        return Glob(raw)
    if not isinstance(raw, dict):
        sink.error(path, "a marker is a glob string or a mapping")
        return None
    keys = set(raw)
    if "path" in keys:
        if not isinstance(raw["path"], str) or not raw["path"]:
            sink.error(f"{path}.path", "must be a non-empty glob")
            return None
        if "min_distinct" in keys:
            if "min" in keys:
                sink.error(f"{path}.min", "min and min_distinct cannot be combined")
                return None
            if not _int_ge1(raw["min_distinct"]):
                sink.error(f"{path}.min_distinct", "must be an integer >= 1")
                return None
            return PathDistinct(raw["path"], raw["min_distinct"])
        if "min" in keys and not _int_ge1(raw["min"]):
            sink.error(f"{path}.min", "must be an integer >= 1")
            return None
        return PathMin(raw["path"], raw.get("min", 1))
    if "dep" in keys:
        if not _strings(raw["dep"]):
            sink.error(f"{path}.dep", "must be a non-empty list of package names")
            return None
        if raw.get("ecosystem") not in ECOSYSTEMS:
            sink.error(f"{path}.ecosystem", f"must be one of {', '.join(ECOSYSTEMS)}")
            return None
        return Dep(tuple(raw["dep"]), raw["ecosystem"])
    if "content" in keys:
        regex = raw["content"]
        if not isinstance(regex, str) or not regex:
            sink.error(f"{path}.content", "must be a non-empty regular expression")
            return None
        try:
            re.compile(regex)
        except re.error as exc:
            sink.error(f"{path}.content", f"the regular expression does not compile: {exc}")
            return None
        if not _strings(raw.get("in")):
            sink.error(f"{path}.in", "must be a non-empty list of globs")
            return None
        if "min_files" in keys and not _int_ge1(raw["min_files"]):
            sink.error(f"{path}.min_files", "must be an integer >= 1")
            return None
        return Content(regex, tuple(raw["in"]), raw.get("min_files", 1))
    if "languages_min" in keys:
        if not _int_ge1(raw["languages_min"]):
            sink.error(f"{path}.languages_min", "must be an integer >= 1")
            return None
        return LanguagesMin(raw["languages_min"])
    if "authors_min" in keys:
        if not _int_ge1(raw["authors_min"]):
            sink.error(f"{path}.authors_min", "must be an integer >= 1")
            return None
        if not _int_ge1(raw.get("commits")):
            sink.error(f"{path}.commits", "must be an integer >= 1")
            return None
        return AuthorsMin(raw["authors_min"], raw["commits"])
    if "registry" in keys:
        if not isinstance(raw["registry"], str) or not raw["registry"]:
            sink.error(f"{path}.registry", "must be a block name")
            return None
        return Registry(raw["registry"])
    if "overlay" in keys:
        if not isinstance(raw["overlay"], str) or not raw["overlay"]:
            sink.error(f"{path}.overlay", "must be a name")
            return None
        return Overlay(raw["overlay"])
    for group, cls in (("any", Any), ("all", All)):
        if group in keys:
            items = raw[group]
            if not isinstance(items, list) or not items:
                sink.error(f"{path}.{group}", "must be a non-empty list of markers")
                return None
            parsed = [parse_marker(x, f"{path}.{group}[{i}]", sink) for i, x in enumerate(items)]
            if any(m is None for m in parsed):
                return None
            return cls(tuple(m for m in parsed if m is not None))
    sink.warn(path, f"unknown marker kind {sorted(keys)!r}: the marker is treated as one that did not fire")
    return Unknown(repr(sorted(keys)))


def parse_markers(raw: t.Any, path: str, sink: Sink) -> tuple[Marker, ...]:
    """A ``markers`` list. ``None`` is an empty list."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        sink.error(path, "must be a list of markers")
        return ()
    out = [parse_marker(x, f"{path}[{i}]", sink) for i, x in enumerate(raw)]
    return tuple(m for m in out if m is not None)


def describe(marker: Marker) -> t.Any:
    """The marker as plain data, in the form it has in the catalogue (the key of an evidence entry)."""
    if isinstance(marker, Glob):
        return marker.pattern
    if isinstance(marker, PathMin):
        return {"path": marker.path, "min": marker.min}
    if isinstance(marker, PathDistinct):
        return {"path": marker.path, "min_distinct": marker.min_distinct}
    if isinstance(marker, Dep):
        return {"dep": list(marker.names), "ecosystem": marker.ecosystem}
    if isinstance(marker, Content):
        return {"content": marker.regex, "in": list(marker.globs), "min_files": marker.min_files}
    if isinstance(marker, LanguagesMin):
        return {"languages_min": marker.min}
    if isinstance(marker, AuthorsMin):
        return {"authors_min": marker.min, "commits": marker.commits}
    if isinstance(marker, Registry):
        return {"registry": marker.name}
    if isinstance(marker, Overlay):
        return {"overlay": marker.name}
    if isinstance(marker, Any):
        return {"any": [describe(m) for m in marker.items]}
    if isinstance(marker, All):
        return {"all": [describe(m) for m in marker.items]}
    return {"unknown": marker.raw}


def walk(marker: Marker) -> t.Iterator[Marker]:
    """The marker and every marker nested in it."""
    yield marker
    if isinstance(marker, (Any, All)):
        for item in marker.items:
            yield from walk(item)
