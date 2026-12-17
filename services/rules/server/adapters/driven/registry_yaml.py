"""Reads the overlay project registry (codeintel-projects.yaml). Mounted read-only; never written."""
from __future__ import annotations

import re
from typing import Any

import yaml

from ports.projects import ProjectRef

_KEY = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_LANGUAGE_BY_INDEXER = {"scip-python": "python", "scip-go": "go", "scip-typescript": "typescript"}


def _languages(project: dict[str, Any]) -> tuple[str, ...]:
    graph = project.get("graph")
    services = graph.get("services", []) if isinstance(graph, dict) else []
    found: list[str] = []
    for service in services:
        lang = _LANGUAGE_BY_INDEXER.get(str(service.get("indexer", ""))) if isinstance(service, dict) else None
        if lang and lang not in found:
            found.append(lang)
    return tuple(found)


def parse_registry(data: Any) -> dict[str, ProjectRef]:
    if not isinstance(data, dict) or not isinstance(data.get("projects"), dict) or not data["projects"]:
        raise ValueError("projects: must be a non-empty mapping")
    result: dict[str, ProjectRef] = {}
    for key, body in data["projects"].items():
        if not isinstance(key, str) or not _KEY.match(key):
            raise ValueError(f"projects.{key}: invalid project key")
        if not isinstance(body, dict):
            raise ValueError(f"projects.{key}: must be a mapping")
        for field in ("title", "repo_path", "branch"):
            if not isinstance(body.get(field), str) or not body[field]:
                raise ValueError(f"projects.{key}.{field}: must be a non-empty string")
        result[key] = ProjectRef(key=key, title=body["title"], repo_path=body["repo_path"],
                                 branch=body["branch"], languages=_languages(body),
                                 registry_blocks=tuple(b for b in ("graph", "docs", "serena")
                                                       if isinstance(body.get(b), dict) and body[b]))
    return result


class YamlRegistry:
    def load(self, path: str) -> dict[str, ProjectRef]:
        with open(path, encoding="utf-8") as fh:
            return parse_registry(yaml.safe_load(fh))
