"""Severity of a rule on a level (DESIGN 3.3): project override first, then the catalogue per-level map."""
from __future__ import annotations

from collections.abc import Iterable

from domain.catalogue import LEVELS, Rule
from domain.globs import glob_match
from domain.overrides import Override

LEVEL_RANK = {lv: i for i, lv in enumerate(LEVELS)}


def catalogue_severity(rule: Rule, level: str) -> str:
    """``rule.severity[level]``; a level without a key takes the nearest lower key.

    A level below the rule's own level (where the rule does not apply) reports the lowest key.
    """
    rank = LEVEL_RANK[level]
    keys = [lv for lv in LEVELS if lv in rule.severity]
    lower = [lv for lv in keys if LEVEL_RANK[lv] <= rank]
    return rule.severity[lower[-1] if lower else keys[0]]


def severity_for(rule: Rule, level: str, overrides: Iterable[Override],
                 path: str | None = None) -> tuple[str, str]:
    """Returns ``(severity, source)``; ``source`` is ``override`` or ``catalogue``.

    An override with ``paths`` applies only to a matching ``path``; one without ``paths`` applies everywhere.
    A path-specific override beats a general one; among equals the later wins.
    """
    general: Override | None = None
    specific: Override | None = None
    for o in overrides:
        if o.rule_id != rule.id or o.action != "severity" or not o.severity:
            continue
        if not o.paths:
            general = o
        elif path is not None and any(glob_match(p, path) for p in o.paths):
            specific = o
    chosen = specific or general
    if chosen is not None and chosen.severity:
        return chosen.severity, "override"
    return catalogue_severity(rule, level), "catalogue"
