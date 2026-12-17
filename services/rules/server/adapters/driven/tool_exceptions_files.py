"""Reads the exception files of the guards from the overlay (mounted read-only as ``/guards``): a dependency-cruiser
baseline (JSON) and an import-linter config (``ignore_imports`` of every contract)."""
from __future__ import annotations

import configparser
import json
import os

from domain.tool_exceptions import ToolExceptionSet
from ports.runs import ToolExceptionsUnavailable

_PREFIX = "guards/"


class GuardFiles:
    def __init__(self, guards_dir: str):
        self._dir = guards_dir

    def load(self, source: str, fmt: str) -> ToolExceptionSet:
        """``source`` is ``guards/<path>`` of the mapping. Raises ``ToolExceptionsUnavailable``: a missing or broken file is
        a visible problem of the mapping, not an empty list."""
        if not source.startswith(_PREFIX) or ".." in source.split("/"):
            raise ToolExceptionsUnavailable(f"{source}: not a file under guards/")
        path = os.path.join(self._dir, source[len(_PREFIX):])
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            raise ToolExceptionsUnavailable(f"{source}: cannot be read ({type(exc).__name__})") from exc
        if fmt == "depcruise-baseline":
            return _baseline(source, text)
        if fmt == "importlinter-ignore":
            return _ignore_imports(source, text)
        raise ToolExceptionsUnavailable(f"{source}: unknown exception format {fmt!r}")


def _baseline(source: str, text: str) -> ToolExceptionSet:
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ToolExceptionsUnavailable(f"{source}: not valid JSON") from exc
    if not isinstance(doc, list):
        raise ToolExceptionsUnavailable(f"{source}: a dependency-cruiser baseline is a JSON list")
    entries: set[tuple[str, str, str]] = set()
    for item in doc:
        rule = item.get("rule") if isinstance(item, dict) else None
        if not isinstance(item, dict) or not isinstance(rule, dict) or not all(
                isinstance(v, str) for v in (item.get("from"), item.get("to"), rule.get("name"))):
            raise ToolExceptionsUnavailable(f"{source}: an entry has no from, to and rule.name")
        entries.add((item["from"], item["to"], rule["name"]))
    return ToolExceptionSet(baseline=frozenset(entries))


def _ignore_imports(source: str, text: str) -> ToolExceptionSet:
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",), comment_prefixes=("#", ";"))
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise ToolExceptionsUnavailable(f"{source}: not a valid import-linter config ({type(exc).__name__})") from exc
    ignored: dict[str, tuple[str, ...]] = {}
    for section in parser.sections():
        if not section.startswith("importlinter:contract:"):
            continue
        name = parser.get(section, "name", fallback=section.rsplit(":", 1)[-1]).strip()
        lines = tuple(line.strip() for line in parser.get(section, "ignore_imports", fallback="").splitlines()
                      if line.strip() and not line.strip().startswith(("#", ";")))
        if lines:
            ignored[name] = lines
    return ToolExceptionSet(ignored=ignored)
