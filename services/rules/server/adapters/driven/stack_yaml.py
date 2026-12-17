"""The stack dictionary ``discovery/stack.yaml``: extension -> language, manifest glob -> format, shown frameworks."""
from __future__ import annotations

import hashlib
from typing import Any

import yaml

from adapters.driven.lockfiles import FORMATS
from domain.discovery.facts import StackConfig

ECOSYSTEMS = ("pypi", "npm", "go")


def parse_stack(data: Any) -> StackConfig:
    """Validate the mapping; a bad field raises ``ValueError`` naming it."""
    if not isinstance(data, dict):
        raise ValueError("stack.yaml: top level must be a mapping")
    languages = data.get("languages")
    if not isinstance(languages, dict) or not all(isinstance(k, str) and k.startswith(".") and isinstance(v, str)
                                                  for k, v in languages.items()):
        raise ValueError("languages: must map file extensions (with a dot) to language names")
    manifests = data.get("manifests")
    if not isinstance(manifests, list):
        raise ValueError("manifests: must be a list")
    pairs: list[tuple[str, str]] = []
    for i, item in enumerate(manifests):
        if not isinstance(item, dict) or not isinstance(item.get("glob"), str) or not isinstance(item.get("format"), str):
            raise ValueError(f"manifests[{i}]: must be a mapping with `glob` and `format`")
        if item["format"] not in FORMATS:
            raise ValueError(f"manifests[{i}].format: unknown format {item['format']!r} (one of {', '.join(FORMATS)})")
        pairs.append((item["glob"], item["format"]))
    frameworks = data.get("frameworks")
    if not isinstance(frameworks, dict):
        raise ValueError("frameworks: must be a mapping of ecosystem -> package names")
    shown: dict[str, tuple[str, ...]] = {}
    for eco, names in frameworks.items():
        if eco not in ECOSYSTEMS:
            raise ValueError(f"frameworks.{eco}: unknown ecosystem (one of {', '.join(ECOSYSTEMS)})")
        if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
            raise ValueError(f"frameworks.{eco}: must be a list of package names")
        shown[eco] = tuple(names)
    return StackConfig(languages=dict(languages), manifests=tuple(pairs), frameworks=shown)


class YamlStackSource:
    """Reads the file on every call (a few KB), so an edit is seen by the next discovery without a restart."""

    def __init__(self, path: str):
        self._path = path

    def load(self) -> tuple[StackConfig, str]:
        with open(self._path, "rb") as fh:
            raw = fh.read()
        return parse_stack(yaml.safe_load(raw)), hashlib.sha256(raw).hexdigest()
