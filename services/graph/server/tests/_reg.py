"""Test registries for projects.py / graph_mcp (no file: projects.parse on a dict)."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import projects  # noqa: E402


def demo_block(**over) -> dict:
    b = {"title": "Demo", "repo_path": "/x/demo-projects/demo-app", "branch": "local",
         "graph": {"services": [{"name": "api", "indexer": "scip-python", "memory": "6g"},
                                {"name": "gateway", "indexer": "scip-go"},
                                {"name": "worker", "indexer": "scip-typescript"},
                                {"name": "frontend", "indexer": "scip-typescript"}],
                   "runtime_readers": "services/graph/runtime-readers.json",
                   "cleanup_registry": "api/tests/cleanup_registry.json", "extra_suites": ["e2e"]},
         "docs": {"library": "demo-docs", "paths": ["docs", "openspec/specs"],
                  "options": "--max-pages 3000 --exclude-pattern '**/*.pdf'", "libraries": ["fastapi@0.162.0"]},
         "serena": {"worktrees": "wt-*"}}
    b.update(over)
    return b


def other_block() -> dict:
    return {"repo_path": "/y/other", "branch": "main",
            "graph": {"services": [{"name": "app", "indexer": "scip-python"}]}}


def data(two: bool = False) -> dict:
    d = {"version": 1, "projects": {"demo": demo_block()}}
    if two:
        d["projects"]["other"] = other_block()
    return d


def registry(two: bool = False):
    return projects.parse(data(two))


def fixture_layout() -> dict:
    """The test layout of the demo project (projects.Project.layout()): the fixture tree under tests/fixture
    is laid out like it (api, gateway, worker, frontend services; e2e as an extra suite)."""
    return registry()[0]["demo"].layout()


def configure_fixture_layout():
    """testedges keeps one module-level layout per process (scip2kuzu, the CLI); tests that call
    testedges.extract/select on the fixture tree set it to the demo project's layout first."""
    import testedges
    return testedges.configure(fixture_layout())
