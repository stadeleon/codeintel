"""Ports for projects: the registry (read-only, owned by the overlay) and the per-project store."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from domain.applicability import Selection
from domain.overrides import Override, OverrideRow



@dataclass(frozen=True)
class ProjectRef:
    """A project as the overlay registry describes it. Identity comes from the registry only."""

    key: str
    title: str
    repo_path: str
    branch: str
    languages: tuple[str, ...]
    registry_blocks: tuple[str, ...] = ()  # graph | docs | serena: the blocks the overlay registry has for the project


class Registry(Protocol):
    def load(self, path: str) -> dict[str, ProjectRef]:
        """Return projects by key; an invalid registry raises ValueError naming the field."""
        ...


@dataclass(frozen=True)
class StoredSettings:
    selection: Selection
    catalogue_version: int | None
    set_by: str = "owner"  # who wrote the row last: owner | discovery
    discovery_id: int | None = None  # the discovery record the values were last taken from (the base)


class ProjectStore(Protocol):
    """One independent store per registry project. An unknown project raises ``ValueError`` listing the keys."""

    def read_settings(self, project: str) -> StoredSettings | None: ...

    def save_settings(self, project: str, selection: Selection, catalogue_version: int, at: str,
                      before: dict[str, Any], after: dict[str, Any]) -> None:
        """Replace the settings and append a ``settings`` history row, in one transaction."""
        ...

    def set_catalogue_version(self, project: str, version: int, at: str, before: dict[str, Any],
                              after: dict[str, Any]) -> None: ...

    def write_settings(self, project: str, selection: Selection, catalogue_version: int, *, set_by: str,
                       discovery_id: int | None, at: str, history: dict[str, Any]) -> None:
        """Replace the values with ``set_by`` and the base ``discovery_id``; log ``history`` (kind, by, commit,
        discovery_id, before, after) in the same transaction."""
        ...

    def add_override(self, project: str, override: Override, at: str) -> int: ...

    def delete_override(self, project: str, override_id: int) -> None:
        """Raises ``LookupError`` for an unknown id."""
        ...

    def list_overrides(self, project: str) -> list[OverrideRow]: ...

    def history(self, project: str) -> list[dict[str, Any]]: ...

    def reset_results(self, project: str, at: str) -> None:
        """Copy the database file, delete runs, findings, coverage, recommendations and raw reports, log it."""
        ...

    def close(self) -> None: ...


class UnknownProject(ValueError):
    """The project is not in the registry; the message lists the keys that are."""

    def __init__(self, project: str, known: list[str]):
        super().__init__(f"unknown project {project!r}; known projects: {', '.join(sorted(known))}")
