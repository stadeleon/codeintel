"""``ext.discovery`` of the catalogue: ignore lists, semantics, code roots, fallbacks, own checks and level rules.

Everything here is data from ``dev-rules``; the service owns only the grammar. Pure Python, no I/O.
"""
from __future__ import annotations

import re
import typing as t
from dataclasses import dataclass

from domain.discovery.markers import Sink

SEMANTICS = ("any-of", "all-of")
SUPPORTED_SCHEMA = 1


@dataclass(frozen=True)
class CodeRoots:
    manifests: tuple[str, ...]
    min_source_files: int


@dataclass(frozen=True)
class Fallback:
    profile: str
    code_roots_min: int | None  # None: no condition


@dataclass(frozen=True)
class Check:
    id: str
    kind: str
    scope: str  # "per-root" or "global"
    markers: tuple[str, ...]  # globs of the files that are the check
    closed_world: str | None  # regex; a check file holding it proves a closed-world check


@dataclass(frozen=True)
class Condition:
    check: str
    closed_world: bool = False
    roots_every: bool = False
    when_facet: str | None = None


@dataclass(frozen=True)
class LevelRule:
    level: str
    all: tuple[Condition, ...]
    any: tuple[Condition, ...]


@dataclass(frozen=True)
class DiscoveryRules:
    schema: int
    ignore: tuple[str, ...]
    content_ignore: tuple[str, ...]
    marker_semantics: dict[str, str]
    language_share_min: float
    code_roots: CodeRoots
    profile_fallback: tuple[Fallback, ...]
    checks: tuple[Check, ...]
    levels: tuple[LevelRule, ...]


def _globs(value: t.Any, path: str, sink: Sink) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
        sink.error(path, "must be a list of globs")
        return ()
    return tuple(value)


def _condition(raw: t.Any, path: str, checks: set[str], facets: set[str], sink: Sink) -> Condition | None:
    if not isinstance(raw, dict):
        sink.error(path, "must be a mapping")
        return None
    check = raw.get("check")
    if check not in checks:
        sink.error(f"{path}.check", f"unknown check {check!r}")
        return None
    closed = raw.get("closed_world", False)
    if not isinstance(closed, bool):
        sink.error(f"{path}.closed_world", "must be a boolean")
        return None
    roots = raw.get("roots")
    if roots is not None and roots != "every":
        sink.error(f"{path}.roots", "must be 'every'")
        return None
    facet = raw.get("when_facet")
    if facet is not None and facet not in facets:
        sink.error(f"{path}.when_facet", f"unknown facet {facet!r}")
        return None
    return Condition(check=check, closed_world=closed, roots_every=roots == "every", when_facet=facet)


