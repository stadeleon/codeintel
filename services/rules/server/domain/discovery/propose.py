"""The proposal of discovery (DESIGN 13.4): architecture type, approaches, process, facets and level for one tree.

``plan`` says what the adapters must collect; ``propose`` turns the collected ``TreeFacts`` and the catalogue into a
proposal with evidence. Pure and deterministic: the same facts and catalogue give the same ``proposal_hash`` and the
same evidence, whatever the order of paths and matches.
"""
from __future__ import annotations

import typing as t
from dataclasses import dataclass

from domain.catalogue import Catalogue, Value
from domain.discovery import markers as m
from domain.discovery.evidence import digest
from domain.discovery.facts import Plan, Root, StackConfig, TreeFacts
from domain.discovery.level import STANDARD, decide_level
from domain.discovery.match import View, evaluate, hit_to_data
from domain.discovery.roots import code_roots
from domain.discovery.rules import DiscoveryRules
from domain.discovery.stack import build_stack, manifest_files, norm_name
from domain.discovery.tree import visible_paths
from domain.globs import glob_match

NO_DATA_NOTE = "no discovery data in catalogue: process and facets are not proposed, the level is the default"
DEFAULT_SEMANTICS = {"profiles": "all-of", "approaches": "all-of"}


@dataclass(frozen=True)
class Discovered:
    proposal: dict[str, t.Any]
    evidence: dict[str, t.Any]
    stack_summary: dict[str, t.Any]
    proposal_hash: str


def _all_markers(catalogue: Catalogue) -> t.Iterator[m.Marker]:
    for group in (catalogue.profiles, catalogue.approaches, catalogue.facets,
                  *(d.values for d in catalogue.dimensions)):
        for item in group:
            for marker in item.markers:
                yield from m.walk(marker)


def plan(paths: tuple[str, ...], catalogue: Catalogue, stack: StackConfig) -> Plan:
    """What to collect for ``paths``: roots, manifests to read, ``git grep`` queries, author counts, closed-world files."""
    rules = catalogue.discovery
    visible = visible_paths(paths, rules)
    roots = code_roots(visible, rules.code_roots, stack) if rules else ()
    content: dict[tuple[str, tuple[str, ...]], None] = {}
    commits: set[int] = set()
    for marker in _all_markers(catalogue):
        if isinstance(marker, m.Content):
            content[(marker.regex, marker.globs)] = None
        elif isinstance(marker, m.AuthorsMin):
            commits.add(marker.commits)
    closed: list[tuple[str, str, str]] = []
    if rules:
        for check in rules.checks:
            if check.closed_world is None:
                continue
            for p in visible:
                if any(glob_match(g, p) for g in check.markers):
                    closed.append((check.id, check.closed_world, p))
    return Plan(roots=roots, manifests=manifest_files(visible, roots, stack), content=tuple(content),
                authors_commits=tuple(sorted(commits)), closed_world=tuple(closed))


def _entry(dimension: str, value: Value, view: View, default: str) -> tuple[bool, dict[str, t.Any]]:
    semantics = value.markers_semantics or default
    hits = [(mk, evaluate(mk, view)) for mk in value.markers]
    fired = sum(1 for _, h in hits if h.hit)
    if not hits:
        proposed = False  # a value without markers never fires (DESIGN 13.4 step 4)
    elif semantics == "all-of":
        proposed = fired == len(hits)
    else:
        proposed = fired > 0
    return proposed, {"dimension": dimension, "id": value.id, "proposed": proposed, "semantics": semantics,
                      "hits": fired, "total": len(hits), "markers": [hit_to_data(mk, h) for mk, h in hits],
                      "note": None if hits else "no markers"}


def _depth(profile_id: str, extends: dict[str, str | None]) -> int:
    depth, seen, cur = 0, {profile_id}, extends.get(profile_id)
    while cur is not None and cur not in seen:
        depth += 1
        seen.add(cur)
        cur = extends.get(cur)
    return depth


