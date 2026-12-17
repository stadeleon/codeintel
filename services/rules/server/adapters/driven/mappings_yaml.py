"""``mappings/<project>.yaml`` — which check belongs to which rule. Mounted read-only; a project without a file has an
empty mapping."""
from __future__ import annotations

import os

import yaml

from domain.mapping import Mapping, parse_mapping


class MappingsYaml:
    def __init__(self, mappings_dir: str):
        self._dir = mappings_dir

    def load(self, key: str) -> Mapping:
        path = os.path.join(self._dir, f"{key}.yaml")
        if not os.path.isfile(path):
            return Mapping(project=key)
        try:
            with open(path, encoding="utf-8") as fh:
                data = yaml.safe_load(fh)
        except yaml.YAMLError as exc:
            raise ValueError(f"{key}.yaml: not valid YAML ({exc})") from exc
        return parse_mapping(data, key)
