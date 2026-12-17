"""Strictness level from the project's own checks (DESIGN 13.4 steps 8-9, owner decision D3).

The checks, their files and the level rules are data of the catalogue (``ext.discovery.checks`` and ``.levels``).
"""
from __future__ import annotations

import typing as t

from domain.discovery.facts import Root
from domain.discovery.match import View
from domain.discovery.rules import Condition, DiscoveryRules
from domain.discovery.tree import under
from domain.globs import glob_match

STANDARD = "standard"


def _check_table(rules: DiscoveryRules, view: View, roots: tuple[Root, ...]) -> dict[str, list[dict[str, t.Any]]]:
    """Per check, one row per code root (or one row for the repository for a global check)."""
    lines = dict(view.facts.closed_world)
    table: dict[str, list[dict[str, t.Any]]] = {}
    for check in rules.checks:
        files = [p for p in view.paths if any(glob_match(g, p) for g in check.markers)]
        scopes = [r.path for r in roots] if check.scope == "per-root" else ["."]
        rows = []
        for scope in scopes:
            inside = [p for p in files if under(scope, p)] if check.scope == "per-root" else files
            proofs = [(p, lines.get(p, 0)) for p in inside]
            rows.append({
                "root": scope,
                "files": [{"path": p, "closed_world_lines": n} for p, n in proofs[:5]],
                "file_count": len(inside),
                "closed_world_lines": sum(n for _, n in proofs),
                "closed_world": any(n > 0 for _, n in proofs),
            })
        table[check.id] = rows
    return table


def _condition(c: Condition, table: dict[str, list[dict[str, t.Any]]], roots: tuple[Root, ...],
               facets: frozenset[str]) -> dict[str, t.Any]:
    detail: dict[str, t.Any] = {"check": c.check, "closed_world": c.closed_world, "roots_every": c.roots_every,
                                "when_facet": c.when_facet}
    if c.when_facet is not None and c.when_facet not in facets:
        return {**detail, "ok": True, "skipped": True, "message": f"{c.check}: not required, facet {c.when_facet} is not proposed"}
    rows = table.get(c.check, [])

    def ok_row(row: dict[str, t.Any]) -> bool:
        return bool(row["closed_world"] if c.closed_world else row["file_count"] > 0)

    good = sum(1 for r in rows if ok_row(r))
    if c.roots_every:
        ok = bool(roots) and bool(rows) and good == len(rows)
    else:
        ok = good > 0
    files = sum(r["file_count"] for r in rows)
    what = "closed-world proof" if c.closed_world else "files"
    if c.roots_every or (rows and len(rows) > 1):
        message = f"{c.check}: {what} in {good} of {len(rows)} roots"
    else:
        message = f"{c.check}: {'found' if ok else 'no ' + what}"
    return {**detail, "ok": ok, "skipped": False, "roots_with": good, "roots_total": len(rows), "files": files,
            "message": message}


def decide_level(rules: DiscoveryRules, view: View, roots: tuple[Root, ...],
                 facets: frozenset[str]) -> tuple[str, dict[str, t.Any]]:
    """The first level rule that holds, top to bottom, and the evidence table check x root."""
    table = _check_table(rules, view, roots)
    evaluated: list[dict[str, t.Any]] = []
    chosen: str | None = None
    for rule in rules.levels:
        all_d = [_condition(c, table, roots, facets) for c in rule.all]
        any_d = [_condition(c, table, roots, facets) for c in rule.any]
        held = all(d["ok"] for d in all_d) and (not any_d or any(d["ok"] for d in any_d))
        failed = [d["message"] for d in all_d if not d["ok"]]
        if any_d and not any(d["ok"] for d in any_d):
            failed.append("none of: " + "; ".join(d["message"] for d in any_d))
        evaluated.append({"level": rule.level, "held": held, "all": all_d, "any": any_d, "failed": failed})
        if held and chosen is None:
            chosen = rule.level
            break
    level = chosen or STANDARD
    reasons = [f"{e['level']} not held: " + "; ".join(e["failed"]) for e in evaluated if not e["held"]]
    if chosen is None:
        reasons.append("no level rule held: the default level is used")
    lines = dict(view.facts.closed_world)
    root_view = []
    for root in roots:
        checks_by_id: dict[str, dict[str, list[str]]] = {}
        for check in rules.checks:
            inside = sorted(p for p in view.paths if any(glob_match(g, p) for g in check.markers)
                            and (check.scope == "global" or under(root.path, p)))
            checks_by_id[check.id] = {"files": inside,
                                      "closed_world_files": [p for p in inside if lines.get(p, 0) > 0]}
        root_view.append({"path": root.path, "checks": checks_by_id})
    return level, {"level": level, "roots": root_view, "table": [{"check": c.id, "kind": c.kind, "scope": c.scope, "rows": table[c.id]}
                                             for c in rules.checks],
                   "rules": evaluated, "reasons": reasons, "reason": "; ".join(reasons) or f"{level} holds"}
