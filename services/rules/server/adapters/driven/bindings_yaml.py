"""``discovery/bindings.yaml`` (mounted read-only): the evaluators of the structure, the directory names of layers and the
roles of directories (DESIGN 15.3). A missing file means the structure step is off; a broken one is an error naming the field."""
from __future__ import annotations

import os

import yaml

from domain.discovery.structure import StructureSpec, parse_spec


class YamlBindings:
    def __init__(self, path: str):
        self._path = path

    def available(self) -> bool:
        return bool(self._path) and os.path.isfile(self._path)

    def load(self) -> StructureSpec:
        try:
            with open(self._path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
        except OSError as exc:
            raise ValueError(f"bindings: cannot be read ({type(exc).__name__})") from exc
        except yaml.YAMLError as exc:
            raise ValueError(f"bindings: not valid YAML ({exc})") from exc
        return parse_spec(doc)
