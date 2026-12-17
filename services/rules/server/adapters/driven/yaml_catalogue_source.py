"""The catalogue of ``dev-rules`` as a source: the committed ``rules/index.yaml`` of a git working tree."""
from __future__ import annotations

from typing import Any

import yaml

from adapters.driven.git_tree import GitTree
from domain.catalogue import CatalogueError

INDEX_PATH = "rules/index.yaml"


class YamlCatalogueSource:
    def __init__(self, tree: GitTree):
        self._tree = tree

    def head_sha(self) -> str:
        return self._tree.head()

    def is_clean(self) -> bool:
        return self._tree.is_clean()

    def read_index(self, rev: str | None = None) -> dict[str, Any]:
        """The index of commit ``rev`` (HEAD when none is given): the importer passes the SHA it checked."""
        try:
            data = yaml.safe_load(self._tree.show(INDEX_PATH, rev or "HEAD"))
        except yaml.YAMLError as exc:
            raise CatalogueError([(INDEX_PATH, f"not valid YAML: {exc}")]) from exc
        if not isinstance(data, dict):
            raise CatalogueError([(INDEX_PATH, "the top level must be a mapping")])
        return data

    def doc_exists(self, ref: str, rev: str | None = None) -> bool:
        return self._tree.exists(ref.split("#", 1)[0], rev or "HEAD")
