"""Parsed catalogue versions, kept in memory: a stored version never changes, so a parsed one never goes stale."""
from __future__ import annotations

from typing import Any

from domain.catalogue import Catalogue, parse_catalogue
from ports.catalogue import CatalogueStore


class CatalogueCache:
    def __init__(self, store: CatalogueStore):
        self._store = store
        self._parsed: dict[int, Catalogue] = {}

    def latest_id(self) -> int | None:
        return self._store.latest_version_id()

    def get(self, version_id: int) -> Catalogue:
        """Raises ``LookupError`` when there is no such version."""
        if version_id not in self._parsed:
            raw = self._store.index_of(version_id)
            if raw is None:
                raise LookupError(f"catalogue version {version_id} does not exist")
            self._parsed[version_id], _ = parse_catalogue(raw, lambda _ref: True)  # validated when imported
        return self._parsed[version_id]

    def label(self, version_id: int | None) -> dict[str, Any] | None:
        """The one description of a version for pages and agents: ``{version, sha, imported_at}``. ``None`` for no pin;
        an id that is not stored (a race with an import) keeps the number with empty ``sha`` and ``imported_at``."""
        if version_id is None:
            return None
        for stored in self._store.versions():
            if stored.id == version_id:
                return {"version": stored.id, "sha": stored.sha, "imported_at": stored.imported_at}
        return {"version": version_id, "sha": None, "imported_at": None}
