"""Path helpers of discovery: the tree without ignored paths, extensions, directory prefixes."""
from __future__ import annotations

from domain.discovery.rules import DiscoveryRules
from domain.globs import glob_match


def ext_of(path: str) -> str:
    """The lower-case extension with its dot (``.py``), or ``""``. A leading dot of a hidden file is not one."""
    name = path.rsplit("/", 1)[-1]
    i = name.rfind(".")
    return name[i:].lower() if i > 0 else ""


def under(root: str, path: str) -> bool:
    return root == "." or path.startswith(root + "/")


def dir_prefixes(path: str) -> list[str]:
    parts = path.split("/")[:-1]
    return ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


def is_ignored(rules: DiscoveryRules | None, path: str) -> bool:
    return rules is not None and any(glob_match(g, path) for g in rules.ignore)


def is_content_ignored(rules: DiscoveryRules | None, path: str) -> bool:
    return rules is not None and any(glob_match(g, path) for g in rules.content_ignore)


def visible_paths(paths: tuple[str, ...], rules: DiscoveryRules | None) -> tuple[str, ...]:
    """Sorted distinct paths minus ``ignore``."""
    return tuple(sorted(p for p in set(paths) if not is_ignored(rules, p)))