def parse_discovery(raw: t.Any, *, levels: tuple[str, ...], profile_ids: set[str], process_ids: set[str],
                    facet_ids: set[str], check_kinds: frozenset[str], sink: Sink) -> DiscoveryRules | None:
    """Parse ``ext.discovery``; the problems are reported at ``ext.discovery...`` fields."""
    base = "ext.discovery"
    if not isinstance(raw, dict):
        sink.error(base, "must be a mapping")
        return None
    if raw.get("schema") != SUPPORTED_SCHEMA or isinstance(raw.get("schema"), bool):
        sink.error(f"{base}.schema", f"unsupported schema {raw.get('schema')!r}; expected {SUPPORTED_SCHEMA}")
    ignore = _globs(raw.get("ignore"), f"{base}.ignore", sink)
    content_ignore = _globs(raw.get("content_ignore"), f"{base}.content_ignore", sink)
    semantics: dict[str, str] = {}
    sem_raw = raw.get("marker_semantics", {})
    if not isinstance(sem_raw, dict):
        sink.error(f"{base}.marker_semantics", "must be a mapping")
        sem_raw = {}
    for key, value in sem_raw.items():
        if value not in SEMANTICS:
            sink.error(f"{base}.marker_semantics.{key}", f"must be one of {', '.join(SEMANTICS)}")
        else:
            semantics[str(key)] = str(value)
    share = raw.get("language_share_min", 0.05)
    if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 <= share <= 1:
        sink.error(f"{base}.language_share_min", "must be a number from 0 to 1")
        share = 0.05
    roots_raw = raw.get("code_roots")
    roots_raw = roots_raw if isinstance(roots_raw, dict) else {}
    manifests = _globs(roots_raw.get("manifests"), f"{base}.code_roots.manifests", sink)
    min_files = roots_raw.get("min_source_files", 10)
    if isinstance(min_files, bool) or not isinstance(min_files, int) or min_files < 0:
        sink.error(f"{base}.code_roots.min_source_files", "must be an integer >= 0")
        min_files = 10
    fallbacks: list[Fallback] = []
    fb_raw = raw.get("profile_fallback", [])
    if not isinstance(fb_raw, list):
        sink.error(f"{base}.profile_fallback", "must be a list")
        fb_raw = []
    for i, item in enumerate(fb_raw):
        p = f"{base}.profile_fallback[{i}]"
        if not isinstance(item, dict) or item.get("profile") not in profile_ids:
            sink.error(f"{p}.profile", f"unknown profile {item.get('profile') if isinstance(item, dict) else item!r}")
            continue
        when = item.get("when")
        minimum: int | None = None
        if when is not None:
            value = when.get("code_roots_min") if isinstance(when, dict) else None
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                sink.error(f"{p}.when.code_roots_min", "must be an integer >= 0")
                continue
            minimum = value
        fallbacks.append(Fallback(profile=item["profile"], code_roots_min=minimum))
    checks: list[Check] = []
    checks_raw = raw.get("checks", [])
    if not isinstance(checks_raw, list):
        sink.error(f"{base}.checks", "must be a list")
        checks_raw = []
    for i, item in enumerate(checks_raw):
        p = f"{base}.checks[{i}]"
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            sink.error(f"{p}.id", "must be a non-empty string")
            continue
        if any(c.id == item["id"] for c in checks):
            sink.error(f"{p}.id", f"duplicate check {item['id']!r}")
            continue
        kind = item.get("kind")
        if not isinstance(kind, str) or not kind:
            sink.error(f"{p}.kind", "must be a check kind")
            continue
        if kind not in check_kinds:
            sink.warn(f"{p}.kind", f"unknown check kind {kind!r}")
        scope = item.get("scope", "global")
        if scope not in ("per-root", "global"):
            sink.error(f"{p}.scope", "must be 'per-root' or 'global'")
            continue
        cw = item.get("closed_world")
        cw_regex: str | None = None
        if cw is not None:
            cw_regex = cw.get("content") if isinstance(cw, dict) else None
            try:
                if not isinstance(cw_regex, str):
                    raise re.error("not a string")
                re.compile(cw_regex)
            except re.error:
                sink.error(f"{p}.closed_world.content", "must be a regular expression that compiles")
                cw_regex = None
        checks.append(Check(id=item["id"], kind=kind, scope=scope, markers=_globs(item.get("markers"),
                                                                                  f"{p}.markers", sink),
                            closed_world=cw_regex))
    check_ids = {c.id for c in checks}
    rules: list[LevelRule] = []
    levels_raw = raw.get("levels", [])
    if not isinstance(levels_raw, list):
        sink.error(f"{base}.levels", "must be a list")
        levels_raw = []
    for i, item in enumerate(levels_raw):
        p = f"{base}.levels[{i}]"
        if not isinstance(item, dict) or item.get("level") not in levels:
            sink.error(f"{p}.level", f"must be one of {', '.join(levels)}")
            continue
        groups: dict[str, tuple[Condition, ...]] = {}
        for key in ("all", "any"):
            conds_raw = item.get(key, [])
            if not isinstance(conds_raw, list):
                sink.error(f"{p}.{key}", "must be a list")
                conds_raw = []
            parsed = [_condition(c, f"{p}.{key}[{j}]", check_ids, facet_ids, sink) for j, c in enumerate(conds_raw)]
            groups[key] = tuple(c for c in parsed if c is not None)
        rules.append(LevelRule(level=item["level"], all=groups["all"], any=groups["any"]))
    return DiscoveryRules(schema=SUPPORTED_SCHEMA, ignore=ignore, content_ignore=content_ignore,
                          marker_semantics=semantics, language_share_min=float(share),
                          code_roots=CodeRoots(manifests=manifests, min_source_files=min_files),
                          profile_fallback=tuple(fallbacks), checks=tuple(checks), levels=tuple(rules))
