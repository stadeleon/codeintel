"""What the owner does on the pages: save settings, preview a change, add or delete exceptions, pin a catalogue
version, delete results. Only the HTTP adapter (the page) reaches this module; agents have no door to it."""
from __future__ import annotations

from typing import Any

from application.catalogues import CatalogueCache
from application.queries import Queries, settings_dict
from application.settings import SettingsService
from domain.applicability import Selection, preview
from domain.catalogue import LEVELS, Catalogue
from domain.overrides import Override, validate_override


class BadInput(Exception):
    """A value the page sent is not acceptable (HTTP 422); ``field`` names it."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field, self.message = field, message


class Refused(Exception):
    """The action is refused with an HTTP-like status (400, 409)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _names(body: dict[str, Any], key: str) -> list[str]:
    value = body[key]
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise BadInput(key, f"{key} must be a list of strings")
    return value


class ProjectAdmin:
    def __init__(self, *, queries: Queries, settings: SettingsService, catalogues: CatalogueCache):
        self._q, self._settings, self._catalogues = queries, settings, catalogues

    # ---- reading ------------------------------------------------------------------------------------------
    def view(self, project: str) -> dict[str, Any]:
        self._q.require_project(project)
        state = self._settings.get(project)
        catalogue = self._catalogues.label(state.catalogue_version)
        return {**settings_dict(state, catalogue), "overrides": self._q.overrides_of(state),
                "history": self._settings.history(project)}

    def snapshot(self, project: str) -> dict[str, Any]:
        """The settings as a plain document (the YAML snapshot of ``GET settings.yaml``)."""
        self._q.require_project(project)
        s = settings_dict(self._settings.get(project))
        return {"profile": s["profile"], "approaches": s["approaches"], "facets": s["facets"], "dims": s["dims"],
                "level": s["level"], "catalogue_version": s["catalogue_version"],
                "overrides": [{k: o[k] for k in ("rule_id", "action", "severity", "paths", "reason")}
                              for o in self._q.overrides_of(self._settings.get(project))]}

    # ---- validation ---------------------------------------------------------------------------------------
    def _catalogue(self, project: str, body: dict[str, Any] | None = None) -> tuple[int, Catalogue]:
        version = body.get("catalogue_version") if body else None
        if version is not None:
            if isinstance(version, bool) or not isinstance(version, int):
                raise BadInput("catalogue_version", "catalogue_version must be an integer")
            try:
                return version, self._catalogues.get(version)
            except LookupError as exc:
                raise BadInput("catalogue_version", str(exc)) from exc
        pinned, catalogue, _state = self._q.catalogue_of(project)
        if pinned is None or catalogue is None:
            raise Refused(409, "no catalogue version is imported yet; import the catalogue first")
        return pinned, catalogue

    def _selection(self, body: Any, catalogue: Catalogue) -> Selection:
        if not isinstance(body, dict):
            raise BadInput("body", "the body must be a JSON object")
        for key in ("profile", "approaches", "facets", "dims", "level"):
            if key not in body:
                raise BadInput(key, f"{key} is required")
        profile, level = body["profile"], body["level"]
        if profile not in {p.id for p in catalogue.profiles}:
            raise BadInput("profile", f"unknown profile {profile!r}")
        if level not in LEVELS:
            raise BadInput("level", f"level must be one of {', '.join(LEVELS)}")
        approaches = _names(body, "approaches")
        for a in approaches:
            if a not in {x.id for x in catalogue.approaches}:
                raise BadInput("approaches", f"unknown approach {a!r}")
        facets = _names(body, "facets")
        for f in facets:
            if f not in {x.id for x in catalogue.facets}:
                raise BadInput("facets", f"unknown facet {f!r}")
        raw_dims = body["dims"]
        if not isinstance(raw_dims, dict):
            raise BadInput("dims", "dims must be an object dimension -> list of values")
        known = {d.id: {v.id for v in d.values} for d in catalogue.dimensions}
        dims: dict[str, frozenset[str]] = {}
        for name, values in raw_dims.items():
            if name not in known:
                raise BadInput("dims", f"unknown dimension {name!r}")
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise BadInput("dims", f"dims.{name} must be a list of strings")
            for v in values:
                if v not in known[name]:
                    raise BadInput("dims", f"unknown value {v!r} of dimension {name!r}")
            dims[name] = frozenset(values)
        return Selection(profile=profile, approaches=frozenset(approaches), facets=frozenset(facets), dims=dims,
                         level=level)

    # ---- changing -----------------------------------------------------------------------------------------
    def save(self, project: str, body: Any) -> dict[str, Any]:
        self._q.require_project(project)
        version, catalogue = self._catalogue(project, body if isinstance(body, dict) else None)
        self._settings.save(project, self._selection(body, catalogue), version)
        return self.view(project)

    def preview(self, project: str, body: Any) -> dict[str, Any]:
        """What saving would change. Writes nothing."""
        self._q.require_project(project)
        _version, catalogue = self._catalogue(project, body if isinstance(body, dict) else None)
        new = self._selection(body, catalogue)
        state = self._settings.get(project)
        return preview(catalogue, state.selection, new, [o.as_override() for o in state.overrides],
                       self._q.failing_rules(project))

    def add_override(self, project: str, body: Any) -> dict[str, Any]:
        self._q.require_project(project)
        if not isinstance(body, dict):
            raise BadInput("body", "the body must be a JSON object")
        _version, catalogue = self._catalogue(project)
        paths = body.get("paths", [])
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            raise BadInput("paths", "paths must be a list of strings")
        rule_id = body.get("rule_id")
        if rule_id not in {r.id for r in catalogue.rules}:
            raise BadInput("rule_id", f"unknown rule {rule_id!r}")
        override = Override(rule_id=rule_id, action=str(body.get("action")), severity=body.get("severity"),
                            paths=tuple(paths), reason=body.get("reason") if isinstance(body.get("reason"), str) else "")
        try:
            validate_override(override)
            return {"id": self._settings.add_override(project, override)}
        except ValueError as exc:
            field = str(exc).split(":", 1)[0].removeprefix("override.")
            raise BadInput(field, str(exc)) from exc

    def delete_override(self, project: str, override_id: int) -> None:
        self._q.require_project(project)
        self._settings.delete_override(project, override_id)

    def upgrade(self, project: str, body: Any) -> dict[str, Any]:
        self._q.require_project(project)
        version = body.get("version") if isinstance(body, dict) else None
        if isinstance(version, bool) or not isinstance(version, int):
            raise BadInput("version", "version is required and must be an integer")
        try:
            self._catalogues.get(version)
            self._settings.upgrade_catalogue(project, version)
        except LookupError as exc:
            raise BadInput("version", str(exc)) from exc
        except ValueError as exc:
            raise Refused(409, str(exc)) from exc
        return self.view(project)

    def apply_discovery(self, project: str, body: Any) -> dict[str, Any]:
        """Take what discovery sees on top of the owner's values (three-way merge). 409 when the id is stale."""
        self._q.require_project(project)
        discovery_id = body.get("discovery_id") if isinstance(body, dict) else None
        if isinstance(discovery_id, bool) or not isinstance(discovery_id, int):
            raise BadInput("discovery_id", "discovery_id is required and must be an integer")
        try:
            self._settings.apply_discovery(project, discovery_id)
        except LookupError as exc:
            raise Refused(409, str(exc)) from exc
        return self.view(project)

    def reset_to_discovery(self, project: str) -> dict[str, Any]:
        """Replace the settings with the latest proposal of discovery; discovery owns the row again. 409 without one."""
        self._q.require_project(project)
        try:
            self._settings.reset_to_discovery(project)
        except LookupError as exc:
            raise Refused(409, str(exc)) from exc
        return self.view(project)

    def delete_results(self, project: str, body: Any) -> dict[str, Any]:
        self._q.require_project(project)
        if not isinstance(body, dict) or body.get("confirm") != project:
            raise Refused(400, f"to delete the results type the project key {project!r} in `confirm`")
        self._settings.reset_results(project)
        return {"ok": True}
