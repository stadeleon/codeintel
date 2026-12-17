"""Ports of the catalogue import: where the catalogue comes from, where versions are kept, what time it is."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


class SourceError(Exception):
    """The catalogue repository is missing or unreadable."""


@dataclass(frozen=True)
class StoredVersion:
    id: int
    sha: str
    imported_at: str
    rule_count: int
    levels: dict[str, int]
    removed: tuple[str, ...]
    warnings: tuple[str, ...]
    kinds: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class NewVersion:
    """Everything one immutable catalogue version consists of."""

    sha: str
    imported_at: str
    rule_count: int
    levels: dict[str, int]
    kinds: dict[str, int]
    warnings: list[str]
    rules: list[tuple[str, str, dict[str, Any]]]  # (rule id, hash, body)
    meta: dict[str, Any] = field(default_factory=dict)  # version_meta key -> JSON-able value


class CatalogueSource(Protocol):
    def head_sha(self) -> str:
        """Commit the catalogue is at; the version of the catalogue IS this SHA."""
        ...

    def is_clean(self) -> bool:
        """True when the working tree has no uncommitted changes."""
        ...

    def read_index(self, rev: str | None = None) -> dict[str, Any]:
        """The committed ``rules/index.yaml`` of commit ``rev`` (the SHA ``head_sha()`` returned) as a mapping."""
        ...

    def doc_exists(self, ref: str, rev: str | None = None) -> bool:
        """True when the file named by a ``doc`` reference (``path#anchor``) exists at commit ``rev``."""
        ...


class CatalogueStore(Protocol):
    def find(self, sha: str) -> StoredVersion | None: ...

    def latest_index(self) -> dict[str, Any] | None:
        """The raw index of the most recently imported version, or None."""
        ...

    def latest_version_id(self) -> int | None: ...

    def index_of(self, version_id: int) -> dict[str, Any] | None:
        """The raw index of one stored version, or None when there is no such version."""
        ...

    def add(self, version: NewVersion) -> int:
        """Append a version (never updates or deletes); returns its id."""
        ...

    def versions(self) -> list[StoredVersion]: ...

    def rules_of(self, version_id: int) -> list[dict[str, Any]]: ...

    def rule_history(self, rule_id: str) -> list[dict[str, Any]]: ...

    def version_count(self) -> int: ...


class Clock(Protocol):
    def now(self) -> datetime:
        """Timezone-aware UTC time."""
        ...
