"""Project mapping file (DESIGN 4.2): which test or tool rule checks which catalogue rule.

Pattern language: a *glob* where only ``*`` (any text) and ``?`` (one character) are special and every other
character is literal — pytest ids contain brackets and parentheses — or a ``/regex/``. Matching is case-sensitive and
always against the whole name.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from domain.discovery.structure import StructureSpec, with_project_block

FORMATS = ("junit", "sarif", "go-test-json", "canonical-json", "import-linter-text", "depcruise-json")
UNMAPPED = ("note", "ignore", "error")
KINDS = ("db-test",)
_TOP = {"project", "suites", "applies_to", "structure"}
_SUITE = {"tool", "format", "map", "unmapped", "kind", "path_prefix", "exceptions"}
EXCEPTION_FORMATS = ("depcruise-baseline", "importlinter-ignore")
_EXCEPTION = {"source", "format", "reason"}


@dataclass(frozen=True)
class ToolExceptions:
    """Exceptions a tool's own file in the overlay git holds (a baseline, an ``ignore_imports`` list). Not an owner's override."""

    source: str  # a path of the overlay under ``guards/``
    format: str
    reason: str


@dataclass(frozen=True)
class Suite:
    tool: str
    format: str
    map: dict[str, tuple[str, ...]] = field(default_factory=dict)  # pattern -> rule ids, in file order
    unmapped: str = "note"
    kind: str | None = None
    path_prefix: str = ""  # the report is relative to its package; the service shows paths from the repository root
    exceptions: ToolExceptions | None = None


@dataclass(frozen=True)
class Mapping:
    project: str
    suites: dict[str, Suite] = field(default_factory=dict)
    applies_to: dict[str, tuple[str, ...]] = field(default_factory=dict)
    structure: dict[str, Any] | None = None  # the project's `structure:` block (roles, layer_aliases): wins over bindings.yaml


@lru_cache(maxsize=1024)
def _compile(pattern: str) -> re.Pattern[str]:
    if len(pattern) >= 2 and pattern.startswith("/") and pattern.endswith("/"):
        return re.compile(pattern[1:-1])
    out = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.compile(out, re.DOTALL)


def _matches(pattern: str, name: str) -> bool:
    return _compile(pattern).fullmatch(name) is not None


def _str_list(value: Any, path: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
        raise ValueError(f"{path}: must be a list of non-empty strings")
    return tuple(value)


def _parse_suite(name: str, body: Any) -> Suite:
    base = f"suites.{name}"
    if not isinstance(body, dict):
        raise ValueError(f"{base}: must be a mapping")
    for key in body:
        if key not in _SUITE:
            raise ValueError(f"{base}.{key}: unknown key")
    for key in ("tool", "format"):
        if not isinstance(body.get(key), str) or not body[key]:
            raise ValueError(f"{base}.{key}: required, a non-empty string")
    if body["format"] not in FORMATS:
        raise ValueError(f"{base}.format: must be one of {', '.join(FORMATS)}")
    unmapped = body.get("unmapped", "note")
    if unmapped not in UNMAPPED:
        raise ValueError(f"{base}.unmapped: must be one of {', '.join(UNMAPPED)}")
    kind = body.get("kind")
    if kind is not None and kind not in KINDS:
        raise ValueError(f"{base}.kind: must be one of {', '.join(KINDS)}")
    raw_map = body.get("map", {})
    if not isinstance(raw_map, dict):
        raise ValueError(f"{base}.map: must be a mapping pattern -> rule ids")
    patterns: dict[str, tuple[str, ...]] = {}
    for pattern, rules in raw_map.items():
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{base}.map: a pattern must be a non-empty string")
        try:
            _compile(pattern)
        except re.error as exc:
            raise ValueError(f"{base}.map[{pattern}]: broken regular expression ({exc})") from exc
        patterns[pattern] = _str_list(rules, f"{base}.map[{pattern}]")
    prefix = body.get("path_prefix", "")
    if not isinstance(prefix, str) or prefix.startswith("/") or ".." in prefix.split("/"):
        raise ValueError(f"{base}.path_prefix: must be a relative path inside the repository")
    return Suite(tool=body["tool"], format=body["format"], map=patterns, unmapped=unmapped, kind=kind,
                 path_prefix=prefix, exceptions=_parse_exceptions(base, body.get("exceptions")))


def _parse_exceptions(base: str, body: Any) -> ToolExceptions | None:
    if body is None:
        return None
    if not isinstance(body, dict):
        raise ValueError(f"{base}.exceptions: must be a mapping")
    for key in body:
        if key not in _EXCEPTION:
            raise ValueError(f"{base}.exceptions.{key}: unknown key")
    for key in _EXCEPTION:
        if not isinstance(body.get(key), str) or not body[key].strip():
            raise ValueError(f"{base}.exceptions.{key}: required, a non-empty string")
    source = body["source"]
    if not source.startswith("guards/") or ".." in source.split("/"):
        raise ValueError(f"{base}.exceptions.source: must be a file under guards/ of the overlay")
    if body["format"] not in EXCEPTION_FORMATS:
        raise ValueError(f"{base}.exceptions.format: must be one of {', '.join(EXCEPTION_FORMATS)}")
    return ToolExceptions(source=source, format=body["format"], reason=body["reason"].strip())


def parse_mapping(data: Any, expected_project: str) -> Mapping:
    """Validate a mapping document. Raises ``ValueError`` naming the field."""
    if not isinstance(data, dict):
        raise ValueError("mapping: the top level must be a mapping")
    for key in data:
        if key not in _TOP:
            raise ValueError(f"{key}: unknown top-level key")
    if data.get("project") != expected_project:
        raise ValueError(f"project: is {data.get('project')!r} but the file belongs to {expected_project!r}")
    suites_raw = data.get("suites", {})
    if not isinstance(suites_raw, dict):
        raise ValueError("suites: must be a mapping")
    suites = {str(name): _parse_suite(str(name), body) for name, body in suites_raw.items()}
    applies_raw = data.get("applies_to", {})
    if not isinstance(applies_raw, dict):
        raise ValueError("applies_to: must be a mapping rule id -> path globs")
    applies = {str(rule): _str_list(paths, f"applies_to.{rule}") for rule, paths in applies_raw.items()}
    structure = data.get("structure")
    with_project_block(StructureSpec(), structure)  # validate now: a broken block is an error of the file, naming the field
    return Mapping(project=expected_project, suites=suites, applies_to=applies, structure=structure)


def match(mapping: Mapping, suite: str, name: str) -> list[str]:
    """Rule ids a check named ``name`` belongs to: unique, in the order of the patterns in the file."""
    if suite not in mapping.suites:
        raise KeyError(f"suite {suite!r} is not in the mapping of {mapping.project!r}")
    found: list[str] = []
    for pattern, rules in mapping.suites[suite].map.items():
        if _matches(pattern, name):
            found.extend(r for r in rules if r not in found)
    return found


def stale_patterns(mapping: Mapping, suite: str, seen_names: Iterable[str]) -> list[str]:
    """Patterns that matched none of the names seen in a report: the check was renamed or removed."""
    names = list(seen_names)
    if suite not in mapping.suites:
        raise KeyError(f"suite {suite!r} is not in the mapping of {mapping.project!r}")
    return [p for p in mapping.suites[suite].map if not any(_matches(p, n) for n in names)]


def unknown_rules(mapping: Mapping, known_rule_ids: Iterable[str]) -> list[str]:
    """Rule ids the mapping names that the pinned catalogue does not have (a warning, not an error)."""
    known = set(known_rule_ids)
    out: list[str] = []
    for suite in mapping.suites.values():
        for rules in suite.map.values():
            out.extend(r for r in rules if r not in known and r not in out)
    out.extend(r for r in mapping.applies_to if r not in known and r not in out)
    return out


def _canonical(mapping: Mapping) -> dict[str, Any]:
    def suite(s: Suite) -> dict[str, Any]:
        out: dict[str, Any] = {"tool": s.tool, "format": s.format, "unmapped": s.unmapped, "kind": s.kind,
                               "map": {p: list(r) for p, r in s.map.items()}}
        if s.path_prefix:  # added only when set: the hash of a mapping without the new fields stays what it was
            out["path_prefix"] = s.path_prefix
        if s.exceptions is not None:
            out["exceptions"] = {"source": s.exceptions.source, "format": s.exceptions.format,
                                 "reason": s.exceptions.reason}
        return out
    return {"project": mapping.project, "suites": {n: suite(s) for n, s in mapping.suites.items()},
            "applies_to": {r: list(p) for r, p in mapping.applies_to.items()},
            **({"structure": mapping.structure} if mapping.structure else {})}


def mapping_hash(mapping: Mapping) -> str:
    text = json.dumps(_canonical(mapping), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()




def skipped_only_patterns(mapping: Mapping, suite: str, seen_names: Iterable[str], ran_names: Iterable[str]) -> list[str]:
    """Patterns that matched checks in the report, but only skipped ones: nothing was measured, so nothing passed."""
    seen, ran = list(seen_names), list(ran_names)
    if suite not in mapping.suites:
        raise KeyError(f"suite {suite!r} is not in the mapping of {mapping.project!r}")
    return [p for p in mapping.suites[suite].map
            if any(_matches(p, n) for n in seen) and not any(_matches(p, n) for n in ran)]
