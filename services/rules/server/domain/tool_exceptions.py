"""Exceptions a tool's own file holds (DESIGN 15.5): a dependency-cruiser baseline, import-linter ``ignore_imports``.

They are files of the overlay git, changed by a commit. They are NOT an owner's override (an override is a decision of
the owner on the page, which an agent cannot make): a finding that a baseline lists is stored with the reason and is not
counted as critical or a remark. Pure: the adapter reads the files, this module only matches and compares.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

Baseline = frozenset[tuple[str, str, str]]  # (from, to, rule name) of a dependency-cruiser known violation


@dataclass(frozen=True)
class ToolExceptionSet:
    baseline: Baseline = frozenset()
    ignored: dict[str, tuple[str, ...]] = field(default_factory=dict)  # import-linter: contract name -> ignore_imports lines

    def listing(self) -> list[str]:
        """The exceptions as text lines, for the Settings page (sorted: the same file gives the same text)."""
        out = [f"{rule}: {frm} -> {to}" for frm, to, rule in sorted(self.baseline)]
        for name in sorted(self.ignored):
            out.extend(f"{name}: {line}" for line in self.ignored[name])
        return out


def is_excepted(exceptions: ToolExceptionSet, path: str | None, target: str | None, rule: str) -> bool:
    """Does the baseline list this finding? ``path`` is as the report names it (before ``path_prefix``)."""
    return path is not None and target is not None and (path, target, rule) in exceptions.baseline


def reconcile_ignored(exceptions: ToolExceptionSet, reported: dict[str, int], contracts: list[str]) -> list[str]:
    """Compare the ``ignore_imports`` lists of the file with the ``(N ignored imports)`` of the tool's output.

    A line with a wildcard expands to any number of imports, so with wildcards the tool must see at least as many imports as
    there are plain lines (and some, when the list is not empty); without wildcards the numbers are equal. A contract the
    file lists but the output does not have means a renamed or removed contract. Returns one message per mismatch."""
    problems: list[str] = []
    for name in sorted(exceptions.ignored):
        if name not in contracts:
            problems.append(f"the exception list names contract {name!r}, which the report does not have")
            continue
        lines = exceptions.ignored[name]
        plain = sum(1 for line in lines if "*" not in line)
        seen = reported.get(name, 0)
        if (plain == len(lines) and seen != len(lines)) or (plain < len(lines) and (seen < plain or seen == 0)):
            problems.append(f"contract {name!r}: the file lists {len(lines)} ignored import(s), the tool reports {seen}")
    for name in sorted(reported):
        if reported[name] > 0 and not exceptions.ignored.get(name):
            problems.append(f"contract {name!r}: the tool ignores {reported[name]} import(s) that the file does not list")
    return problems


def module_match(expression: str, module: str) -> bool:
    """Does an import-linter module expression match a module (both slash-separated here, ``a/b/c``)?

    Semantics are those of import-linter (grimp ``ModuleExpression``), not of a path glob: a wildcard replaces a WHOLE module
    name; ``*`` is exactly one name; ``**`` is ONE OR MORE names (never zero: ``app.**.models`` does not match ``app.models``
    and ``app.**`` does not match ``app``). Sources: https://import-linter.readthedocs.io/en/latest/contract_types/ (section
    "Wildcards": ``*`` "without including subpackages", ``**`` "includes subpackages too"; the docs do not say whether ``**``
    may be empty) and the grimp matcher, whose pattern is ``ONE_OR_MANY_MODULE_NAMES_PATTERN`` and whose unit tests have
    ``foo.**`` not matching ``foo`` and ``**.foo`` not matching ``foo`` (github.com/seddonym/grimp,
    rust/src/module_expressions.rs). A part such as ``foo*`` is no valid expression and matches nothing."""
    return _match_names(tuple(expression.split("/")), tuple(module.split("/")))


def _match_names(pattern: tuple[str, ...], names: tuple[str, ...]) -> bool:
    if not pattern:
        return not names
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        return any(_match_names(rest, names[i:]) for i in range(1, len(names) + 1))
    if not names:
        return False
    if head == "*":
        return _match_names(rest, names[1:])
    return "*" not in head and head == names[0] and _match_names(rest, names[1:])


def _module_of(path: str) -> str | None:
    """A Python file as the module name import-linter uses (``a/b/c.py`` -> ``a/b/c``; a package ``__init__`` is the package)."""
    if not path.endswith(".py"):
        return None
    stem = path[:-3]
    return stem[: -len("/__init__")] if stem.endswith("/__init__") else stem


def edge_exception(exceptions: ToolExceptionSet, fmt: str, prefix: str, rules_of: Callable[[str], list[str]], rule_id: str,
                   path: str, target: str) -> bool:
    """Does the project's own guard except this IMPORT that an evaluator found (DESIGN 15.5)? The exception counts only when it is
    for a check (a contract, a dependency-cruiser rule) that the mapping ties to ``rule_id``: ``rules_of(name)`` gives the rules
    of a tool check name. ``path`` and ``target`` are repository paths; ``prefix`` is the ``path_prefix`` of the suite (the
    tool saw the files without it). Wildcards of an ``ignore_imports`` line follow ``module_match`` (``*`` one name, ``**`` one or more)."""
    if prefix and not (path.startswith(prefix) and target.startswith(prefix)):
        return False
    src, dst = path[len(prefix):], target[len(prefix):]
    if fmt == "depcruise-baseline":
        return any(frm == src and to == dst and rule_id in rules_of(name) for frm, to, name in exceptions.baseline)
    if fmt == "importlinter-ignore":
        a, b = _module_of(src), _module_of(dst)
        if a is None or b is None:
            return False
        for name, lines in exceptions.ignored.items():
            if rule_id not in rules_of(name):
                continue
            for line in lines:
                left, sep, right = (part.strip() for part in line.partition("->"))
                if sep and module_match(left.replace(".", "/"), a) and module_match(right.replace(".", "/"), b):
                    return True
    return False
