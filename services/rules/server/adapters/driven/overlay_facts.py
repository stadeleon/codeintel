"""Facts of the overlay about a project: blocks of the registry (graph, docs, serena) and the services that know it.

The registry blocks come with the project (``ProjectRef.registry_blocks``); the worklog keys are read from the mounted
``services/worklog/projects.yaml`` (no secrets there: only the keys of the projects are used).
"""
from __future__ import annotations

from collections.abc import Callable

import yaml

from ports.projects import ProjectRef


class OverlayFactsFromFiles:
    def __init__(self, projects: Callable[[], dict[str, ProjectRef]], worklog_projects_file: str | None):
        self._projects = projects
        self._worklog_file = worklog_projects_file

    def registry_blocks(self, project: str) -> frozenset[str]:
        ref = self._projects().get(project)
        return frozenset(ref.registry_blocks) if ref else frozenset()

    def overlay_services(self, project: str) -> frozenset[str]:
        found: set[str] = set()
        if self._worklog_file:
            try:
                with open(self._worklog_file, encoding="utf-8") as fh:
                    data = yaml.safe_load(fh)
            except (OSError, yaml.YAMLError):
                data = None
            projects = data.get("projects") if isinstance(data, dict) else None
            if isinstance(projects, dict) and project in projects:
                found.add("worklog")
        return frozenset(found)
