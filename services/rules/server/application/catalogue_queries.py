"""Reading the catalogue: versions, the rules of a version, one rule with its history. Nothing here writes."""
from __future__ import annotations

from typing import Any

from application.catalogues import CatalogueCache
from domain.catalogue import Catalogue
from ports.catalogue import CatalogueStore, StoredVersion


def _version(v: StoredVersion) -> dict[str, Any]:
    return {"id": v.id, "sha": v.sha, "rule_count": v.rule_count, "levels": v.levels, "imported_at": v.imported_at,
            "removed": list(v.removed), "warnings": list(v.warnings)}


def _row(body: dict[str, Any]) -> dict[str, Any]:
    ext = body.get("ext") or {}
    return {"id": body["id"], "title": body["title"], "level": body["level"], "severity": body["severity"],
            "check_kinds": body["check_kinds"], "area": ext.get("area"), "profiles": body["profiles"],
            "approaches": body["approaches"], "facets": body["facets"],
            "process": (body.get("dims") or {}).get("process", []), "optional": body["optional"],
            "doc": body.get("doc"), "group": ext.get("group")}


def taxonomy(catalogue: Catalogue) -> dict[str, Any]:
    """What the filters and the settings form choose from: levels, profiles, approaches, facets, dimensions."""
    return {
        "levels": list(catalogue.levels),
        "profiles": [{"id": p.id, "title": p.title, "extends": p.extends} for p in catalogue.profiles],
        "approaches": [{"id": a.id, "title": a.title} for a in catalogue.approaches],
        "approach_semantics": catalogue.approach_semantics,
        "facets": [{"id": f.id, "title": f.title} for f in catalogue.facets],
        "facet_semantics": catalogue.facet_semantics,
        "dimensions": [{"id": d.id, "semantics": d.semantics,
                         "values": [{"id": v.id, "title": v.title} for v in d.values]}
                        for d in catalogue.dimensions],
    }


def groups_of(catalogue: Catalogue) -> dict[str, Any]:
    """The tabs of the catalogue page: groups with their areas, and the areas (title, group, rule count, file)."""
    return {"groups": [{"id": g["id"], "title": g.get("title"), "areas": list(g.get("areas") or [])}
                       for g in catalogue.extra.get("groups") or []],
            "areas": [{"id": a.get("id"), "title": a.get("title"), "group": a.get("group"),
                       "rule_count": a.get("rule_count"), "file": a.get("file")} for a in catalogue.extra.get("areas") or []
                      if isinstance(a, dict)]}


class CatalogueQueries:
    def __init__(self, store: CatalogueStore, cache: CatalogueCache):
        self._store, self._cache = store, cache

    def info(self) -> dict[str, Any]:
        versions = self._store.versions()
        latest = self._cache.get(versions[-1].id) if versions else None
        return {"versions": [_version(v) for v in versions], "latest": versions[-1].id if versions else None,
                "kinds": versions[-1].kinds if versions else {},
                **(groups_of(latest) if latest is not None else {"groups": [], "areas": []})}

    def listing(self, version_id: int | None = None) -> dict[str, Any]:
        """Versions and the rules of one version (the latest by default). ``LookupError`` for an unknown version."""
        versions = self._store.versions()
        if not versions:
            return {"versions": [], "version": None, "rules": [], "taxonomy": None, "groups": [], "areas": []}
        chosen = next((v for v in versions if v.id == (version_id if version_id is not None else versions[-1].id)),
                      None)
        if chosen is None:
            raise LookupError(f"catalogue version {version_id} does not exist")
        return {"versions": [_version(v) for v in versions], "version": _version(chosen),
                "rules": [_row(b) for b in self._store.rules_of(chosen.id)],
                "taxonomy": taxonomy(self._cache.get(chosen.id)), **groups_of(self._cache.get(chosen.id))}

    def rule(self, rule_id: str, version_id: int | None = None) -> dict[str, Any]:
        """One rule of a version (the latest by default) with its history. ``LookupError`` when it is not there."""
        versions = self._store.versions()
        if not versions:
            raise LookupError("no catalogue version is imported yet")
        wanted = version_id if version_id is not None else versions[-1].id
        if wanted not in {v.id for v in versions}:
            raise LookupError(f"catalogue version {wanted} does not exist")
        body = next((b for b in self._store.rules_of(wanted) if b["id"] == rule_id), None)
        if body is None:
            raise LookupError(f"rule {rule_id} is not in catalogue version {wanted}")
        ext = body.get("ext") or {}
        return {**_row(body), "statement": ext.get("statement"), "remediation": body.get("remediation"),
                "why": body.get("why"), "how": body.get("how"),
                "version": wanted, "history": self._store.rule_history(rule_id)}
