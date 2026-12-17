"""Catalogue domain: parse and validate ``dev-rules/rules/index.yaml`` (contract: DESIGN 3.1, 12 A1).

Pure Python, no I/O. The caller hands over the already loaded mapping and a predicate that tells whether a
documentation file exists (``doc_exists``), so the domain never touches the file system.

Every problem found is reported at once as ``(path, message)`` in ``CatalogueError.errors``; the path names the field,
for example ``rules[12].severity.strict``.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from domain.discovery.markers import Marker, parse_markers
from domain.discovery.rules import DiscoveryRules, parse_discovery

SUPPORTED_SCHEMA = 1
LEVELS = ("baseline", "standard", "strict")
SEVERITIES = ("note", "warning", "critical")  # ordered, ascending
SEMANTICS = ("any-of", "all-of")
KNOWN_CHECK_KINDS = frozenset({"arch-test", "build-graph", "db-test", "hook", "lint", "manual", "measurement",
                               "review", "script", "test"})
TOP_LEVEL_KEYS = frozenset({"schema", "catalogue", "levels", "profiles", "approaches", "ext", "rule_count",
                            "areas", "groups", "rules"})
# ext keys that are not selection dimensions
EXT_SPECIAL_SEMANTICS = {"severity_semantics": ("per-level",), "optional_semantics": ("opt-in",)}


class CatalogueError(Exception):
    """The catalogue breaks the contract. ``errors`` lists every ``(path, message)`` found."""

    def __init__(self, errors: list[tuple[str, str]]):
        self.errors = list(errors)
        super().__init__("; ".join(f"{p}: {m}" for p, m in self.errors))


@dataclass(frozen=True)
class Profile:
    id: str
    title: str
    extends: str | None
    markers: tuple[Marker, ...]
    layers: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class Approach:
    id: str
    title: str
    markers: tuple[Marker, ...]
    layers: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class Value:
    id: str
    title: str
    markers: tuple[Marker, ...] = ()
    markers_semantics: str | None = None  # overrides ext.discovery.marker_semantics for this value
    unless: tuple[str, ...] = ()  # do not propose when any of these values of the same dimension is proposed


@dataclass(frozen=True)
class Dimension:
    """A selection dimension: ``ext.<id>`` values in the rule, with ``any-of`` or ``all-of`` semantics."""

    id: str
    semantics: str
    values: tuple[Value, ...]


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    level: str
    severity: dict[str, str]  # level -> severity, from the rule level upward
    profiles: tuple[str, ...]
    approaches: tuple[str, ...]
    languages: tuple[str, ...]
    check_kinds: tuple[str, ...]
    doc: str | None
    remediation: str | None
    replaces: tuple[str, ...]
    optional: bool
    dims: dict[str, tuple[str, ...]]
    facets: tuple[str, ...]
    ext: dict[str, Any]
    why: str | None = None  # the rationale paragraph of the rule (dev-rules `why`), optional
    how: str | None = None  # how to check the rule (dev-rules `how`), optional
    hash: str = field(default="")


@dataclass(frozen=True)
class Catalogue:
    schema: int
    levels: tuple[str, ...]
    profiles: tuple[Profile, ...]
    approaches: tuple[Approach, ...]
    approach_semantics: str
    dimensions: tuple[Dimension, ...]
    facets: tuple[Value, ...]
    facet_semantics: str
    rules: tuple[Rule, ...]
    extra: dict[str, Any]  # catalogue, rule_count, areas — kept as they are
    discovery: DiscoveryRules | None = None  # ext.discovery; None for a catalogue without data for discovery


# ---------------------------------------------------------------- hashing and diff

def rule_hash(rule: Rule) -> str:
    """SHA-256 of the canonical JSON of the rule (everything but the hash itself)."""
    payload = {
        "id": rule.id, "title": rule.title, "level": rule.level, "severity": rule.severity,
        "profiles": list(rule.profiles), "approaches": list(rule.approaches), "languages": list(rule.languages),
        "check_kinds": list(rule.check_kinds), "doc": rule.doc, "remediation": rule.remediation,
        "replaces": list(rule.replaces), "ext": rule.ext,
    }
    for key, value in (("why", rule.why), ("how", rule.how)):  # added only when present: rules without them keep their old hash
        if value is not None:
            payload[key] = value
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def diff(old: Catalogue, new: Catalogue) -> dict[str, list[str]]:
    """Difference of two catalogue versions, as sorted rule ids.

    ``removed`` is a rule that disappeared without being named in a ``replaces`` of a new rule;
    ``changed`` is every kept rule whose content hash differs (including severity and level changes).
    """
    old_rules = {r.id: r for r in old.rules}
    new_rules = {r.id: r for r in new.rules}
    replaced = {old_id for r in new.rules for old_id in r.replaces}
    kept = [i for i in old_rules if i in new_rules]
    return {
        "added": sorted(i for i in new_rules if i not in old_rules),
        "removed": sorted(i for i in old_rules if i not in new_rules and i not in replaced),
        "severity_changed": sorted(i for i in kept if old_rules[i].severity != new_rules[i].severity),
        "level_changed": sorted(i for i in kept if old_rules[i].level != new_rules[i].level),
        "changed": sorted(i for i in kept if old_rules[i].hash != new_rules[i].hash),
    }


# ---------------------------------------------------------------- parsing

class _Problems:
    def __init__(self) -> None:
        self.errors: list[tuple[str, str]] = []
        self.warnings: list[str] = []

    def error(self, path: str, message: str) -> None:
        self.errors.append((path, message))

    def warn(self, path: str, message: str) -> None:
        self.warnings.append(f"{path}: {message}")


def _str_list(value: Any, path: str, p: _Problems) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        p.error(path, "must be a list of strings")
        return ()
    return tuple(value)


def _layers(value: Any, path: str, p: _Problems) -> dict[str, tuple[str, ...]]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        p.error(path, "must be a mapping layer -> allowed imports")
        return {}
    return {str(k): _str_list(v, f"{path}.{k}", p) for k, v in value.items()}


def _titled(items: Any, path: str, p: _Problems) -> tuple[Value, ...]:
    """A list of ``{id, title}`` mappings; optional ``markers``, ``markers_semantics`` and ``unless`` are kept."""
    out: list[Value] = []
    if not isinstance(items, list):
        p.error(path, "must be a list")
        return ()
    seen: set[str] = set()
    for i, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            p.error(f"{path}[{i}].id", "must be a non-empty string")
            continue
        if item["id"] in seen:
            p.error(f"{path}[{i}].id", f"duplicate id {item['id']!r}")
        seen.add(item["id"])
        sem = item.get("markers_semantics")
        if sem is not None and sem not in SEMANTICS:
            p.error(f"{path}[{i}].markers_semantics", f"must be one of {', '.join(SEMANTICS)}")
            sem = None
        out.append(Value(id=item["id"], title=str(item.get("title", "")),
                         markers=parse_markers(item.get("markers"), f"{path}[{i}].markers", p),
                         markers_semantics=sem, unless=_str_list(item.get("unless"), f"{path}[{i}].unless", p)))
    ids = {v.id for v in out}
    for i, item in enumerate(items):
        names = item.get("unless") if isinstance(item, dict) else None
        for name in names if isinstance(names, list) else []:
            if name not in ids:
                p.error(f"{path}[{i}].unless", f"unknown value {name!r}")
    return tuple(out)


def _parse_profiles(raw: Any, p: _Problems) -> tuple[Profile, ...]:
    if not isinstance(raw, list):
        p.error("profiles", "must be a list")
        return ()
    profiles: list[Profile] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        base = f"profiles[{i}]"
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            p.error(f"{base}.id", "must be a non-empty string")
            continue
        if item["id"] in seen:
            p.error(f"{base}.id", f"duplicate id {item['id']!r}")
        seen.add(item["id"])
        extends = item.get("extends")
        if extends is not None and not isinstance(extends, str):
            p.error(f"{base}.extends", "must be a profile id")
            extends = None
        profiles.append(Profile(id=item["id"], title=str(item.get("title", "")), extends=extends or None,
                                markers=parse_markers(item.get("markers"), f"{base}.markers", p),
                                layers=_layers(item.get("layers"), f"{base}.layers", p)))
    by_id = {x.id: x for x in profiles}
    for i, prof in enumerate(profiles):
        if prof.extends is not None and prof.extends not in by_id:
            p.error(f"profiles[{i}].extends", f"unknown profile {prof.extends!r}")
    for i, prof in enumerate(profiles):  # extends cycle
        seen_chain = {prof.id}
        cur = prof
        while cur.extends in by_id:
            nxt = by_id[cur.extends]
            if nxt.id in seen_chain:
                p.error(f"profiles[{i}].extends", f"extends cycle through {nxt.id!r}")
                break
            seen_chain.add(nxt.id)
            cur = nxt
    return tuple(profiles)


def _parse_approaches(raw: Any, p: _Problems) -> tuple[Approach, ...]:
    if not isinstance(raw, list):
        p.error("approaches", "must be a list")
        return ()
    out: list[Approach] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        base = f"approaches[{i}]"
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            p.error(f"{base}.id", "must be a non-empty string")
            continue
        if item["id"] in seen:
            p.error(f"{base}.id", f"duplicate id {item['id']!r}")
        seen.add(item["id"])
        out.append(Approach(id=item["id"], title=str(item.get("title", "")),
                            markers=parse_markers(item.get("markers"), f"{base}.markers", p),
                            layers=_layers(item.get("layers"), f"{base}.layers", p)))
    return tuple(out)


def _semantics(ext: dict[str, Any], key: str, default: str, p: _Problems) -> str:
    value = ext.get(key, default)
    if value not in SEMANTICS:
        p.error(f"ext.{key}", f"must be one of {', '.join(SEMANTICS)}")
        return default
    return str(value)


def _parse_ext(ext: Any, p: _Problems) -> tuple[str, tuple[Dimension, ...], tuple[Value, ...], str, dict[str, str]]:
    """Returns approach semantics, dimensions, facets, facet semantics and dimension id -> rule field name."""
    if ext is None:
        ext = {}
    if not isinstance(ext, dict):
        p.error("ext", "must be a mapping")
        return "any-of", (), (), "all-of", {}
    approach_sem = _semantics(ext, "approach_semantics", "any-of", p)
    facet_sem = _semantics(ext, "facet_semantics", "all-of", p)
    facets = _titled(ext["facets"], "ext.facets", p) if "facets" in ext else ()
    for key, allowed in EXT_SPECIAL_SEMANTICS.items():
        if key in ext and ext[key] not in allowed:
            p.error(f"ext.{key}", f"must be one of {', '.join(allowed)}")
    dims: list[Dimension] = []
    fields: dict[str, str] = {}
    for key in ext:  # ext.<dim> next to ext.<dim>_semantics
        if not key.endswith("_semantics"):
            continue
        name = key[: -len("_semantics")]
        if name in ("approach", "facet", "severity", "optional") or name not in ext:
            continue
        sem = _semantics(ext, key, "any-of", p)
        dims.append(Dimension(id=name, semantics=sem, values=_titled(ext[name], f"ext.{name}", p)))
        fields[name] = name
    declared = ext.get("dimensions")  # optional explicit form
    if declared is not None:
        if not isinstance(declared, list):
            p.error("ext.dimensions", "must be a list")
        else:
            for i, d in enumerate(declared):
                if not isinstance(d, dict) or not isinstance(d.get("id"), str):
                    p.error(f"ext.dimensions[{i}].id", "must be a non-empty string")
                    continue
                sem = d.get("semantics", "any-of")
                if sem not in SEMANTICS:
                    p.error(f"ext.dimensions[{i}].semantics", f"must be one of {', '.join(SEMANTICS)}")
                    sem = "any-of"
                dims.append(Dimension(id=d["id"], semantics=sem,
                                      values=_titled(d.get("values", []), f"ext.dimensions[{i}].values", p)))
                fields[d["id"]] = str(d.get("field", f"ext.{d['id']}")).removeprefix("ext.")
    return approach_sem, tuple(dims), facets, facet_sem, fields


def _parse_severity(raw: Any, level: str, base: str, p: _Problems) -> dict[str, str]:
    levels_from = LEVELS[LEVELS.index(level):] if level in LEVELS else LEVELS
    if isinstance(raw, str):
        if raw not in SEVERITIES:
            p.error(f"{base}.severity", f"unknown severity {raw!r}")
            return {}
        return {lv: raw for lv in levels_from}
    if not isinstance(raw, dict):
        p.error(f"{base}.severity", "must be a severity or a mapping level -> severity")
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        if key not in LEVELS:
            p.error(f"{base}.severity.{key}", "unknown level")
        elif level in LEVELS and LEVELS.index(key) < LEVELS.index(level):
            p.error(f"{base}.severity.{key}", f"level is below the rule level {level!r}: the rule does not apply there")
        elif value not in SEVERITIES:
            p.error(f"{base}.severity.{key}", f"unknown severity {value!r}")
        else:
            out[key] = value
    if level in LEVELS and level not in raw:
        p.error(f"{base}.severity.{level}", "the rule level itself must have a severity")
    ordered = {lv: out[lv] for lv in LEVELS if lv in out}
    ranks = [SEVERITIES.index(v) for v in ordered.values()]
    if ranks != sorted(ranks):
        p.error(f"{base}.severity", "severity must not decrease as the level grows")
    return ordered


def _dim_values(value: Any, path: str, allowed: set[str], p: _Problems) -> tuple[str, ...]:
    values = _str_list(value, path, p)
    for v in values:
        if v not in allowed:
            p.error(path, f"unknown value {v!r}")
    return values


def _parse_rule(i: int, item: Any, ctx: dict[str, Any], seen_ids: set[str], p: _Problems) -> Rule | None:
    base = f"rules[{i}]"
    if not isinstance(item, dict):
        p.error(base, "must be a mapping")
        return None
    rid = item.get("id")
    if not isinstance(rid, str) or not rid:
        p.error(f"{base}.id", "must be a non-empty string")
        return None
    if rid in seen_ids:
        p.error(f"{base}.id", f"duplicate id {rid!r}")
    seen_ids.add(rid)
    level = item.get("level")
    if level not in LEVELS:
        p.error(f"{base}.level", f"must be one of {', '.join(LEVELS)}")
        level = LEVELS[0]
    severity = _parse_severity(item.get("severity"), level, base, p)
    profiles = _str_list(item.get("profiles"), f"{base}.profiles", p)
    for name in profiles:
        if name not in ctx["profile_ids"]:
            p.error(f"{base}.profiles", f"unknown profile {name!r}")
    approaches = _str_list(item.get("approaches"), f"{base}.approaches", p)
    for name in approaches:
        if name not in ctx["approach_ids"]:
            p.error(f"{base}.approaches", f"unknown approach {name!r}")
    check = item.get("check") if isinstance(item.get("check"), dict) else {}
    kinds = _str_list(check.get("kinds"), f"{base}.check.kinds", p)
    for kind in kinds:
        if kind not in KNOWN_CHECK_KINDS:
            p.warn(f"{base}.check.kinds", f"unknown check kind {kind!r}")
    refs: dict[str, str | None] = {}
    for key in ("doc", "remediation"):
        ref = item.get(key)
        if ref is not None and not isinstance(ref, str):
            p.error(f"{base}.{key}", "must be a string")
            ref = None
        elif isinstance(ref, str) and not ctx["doc_exists"](ref):
            p.error(f"{base}.{key}", f"file for {ref!r} does not exist")
        refs[key] = ref
    texts: dict[str, str | None] = {}
    for key in ("why", "how"):
        value = item.get(key)
        if value is not None and not isinstance(value, str):
            p.error(f"{base}.{key}", "must be a string")
            value = None
        texts[key] = value or None
    ext = item.get("ext") if isinstance(item.get("ext"), dict) else {}
    optional = ext.get("optional", False)
    if not isinstance(optional, bool):
        p.error(f"{base}.ext.optional", "must be a boolean")
        optional = False
    facets = _dim_values(ext.get("facets"), f"{base}.ext.facets", ctx["facet_ids"], p)
    dims = {dim.id: _dim_values(ext.get(ctx["fields"][dim.id]), f"{base}.ext.{ctx['fields'][dim.id]}",
                                {v.id for v in dim.values}, p)
            for dim in ctx["dimensions"]}
    rule = Rule(id=rid, title=str(item.get("title", "")), level=level, severity=severity, profiles=profiles,
                approaches=approaches, languages=_str_list(item.get("languages"), f"{base}.languages", p),
                check_kinds=kinds, doc=refs["doc"], remediation=refs["remediation"],
                replaces=_str_list(item.get("replaces"), f"{base}.replaces", p), optional=optional, dims=dims,
                facets=facets, ext=dict(ext), why=texts["why"], how=texts["how"])
    return replace(rule, hash=rule_hash(rule))


def _parse_groups(data: Mapping[str, Any], rule_areas: dict[str, tuple[str | None, str | None]], p: _Problems) -> None:
    """Groups of areas (the tabs of the catalogue page): every area belongs to exactly one known group, every group
    names only known areas, and a rule names a known area. A catalogue without groups is fine."""
    raw_groups, raw_areas = data.get("groups"), data.get("areas")
    if raw_groups is None:
        return
    if not isinstance(raw_groups, list) or not all(isinstance(g, dict) for g in raw_groups):
        p.error("groups", "must be a list of mappings")
        return
    areas = raw_areas if isinstance(raw_areas, list) else []
    area_ids: dict[str, str | None] = {}
    for i, a in enumerate(areas):
        if not isinstance(a, dict) or not isinstance(a.get("id"), str):
            p.error(f"areas[{i}]", "must be a mapping with an id")
            continue
        if a["id"] in area_ids:
            p.error(f"areas[{i}].id", f"duplicate area {a['id']!r}")
        if a.get("group") is not None and not isinstance(a.get("group"), str):
            p.error(f"areas[{i}].group", "must be a string")
        area_ids[a["id"]] = a.get("group") if isinstance(a.get("group"), str) else None
    group_ids: set[str] = set()
    owner: dict[str, str] = {}
    for i, g in enumerate(raw_groups):
        gid = g.get("id")
        if not isinstance(gid, str) or not gid:
            p.error(f"groups[{i}].id", "must be a non-empty string")
            continue
        if gid in group_ids:
            p.error(f"groups[{i}].id", f"duplicate group {gid!r}")
        if gid == "all":
            p.error(f"groups[{i}].id", "the id 'all' is reserved for the tab of every group")
        if not isinstance(g.get("title"), str) or not g["title"].strip():
            p.error(f"groups[{i}].title", "must be a non-empty string")
        group_ids.add(gid)
        names = g.get("areas")
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            p.error(f"groups[{i}].areas", "must be a list of area ids")
            continue
        for n in names:
            if n not in area_ids:
                p.error(f"groups[{i}].areas", f"unknown area {n!r}")
            elif n in owner:
                p.error(f"groups[{i}].areas", f"area {n!r} is already in group {owner[n]!r}: an area belongs to exactly one group")
            else:
                owner[n] = gid
    for aid, grp in area_ids.items():
        if aid not in owner:
            p.error("areas", f"area {aid!r} belongs to no group")
        elif grp is not None and grp != owner[aid]:
            p.error("areas", f"area {aid!r} says group {grp!r} but the groups list puts it in {owner[aid]!r}")
    for rid, (area, group) in rule_areas.items():
        if area is not None and area not in area_ids:
            p.error(f"rules.{rid}.ext.area", f"unknown area {area!r}")
        elif group is not None and area in owner and group != owner[area]:
            p.error(f"rules.{rid}.ext.group", f"is {group!r} but its area {area!r} is in group {owner[area]!r}")


def _parse_discovery(data: Mapping[str, Any], profiles: tuple[Profile, ...], dimensions: tuple[Dimension, ...],
                     facets: tuple[Value, ...], p: _Problems) -> DiscoveryRules | None:
    ext = data.get("ext")
    if not isinstance(ext, dict) or "discovery" not in ext:
        return None
    process = next((d for d in dimensions if d.id == "process"), None)
    return parse_discovery(ext["discovery"], levels=LEVELS, profile_ids={x.id for x in profiles},
                           process_ids={v.id for v in process.values} if process else set(),
                           facet_ids={f.id for f in facets}, check_kinds=KNOWN_CHECK_KINDS, sink=p)


def parse_catalogue(data: Mapping[str, Any], doc_exists: Callable[[str], bool]) -> tuple[Catalogue, list[str]]:
    """Validate and parse an index mapping. Returns the catalogue and warnings; raises ``CatalogueError``."""
    p = _Problems()
    if not isinstance(data, Mapping):
        raise CatalogueError([("", "the catalogue must be a mapping")])
    for key in data:
        if key not in TOP_LEVEL_KEYS:
            p.error(str(key), "unknown top-level key")
    schema = data.get("schema")
    if schema != SUPPORTED_SCHEMA or isinstance(schema, bool):
        p.error("schema", f"unsupported schema {schema!r}; expected {SUPPORTED_SCHEMA}")
    if list(data.get("levels") or []) != list(LEVELS):
        p.error("levels", f"must be exactly {list(LEVELS)}")
    profiles = _parse_profiles(data.get("profiles", []), p)
    approaches = _parse_approaches(data.get("approaches", []), p)
    approach_sem, dimensions, facets, facet_sem, fields = _parse_ext(data.get("ext"), p)
    ctx: dict[str, Any] = {
        "profile_ids": {x.id for x in profiles}, "approach_ids": {x.id for x in approaches},
        "facet_ids": {x.id for x in facets}, "dimensions": dimensions, "fields": fields, "doc_exists": doc_exists,
    }
    raw_rules = data.get("rules")
    rules: list[Rule] = []
    if not isinstance(raw_rules, list):
        p.error("rules", "must be a list")
    else:
        seen: set[str] = set()
        for i, item in enumerate(raw_rules):
            rule = _parse_rule(i, item, ctx, seen, p)
            if rule is not None:
                rules.append(rule)
        count = data.get("rule_count")
        if count is not None and count != len(raw_rules):
            p.error("rule_count", f"is {count!r} but the catalogue has {len(raw_rules)} rules")
    discovery = _parse_discovery(data, profiles, dimensions, facets, p)
    _parse_groups(data, {r.id: (r.ext.get("area") if isinstance(r.ext.get("area"), str) else None,
                             r.ext.get("group") if isinstance(r.ext.get("group"), str) else None) for r in rules}, p)
    if p.errors:
        raise CatalogueError(p.errors)
    extra = {k: data[k] for k in ("catalogue", "rule_count", "areas", "groups") if k in data}
    return (Catalogue(schema=SUPPORTED_SCHEMA, levels=LEVELS, profiles=profiles, approaches=approaches,
                      approach_semantics=approach_sem, dimensions=dimensions, facets=facets,
                      facet_semantics=facet_sem, rules=tuple(rules), extra=extra, discovery=discovery), p.warnings)
