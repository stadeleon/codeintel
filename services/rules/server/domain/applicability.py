"""Effective rules of a project (DESIGN 3.3): the catalogue filtered by profile, approaches, facets, other
dimensions and level, then the project overrides. Pure; no I/O, no time."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from domain.catalogue import LEVELS, Catalogue, Rule
from domain.globs import glob_match
from domain.overrides import Override
from domain.severity import LEVEL_RANK, severity_for


@dataclass(frozen=True)
class Selection:
    profile: str
    approaches: frozenset[str]
    facets: frozenset[str]
    dims: dict[str, frozenset[str]]
    level: str


# A project whose discovery is not confirmed yet: no profile, no approaches, no facets, the default level.
UNCONFIRMED = Selection(profile="none", approaches=frozenset(), facets=frozenset(), dims={}, level="standard")


@dataclass(frozen=True)
class RuleView:
    id: str
    rule: Rule
    severity: str
    severity_source: str
    enabled_by_override: bool = field(default=False)
    disabled_paths: tuple[str, ...] = ()  # the rule is switched off at these paths only (a `disable` with paths)
    only_paths: tuple[str, ...] = ()  # non-empty: the rule applies only at these paths (an `enable` with paths)


def _ancestors(catalogue: Catalogue, profile: str) -> frozenset[str]:
    extends = {p.id: p.extends for p in catalogue.profiles}
    out = {profile}
    cur = extends.get(profile)
    while cur is not None and cur not in out:
        out.add(cur)
        cur = extends.get(cur)
    return frozenset(out)


def _matches(semantics: str, wanted: Iterable[str], selected: frozenset[str]) -> bool:
    wanted = tuple(wanted)
    if not wanted:
        return True
    if semantics == "all-of":
        return set(wanted) <= selected
    return bool(set(wanted) & selected)


def _fits(catalogue: Catalogue, rule: Rule, selection: Selection, profiles: frozenset[str]) -> bool:
    if LEVEL_RANK[rule.level] > LEVEL_RANK[selection.level]:
        return False
    if rule.profiles and not (set(rule.profiles) & profiles):
        return False
    if not _matches(catalogue.approach_semantics, rule.approaches, selection.approaches):
        return False
    if not _matches(catalogue.facet_semantics, rule.facets, selection.facets):
        return False
    for dim in catalogue.dimensions:
        if not _matches(dim.semantics, rule.dims.get(dim.id, ()), selection.dims.get(dim.id, frozenset())):
            return False
    return True


def applicable(catalogue: Catalogue, selection: Selection, overrides: Iterable[Override]) -> list[RuleView]:
    """Effective rules in catalogue order. An optional rule applies only with an ``enable`` override;
    ``disable`` removes a rule, ``enable`` adds one regardless of the filters (the owner asked for it)."""
    overrides = list(overrides)
    # an exception without `paths` is project-wide; one with `paths` is scoped to them (as `severity_for` does)
    enabled = {o.rule_id for o in overrides if o.action == "enable" and not o.paths}
    enabled_scoped = {o.rule_id for o in overrides if o.action == "enable" and o.paths}
    disabled = {o.rule_id for o in overrides if o.action == "disable" and not o.paths}
    profiles = _ancestors(catalogue, selection.profile)
    views: list[RuleView] = []
    for rule in catalogue.rules:
        fits = _fits(catalogue, rule, selection, profiles)
        base = fits and (not rule.optional or rule.id in enabled)
        if rule.id in disabled:
            base = False
        by_override = rule.id in enabled or (rule.id in enabled_scoped and not base)
        if not (base or by_override):
            continue
        sev, source = severity_for(rule, selection.level, overrides)
        disabled_paths = tuple(p for o in overrides if o.action == "disable" and o.rule_id == rule.id for p in o.paths)
        only_paths = (tuple(p for o in overrides if o.action == "enable" and o.rule_id == rule.id for p in o.paths)
                      if by_override and not base and rule.id not in enabled else ())
        views.append(RuleView(id=rule.id, rule=rule, severity=sev, severity_source=source,
                              enabled_by_override=by_override and not fits,
                              disabled_paths=disabled_paths, only_paths=only_paths))
    return views


def applies_at(view: RuleView, path: str | None) -> bool:
    """Whether an effective rule counts for a finding at ``path``: a path-scoped `disable` switches it off there, a
    path-scoped `enable` limits it to its paths. A finding without a path is outside every scope of an exception."""
    if path is not None and any(glob_match(g, path) for g in view.disabled_paths):
        return False
    if view.only_paths:
        return path is not None and any(glob_match(g, path) for g in view.only_paths)
    return True


def preview(catalogue: Catalogue, old_sel: Selection, new_sel: Selection, overrides: Iterable[Override],
            last_state: Iterable[str]) -> dict[str, object]:
    """What saving ``new_sel`` would change, before it is saved (Settings screen).

    ``last_state`` is the set of rule ids that currently fail on the branch (one entry per rule).
    ``critical_by_level`` lets the screen say how many of the critical ones come from a raised level.
    """
    overrides = list(overrides)
    failing = set(last_state)
    old_ids = [v.id for v in applicable(catalogue, old_sel, overrides)]
    new_views = applicable(catalogue, new_sel, overrides)
    new_ids = [v.id for v in new_views]
    by_level: dict[str, int] = {}
    for lv in LEVELS:
        by_level[lv] = sum(1 for v in new_views
                           if v.id in failing and LEVEL_RANK[v.rule.level] <= LEVEL_RANK[lv]
                           and severity_for(v.rule, lv, overrides)[0] == "critical")
    return {
        "count": len(new_ids),
        "added": [i for i in new_ids if i not in set(old_ids)],
        "removed": [i for i in old_ids if i not in set(new_ids)],
        "critical": sum(1 for v in new_views if v.id in failing and v.severity == "critical"),
        "critical_by_level": by_level,
    }