def propose(facts: TreeFacts, catalogue: Catalogue) -> Discovered:
    rules: DiscoveryRules | None = catalogue.discovery
    view = View(facts, rules)
    meta_view = View(facts, rules, honour_ignore=False)  # process markers see the whole tree (md files, .claude/)
    sem = dict(DEFAULT_SEMANTICS)
    if rules:
        sem.update(rules.marker_semantics)
    roots: tuple[Root, ...] = code_roots(view.paths, rules.code_roots, facts.stack) if rules else ()
    entries: list[dict[str, t.Any]] = []
    notes: list[str] = [] if rules else [NO_DATA_NOTE]

    # architecture type
    extends = {p.id: p.extends for p in catalogue.profiles}
    fired_profiles: list[tuple[int, int, str]] = []
    for i, profile in enumerate(catalogue.profiles):
        proposed, entry = _entry("profiles", Value(profile.id, profile.title, profile.markers), view,
                                 sem.get("profiles", "all-of"))
        entries.append(entry)
        if proposed:
            fired_profiles.append((-_depth(profile.id, extends), i, profile.id))
    fallback = False
    if fired_profiles:
        profile_id = min(fired_profiles)[2]
    else:
        fallback = True
        profile_id = "none"
        for fb in rules.profile_fallback if rules else ():
            if fb.code_roots_min is None or len(roots) >= fb.code_roots_min:
                profile_id = fb.profile
                break

    # approaches
    approaches = []
    for approach in catalogue.approaches:
        proposed, entry = _entry("approaches", Value(approach.id, approach.title, approach.markers), view,
                                 sem.get("approaches", "all-of"))
        entries.append(entry)
        if proposed:
            approaches.append(approach.id)

    # dimensions (process), values with `unless` after the others
    dims: dict[str, list[str]] = {}
    for dim in catalogue.dimensions:
        chosen: set[str] = set()
        results: dict[str, tuple[bool, dict[str, t.Any]]] = {}
        for value in dim.values:
            results[value.id] = _entry(dim.id, value, meta_view, sem.get(dim.id, "any-of"))
        for value in [v for v in dim.values if not v.unless] + [v for v in dim.values if v.unless]:
            proposed, entry = results[value.id]
            blocked = [u for u in value.unless if u in chosen]
            if proposed and blocked:
                proposed = False
                entry["proposed"] = False
                entry["note"] = "blocked by unless: " + ", ".join(blocked)
            if proposed:
                chosen.add(value.id)
        for value in dim.values:  # the catalogue order in the evidence
            entries.append(results[value.id][1])
        dims[dim.id] = sorted(chosen)

    # facets
    facets = []
    for facet in catalogue.facets:
        proposed, entry = _entry("facets", facet, view, sem.get("facets", "any-of"))
        entries.append(entry)
        if proposed:
            facets.append(facet.id)

    # level
    if rules:
        level, level_evidence = decide_level(rules, view, roots, frozenset(facets))
    else:
        level, level_evidence = STANDARD, {"level": STANDARD, "roots": [], "table": [], "rules": [], "reasons": [NO_DATA_NOTE],
                                           "reason": NO_DATA_NOTE}

    proposal: dict[str, t.Any] = {"profile": profile_id, "approaches": sorted(approaches),
                                  "dims": {k: sorted(v) for k, v in sorted(dims.items())},
                                  "facets": sorted(facets), "level": level}
    plan_manifests = manifest_files(view.paths, roots, facts.stack)
    share_min = rules.language_share_min if rules else 0.05
    stack = build_stack(view.paths, roots, facts.deps, facts.stack, share_min, plan_manifests)
    evidence: dict[str, t.Any] = {
        "entries": entries,
        "profile": {"chosen": profile_id, "fallback": fallback},
        "level": level_evidence,
        "roots": [{"path": r.path, "source_files": r.source_files} for r in roots],
        "notes": notes + sorted(facts.notes),
    }
    return Discovered(proposal=proposal, evidence=evidence, stack_summary=stack, proposal_hash=digest(proposal))



def dep_packages(catalogue: Catalogue, stack: StackConfig) -> dict[str, frozenset[str]]:
    """Packages worth keeping from manifests, per ecosystem: those a ``dep`` marker names and the shown frameworks,
    normalised like the evaluation does. Everything else of a lock file is dropped by the adapter."""
    wanted: dict[str, set[str]] = {}
    for marker in _all_markers(catalogue):
        if isinstance(marker, m.Dep):
            wanted.setdefault(marker.ecosystem, set()).update(norm_name(marker.ecosystem, n) for n in marker.names)
    for eco, names in stack.frameworks.items():
        wanted.setdefault(eco, set()).update(norm_name(eco, n) for n in names)
    return {eco: frozenset(names) for eco, names in wanted.items()}
