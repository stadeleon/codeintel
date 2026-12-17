"""Reading discovery: the history, one record with its evidence, the status for agents. Nothing here writes."""
from __future__ import annotations

from typing import Any

from application.settings import SettingsService
from application.structure_queries import StructureQueries
from ports.discovery import DiscoveryRecord, DiscoveryStore
from ports.projects import UnknownProject

_EFFECT_OF_KIND = {"discovery-initial": "written", "discovery-auto": "applied", "apply-discovery": "taken by the owner",
                   "reset-to-discovery": "reset by the owner"}


def record_dict(r: DiscoveryRecord, *, full: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": r.id, "commit": r.commit, "branch": r.branch, "catalogue_version": r.catalogue_version,
        "engine_version": r.engine_version, "trigger": r.trigger, "status": r.status, "proposal": r.proposal,
        "proposal_hash": r.proposal_hash, "error": r.error, "duration_ms": r.duration_ms, "started_at": r.started_at,
        "finished_at": r.finished_at}
    if full:
        out["evidence"] = r.evidence
        out["stack"] = r.stack
    return out


def evidence_summary(evidence: dict[str, Any] | None) -> dict[str, Any]:
    """Counts only: how many values of each dimension were proposed of how many looked at, and why the level is what it is."""
    if not evidence:
        return {}
    by_dim: dict[str, dict[str, int]] = {}
    for entry in evidence.get("entries", []):
        dim = by_dim.setdefault(entry["dimension"], {"proposed": 0, "total": 0})
        dim["total"] += 1
        dim["proposed"] += 1 if entry.get("proposed") else 0
    level = evidence.get("level", {})
    return {"dimensions": by_dim, "profile_fallback": bool(evidence.get("profile", {}).get("fallback")),
            "level_reason": level.get("reason"), "roots": [r["path"] for r in evidence.get("roots", [])],
            "notes": evidence.get("notes", [])}


class DiscoveryQueries:
    def __init__(self, *, projects: Any, store: DiscoveryStore, settings: SettingsService,
                 structure: StructureQueries | None = None):
        self._projects, self._store, self._settings = projects, store, settings
        self.structure = structure  # the structure block, the host part and the stack decisions (DESIGN 15); optional

    def _require(self, project: str) -> None:
        known = self._projects()
        if project not in known:
            raise UnknownProject(project, list(known))

    def _effects(self, project: str) -> dict[int, str]:
        """What each record did to the settings, from the history rows that point at it."""
        out: dict[int, str] = {}
        for row in self._settings.history(project):
            if row.get("discovery_id") is not None and row["kind"] in _EFFECT_OF_KIND:
                out.setdefault(int(row["discovery_id"]), _EFFECT_OF_KIND[row["kind"]])
        return out

    def _effect(self, project: str, r: DiscoveryRecord, effects: dict[int, str], pending_id: int | None) -> str:
        if r.status != "ok":
            return "failed"
        if r.id in effects:
            return effects[int(r.id or 0)]
        return "waits for the owner" if r.id == pending_id else "unchanged"

    def history(self, project: str, limit: int = 50) -> dict[str, Any]:
        self._require(project)
        state = self._settings.get(project)
        effects = self._effects(project)
        pending_id = state.pending["discovery_id"] if state.pending else None
        return {"discoveries": [{**record_dict(r, full=False), "effect": self._effect(project, r, effects, pending_id)}
                                for r in self._store.list_discoveries(project, max(1, min(limit, 500)))]}

    def get(self, project: str, discovery_id: int) -> dict[str, Any]:
        self._require(project)
        r = self._store.get_discovery(project, discovery_id)
        if r is None:
            raise LookupError(f"discovery {discovery_id} does not exist in project {project!r}")
        state = self._settings.get(project)
        out = {**record_dict(r, full=True),
               "effect": self._effect(project, r, self._effects(project),
                                      state.pending["discovery_id"] if state.pending else None)}
        if self.structure is not None:
            out["structure"] = self.structure.block(project, r, full=True)
            out["stack_decisions"] = {k: {"status": d.status, "reason": d.reason, "at": d.at}
                                      for k, d in self.structure.decisions(project).items()}
        return out

    def status(self, project: str, discovery_id: int | None = None) -> dict[str, Any]:
        """For agents: the record (the latest one when no id), a short evidence, and what settings it led to."""
        self._require(project)
        state = self._settings.get(project)
        r = self._store.get_discovery(project, discovery_id) if discovery_id is not None \
            else self._store.latest_discovery(project, status=None)
        if r is None:
            return {"project": project, "discovery": None, "set_by": state.set_by, "pending": state.pending}
        full = self._store.get_discovery(project, r.id) if r.id is not None else None
        return {"project": project,
                "discovery": {**record_dict(r, full=False),
                              "evidence_summary": evidence_summary(full.evidence if full else None)},
                "set_by": state.set_by, "pending": state.pending,
                **({"structure": self.structure.block(project, full, full=False)} if self.structure and full else {})}
