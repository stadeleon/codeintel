"""What the adapters collect from a commit (``TreeFacts``) and the dictionary of the stack (``StackConfig``).

The domain never reads git, files or the clock: it only receives these facts. Two ``TreeFacts`` that differ only in the
order of their items give the same proposal (the domain sorts everything it uses).
"""
from __future__ import annotations

import typing as t
from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class StackConfig:
    """``discovery/stack.yaml``: file extension -> language, manifest glob -> format, ecosystem -> shown frameworks."""

    languages: Mapping[str, str] = field(default_factory=dict)  # ".py" -> "python"
    manifests: tuple[tuple[str, str], ...] = ()  # (glob, format)
    frameworks: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # ecosystem -> package names


@dataclass(frozen=True)
class PkgDep:
    """A package of a manifest or lock file of one code root."""

    root: str
    ecosystem: str
    name: str
    version: str
    exact: bool  # from a lock file; False is a range from a manifest
    source: str  # "uv.lock:31" or "package.json (діапазон, без lock-файла)"


@dataclass(frozen=True)
class GrepResult:
    """File names that ``git grep -l`` found for a content marker (never the lines)."""

    regex: str
    globs: tuple[str, ...]
    files: tuple[str, ...]


@dataclass(frozen=True)
class TreeFacts:
    """The adapter's output and the domain's input. ``from_json``/``to_json`` round-trip the snapshot format of
    ``tests/testdata/discovery/*.json``."""

    paths: tuple[str, ...]
    commit: str = ""
    branch: str = ""
    deps: tuple[PkgDep, ...] = ()
    frameworks: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # ecosystem -> shown package names
    ext_languages: Mapping[str, str] = field(default_factory=dict)  # ".py" -> "python"
    grep: tuple[GrepResult, ...] = ()
    closed_world: tuple[tuple[str, int], ...] = ()  # (check file, lines holding the closed-world regex)
    authors: tuple[tuple[int, int], ...] = ()  # (last N commits, different authors in them): numbers only
    registry: frozenset[str] = frozenset()  # blocks of the overlay registry the project has: graph, docs, serena
    overlay: frozenset[str] = frozenset()  # overlay services that know the project: worklog
    notes: tuple[str, ...] = ()  # what the adapters could not read (a broken lock file)

    @property
    def stack(self) -> StackConfig:
        return StackConfig(languages=self.ext_languages, frameworks=self.frameworks)

    @classmethod
    def from_json(cls, data: Mapping[str, t.Any]) -> TreeFacts:
        deps = tuple(PkgDep(root=str(root), ecosystem=d["ecosystem"], name=d["name"], version=str(d.get("version") or ""),
                            exact=bool(d.get("exact")), source=str(d.get("source", "")))
                     for root, items in data.get("deps", {}).items() for d in items)
        return cls(
            paths=tuple(data.get("paths", [])), commit=str(data.get("commit", "")), branch=str(data.get("branch", "")),
            deps=deps, frameworks={k: tuple(v) for k, v in data.get("frameworks", {}).items()},
            ext_languages=dict(data.get("ext_languages", {})),
            grep=tuple(GrepResult(regex=g["regex"], globs=tuple(g["in"]), files=tuple(g["files"]))
                       for g in data.get("grep", [])),
            closed_world=tuple((p, int(n)) for p, n in data.get("closed_world", {}).items()),
            authors=tuple((int(a["commits"]), int(a["distinct"])) for a in data.get("authors", [])),
            registry=frozenset(data.get("registry", [])), overlay=frozenset(data.get("overlay", [])),
            notes=tuple(data.get("notes", [])))

    def to_json(self) -> dict[str, t.Any]:
        deps: dict[str, list[dict[str, t.Any]]] = {}
        for d in self.deps:
            deps.setdefault(d.root, []).append({"name": d.name, "version": d.version, "exact": d.exact,
                                                "source": d.source, "ecosystem": d.ecosystem})
        return {"commit": self.commit, "branch": self.branch, "paths": list(self.paths), "deps": deps,
                "frameworks": {k: list(v) for k, v in self.frameworks.items()},
                "grep": [{"regex": g.regex, "in": list(g.globs), "files": list(g.files)} for g in self.grep],
                "closed_world": dict(self.closed_world),
                "authors": [{"commits": c, "distinct": n} for c, n in self.authors],
                "registry": sorted(self.registry), "overlay": sorted(self.overlay),
                "ext_languages": dict(self.ext_languages), "notes": list(self.notes)}



@dataclass(frozen=True)
class Root:
    path: str  # "." for the repository root
    source_files: int


@dataclass(frozen=True)
class Plan:
    """What the adapters must collect for this tree and catalogue, derived from the paths alone."""

    roots: tuple[Root, ...]
    manifests: tuple[tuple[str, str], ...]  # (path, format) of manifests and lock files under the roots
    content: tuple[tuple[str, tuple[str, ...]], ...]  # (regex, in globs) for ``git grep``
    authors_commits: tuple[int, ...]
    closed_world: tuple[tuple[str, str, str], ...]  # (check id, regex, file) whose lines are counted


def lookup(items: t.Iterable[tuple[int, int]], key: int) -> int:
    for k, v in items:
        if k == key:
            return v
    return 0
