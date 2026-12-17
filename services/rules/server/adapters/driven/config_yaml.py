"""Service settings from rules.yaml (in git, no secrets). A bad field stops the service and names the field."""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    "retention": {"raw_days": 30, "runs_per_branch": 200},
    "ingest": {"max_bytes": 20971520, "mcp_max_bytes": 1048576},
}
DISCOVERY_DEFAULTS: dict[str, Any] = {
    "enabled": True, "poll_s": 300, "keep": 200, "max_file_bytes": 1048576, "max_grep_files": 500,
    "author_commits": 200, "max_failed_attempts": 3, "stack_file": "/discovery/stack.yaml",
    "secret_excludes_file": "/codeintel/secret-excludes.txt", "worklog_projects_file": "/codeintel/worklog-projects.yaml",
    "structure": {"enabled": True, "bindings_file": "/discovery/bindings.yaml", "graph_url": "http://graph:8811/mcp",
                  "graph_limit": 2000}}


@dataclass(frozen=True)
class StructureConfig:
    """The structure step of discovery (DESIGN 15): imports of the commit, evaluators, the usage matrix from the graph."""

    enabled: bool = True
    bindings_file: str = "/discovery/bindings.yaml"
    graph_url: str = "http://graph:8811/mcp"
    graph_limit: int = 2000  # rows of the graph answer; an answer of exactly this many is reported as truncated


@dataclass(frozen=True)
class DiscoveryConfig:
    enabled: bool
    poll_s: int
    keep: int
    max_file_bytes: int
    max_grep_files: int
    author_commits: int
    max_failed_attempts: int
    stack_file: str
    secret_excludes_file: str
    worklog_projects_file: str
    structure: StructureConfig = StructureConfig()


@dataclass(frozen=True)
class Config:
    raw_days: int
    runs_per_branch: int
    ingest_max_bytes: int
    mcp_max_bytes: int
    discovery: DiscoveryConfig | None = None  # None: there is no `discovery` block, discovery is off


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _section(data: dict[str, Any], name: str, allowed: set[str]) -> dict[str, Any]:
    value = data.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"{name}: must be a mapping")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ValueError(f"{name}.{unknown[0]}: unknown key")
    return value


def _positive_int(section: dict[str, Any], section_name: str, field: str) -> int:
    value = section.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{section_name}.{field}: must be a positive integer")
    return value


def _discovery(raw: Any) -> DiscoveryConfig:
    """The ``discovery`` block (DESIGN 13.7). Present means on unless ``enabled: false``; ``poll_s: 0`` stops the poller."""
    if not isinstance(raw, dict):
        raise ValueError("discovery: must be a mapping")
    section = _section({"discovery": _merge(DISCOVERY_DEFAULTS, raw)}, "discovery", set(DISCOVERY_DEFAULTS))
    enabled = section["enabled"]
    if not isinstance(enabled, bool):
        raise ValueError("discovery.enabled: must be true or false")
    poll = section["poll_s"]
    if isinstance(poll, bool) or not isinstance(poll, int) or poll < 0:
        raise ValueError("discovery.poll_s: must be an integer >= 0")
    for name in ("stack_file", "secret_excludes_file", "worklog_projects_file"):
        if not isinstance(section[name], str) or not section[name]:
            raise ValueError(f"discovery.{name}: must be a path")
    st = section["structure"]
    if not isinstance(st, dict) or set(st) - set(DISCOVERY_DEFAULTS["structure"]):
        raise ValueError("discovery.structure: must be a mapping with enabled, bindings_file, graph_url and graph_limit")
    if not isinstance(st["enabled"], bool):
        raise ValueError("discovery.structure.enabled: must be true or false")
    for name in ("bindings_file", "graph_url"):
        if not isinstance(st[name], str) or not st[name]:
            raise ValueError(f"discovery.structure.{name}: must be a non-empty string")
    structure = StructureConfig(enabled=st["enabled"], bindings_file=st["bindings_file"], graph_url=st["graph_url"],
                                graph_limit=_positive_int(st, "discovery.structure", "graph_limit"))
    return DiscoveryConfig(
        enabled=enabled, poll_s=poll, keep=_positive_int(section, "discovery", "keep"),
        max_file_bytes=_positive_int(section, "discovery", "max_file_bytes"),
        max_grep_files=_positive_int(section, "discovery", "max_grep_files"),
        author_commits=_positive_int(section, "discovery", "author_commits"),
        max_failed_attempts=_positive_int(section, "discovery", "max_failed_attempts"), stack_file=section["stack_file"],
        secret_excludes_file=section["secret_excludes_file"], worklog_projects_file=section["worklog_projects_file"], structure=structure)


def parse_config(data: Any, *, require_catalogue_path: bool = False) -> Config:
    """Validate a rules.yaml-shaped mapping merged over the defaults."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("rules.yaml: top level must be a mapping")
    unknown = sorted(set(data) - {"catalogue", "retention", "ingest", "discovery"})
    if unknown:
        raise ValueError(f"{unknown[0]}: unknown top-level key")
    if "catalogue" in data or require_catalogue_path:
        catalogue = _section(data, "catalogue", {"path"})
        path = catalogue.get("path")
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("catalogue.path: must be an absolute path")
    merged = _merge(DEFAULTS, {k: v for k, v in data.items() if k not in ("catalogue", "discovery")})
    retention = _section(merged, "retention", {"raw_days", "runs_per_branch"})
    ingest = _section(merged, "ingest", {"max_bytes", "mcp_max_bytes"})
    return Config(
        raw_days=_positive_int(retention, "retention", "raw_days"),
        runs_per_branch=_positive_int(retention, "retention", "runs_per_branch"),
        ingest_max_bytes=_positive_int(ingest, "ingest", "max_bytes"),
        mcp_max_bytes=_positive_int(ingest, "ingest", "mcp_max_bytes"),
        discovery=_discovery(data["discovery"]) if "discovery" in data else None,
    )


def load_raw_config(path: str) -> dict[str, Any]:
    """Read rules.yaml and validate it (including catalogue.path); returns the raw mapping."""
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    parse_config(raw, require_catalogue_path=True)
    return dict(raw)
