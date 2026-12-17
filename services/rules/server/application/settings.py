"""Settings of a project: profile, approaches, process, facets, level, pinned catalogue version, exceptions.

Two writers exist (DESIGN 13.8). The owner, on the page, writes with ``save`` and ``upgrade_catalogue`` (``set_by =
owner``) and takes over what discovery found with ``apply_discovery`` and ``reset_to_discovery``. Discovery itself writes
only through ``application.discover`` under the rule of ``application.discovery_rule``. There is no agent-facing entry
point to this module. Every change is recorded in the history as before -> after.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from domain.applicability import UNCONFIRMED, Selection
from domain.discovery.merge import Doc, merge
from domain.overrides import Override, OverrideRow, validate_override
from application.discovery_rule import pending_change, selection_doc, selection_from_proposal
from ports.catalogue import Clock
from ports.discovery import DiscoveryRecord, DiscoveryStore, SettingsMutation, SettingsRow
from ports.projects import ProjectStore


class _Store(ProjectStore, DiscoveryStore, Protocol):
    """The per-project store is both: settings and the discovery records live in the same file."""


@dataclass(frozen=True)
class SettingsState:
    selection: Selection
    catalogue_version: int | None
    confirmed: bool  # kept for compatibility: ``set_by != "none"``
    overrides: list[OverrideRow]
    set_by: str = "none"  # owner | discovery | none (no row: discovery has not run, is off or fails)
    discovery_id: int | None = None  # the base: the record the values were last taken from
    discovery_commit: str | None = None
    discovery_at: str | None = None
    pending: dict[str, Any] | None = field(default=None)  # what discovery sees that the owner has not taken yet


def selection_to_dict(selection: Selection, catalogue_version: int | None = None) -> dict[str, Any]:
    return {"profile": selection.profile, "approaches": sorted(selection.approaches),
            "facets": sorted(selection.facets),
            "dims": {k: sorted(v) for k, v in sorted(selection.dims.items())},
            "level": selection.level, "catalogue_version": catalogue_version}


class SettingsService:
    def __init__(self, store: _Store, clock: Clock):
        self._store = store
        self._clock = clock

    def _now(self) -> str:
        return self._clock.now().isoformat()

    def get(self, project: str) -> SettingsState:
        stored = self._store.read_settings(project)
        overrides = self._store.list_overrides(project)
        if stored is None:  # discovery has not set anything (DESIGN 12 A4, 13.8)
            return SettingsState(UNCONFIRMED, None, False, overrides, set_by="none")
        base = self._store.get_discovery(project, stored.discovery_id) if stored.discovery_id is not None else None
        pending: dict[str, Any] | None = None
        if stored.set_by == "owner":
            latest = self._store.latest_discovery(project)
            if latest is not None and latest.proposal is not None and (base is None or base.id != latest.id):
                base_doc = base.proposal if base else None
                changes = pending_change(base_doc, latest.proposal, stored.selection)
                if changes is not None:
                    pending = {"discovery_id": latest.id, "commit": latest.commit, "at": latest.finished_at,
                               "base_discovery_id": base.id if base else None,
                               "base_commit": base.commit if base else None, "base": base_doc,
                               "found": latest.proposal, "current": selection_doc(stored.selection),
                               "changes": changes}
        return SettingsState(stored.selection, stored.catalogue_version, True, overrides, set_by=stored.set_by,
                             discovery_id=stored.discovery_id, discovery_commit=base.commit if base else None,
                             discovery_at=base.finished_at if base else None, pending=pending)

    def save(self, project: str, selection: Selection, catalogue_version: int) -> None:
        stored = self._store.read_settings(project)
        before = (selection_to_dict(stored.selection, stored.catalogue_version) if stored
                  else selection_to_dict(UNCONFIRMED, None))
        self._store.save_settings(project, selection, catalogue_version, self._now(), before,
                                  selection_to_dict(selection, catalogue_version))

    def upgrade_catalogue(self, project: str, version: int) -> None:
        stored = self._store.read_settings(project)
        if stored is None:
            raise ValueError("the settings are not confirmed yet: save them before pinning a catalogue version")
        self._store.set_catalogue_version(project, version, self._now(),
                                          selection_to_dict(stored.selection, stored.catalogue_version),
                                          selection_to_dict(stored.selection, version))

    # ---- the two owner actions on what discovery found (DESIGN 13.8) -----------------------------------
    def apply_discovery(self, project: str, discovery_id: int) -> None:
        """Three-way merge: only the changes ``B -> P`` are laid over the owner's values. ``LookupError`` (409) when the id
        is not the latest successful record (the owner saw a stale difference) or there is nothing to apply (nothing is
        written and the base does not move). The row and the latest record are read inside the write transaction."""
        def change(row: SettingsRow | None, latest: DiscoveryRecord | None) -> SettingsMutation:
            if latest is None or latest.proposal is None or latest.id is None:
                raise LookupError("there is no successful discovery of this project yet")
            if latest.id != discovery_id:
                raise LookupError(f"discovery {discovery_id} is not the latest one (it is {latest.id}): reload the page")
            if row is None:
                raise LookupError("the settings are not set yet: use reset to the proposal of discovery")
            if pending_change(row.base, latest.proposal, row.selection) is None:
                raise LookupError("there is nothing to apply: discovery sees no change that you have not taken")
            merged: Doc = merge(row.base, latest.proposal, selection_doc(row.selection))
            selection = selection_from_proposal(merged)
            return SettingsMutation(
                selection=selection, catalogue_version=row.catalogue_version or latest.catalogue_version or 0, set_by="owner",
                discovery_id=latest.id,
                history={"kind": "apply-discovery", "by": "page", "commit": latest.commit, "discovery_id": latest.id,
                         "before": selection_to_dict(row.selection, row.catalogue_version),
                         "after": selection_to_dict(selection, row.catalogue_version)})
        self._store.mutate_settings(project, change, self._now())

    def reset_to_discovery(self, project: str) -> None:
        """Replace the settings with the latest successful proposal (read inside the write transaction, so a reset racing a
        new record takes the newest); ``set_by = discovery`` again, so the next commits apply by themselves. Exceptions stay.
        ``LookupError`` (409) when there is no record."""
        def change(row: SettingsRow | None, latest: DiscoveryRecord | None) -> SettingsMutation:
            if latest is None or latest.proposal is None or latest.id is None:
                raise LookupError("there is no successful discovery of this project yet")
            selection = selection_from_proposal(latest.proposal)
            version = latest.catalogue_version or 0
            return SettingsMutation(
                selection=selection, catalogue_version=version, set_by="discovery", discovery_id=latest.id,
                history={"kind": "reset-to-discovery", "by": "page", "commit": latest.commit, "discovery_id": latest.id,
                         "before": (selection_to_dict(row.selection, row.catalogue_version) if row
                                    else selection_to_dict(UNCONFIRMED, None)),
                         "after": selection_to_dict(selection, version)})
        self._store.mutate_settings(project, change, self._now())

    def add_override(self, project: str, override: Override) -> int:
        validate_override(override)
        return self._store.add_override(project, override, self._now())

    def delete_override(self, project: str, override_id: int) -> None:
        self._store.delete_override(project, override_id)

    def history(self, project: str) -> list[dict[str, Any]]:
        return self._store.history(project)

    def reset_results(self, project: str) -> None:
        self._store.reset_results(project, self._now())
