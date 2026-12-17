"""Import the catalogue of ``dev-rules`` as an immutable, versioned snapshot (DESIGN 3.1, "Імпорт").

The version of the catalogue is the SHA of its commit. A repeat of the same SHA changes nothing; a new SHA appends a
version and never touches the versions of any project (a project pins its version explicitly).
"""
from __future__ import annotations

import dataclasses
from collections import Counter
from typing import Any

from domain.catalogue import Catalogue, diff, parse_catalogue
from ports.catalogue import CatalogueSource, CatalogueStore, Clock, NewVersion


class DirtyTree(Exception):
    """The catalogue working tree has uncommitted changes: the SHA would not describe what is on disk."""


class HeadMismatch(Exception):
    """The catalogue is at another commit than the one requested."""

    def __init__(self, requested: str, head: str):
        super().__init__(f"catalogue HEAD is {head}, requested {requested}")
        self.requested, self.head = requested, head


def _counts(rule_count: int, levels: dict[str, int], removed: int) -> dict[str, Any]:
    return {"rules": rule_count, "levels": levels, "removed": removed}


def _meta(cat: Catalogue, raw: dict[str, Any], removed: list[str]) -> dict[str, Any]:
    return {
        "profiles": [dataclasses.asdict(p) for p in cat.profiles],
        "approaches": [dataclasses.asdict(a) for a in cat.approaches],
        "approach_semantics": cat.approach_semantics,
        "dimensions": [dataclasses.asdict(d) for d in cat.dimensions],
        "facets": [dataclasses.asdict(f) for f in cat.facets],
        "facet_semantics": cat.facet_semantics,
        "areas": cat.extra.get("areas", []),
        "removed": removed,
        "index": raw,  # the raw index: lets a later version be compared with this one without a second source
    }


def import_catalogue(source: CatalogueSource, store: CatalogueStore, clock: Clock, expected_sha: str,
                     dirty: bool = False) -> dict[str, Any]:
    """Returns ``{version_id, created, counts, warnings}``.

    Raises ``HeadMismatch``, ``DirtyTree``, ``ports.catalogue.SourceError`` or ``domain.catalogue.CatalogueError``;
    in every such case nothing is written.
    """
    head = source.head_sha()
    if head != expected_sha:
        raise HeadMismatch(expected_sha, head)
    if dirty or not source.is_clean():
        raise DirtyTree("the catalogue working tree is not clean; commit or stash the changes first")
    existing = store.find(head)
    if existing is not None:
        return {"version_id": existing.id, "created": False,
                "counts": _counts(existing.rule_count, existing.levels, len(existing.removed)),
                "warnings": list(existing.warnings)}
    raw = source.read_index(head)  # the commit that was checked, whatever HEAD becomes meanwhile
    cat, warnings = parse_catalogue(raw, lambda ref: source.doc_exists(ref, head))
    removed: list[str] = []
    previous_raw = store.latest_index()
    if previous_raw is not None:
        previous, _ = parse_catalogue(previous_raw, lambda _ref: True)  # already validated when it was imported
        removed = diff(previous, cat)["removed"]
    levels = Counter(r.level for r in cat.rules)
    levels_out = {lv: levels.get(lv, 0) for lv in cat.levels}
    kinds = Counter(k for r in cat.rules for k in r.check_kinds)
    version_id = store.add(NewVersion(
        sha=head, imported_at=clock.now().isoformat(), rule_count=len(cat.rules), levels=levels_out,
        kinds=dict(sorted(kinds.items())), warnings=list(warnings),
        rules=[(r.id, r.hash, dataclasses.asdict(r)) for r in cat.rules], meta=_meta(cat, raw, removed)))
    return {"version_id": version_id, "created": True, "counts": _counts(len(cat.rules), levels_out, len(removed)),
            "warnings": list(warnings)}
