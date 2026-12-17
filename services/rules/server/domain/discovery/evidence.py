"""Helpers of the evidence document: the canonical text of plain data, its digest and the fixed number of examples.

``canonical`` is written by hand instead of ``json``: the discovery domain stays free of serialisation modules, and the
text is the same for the same data on every run (keys in the order given, no spaces).
"""
from __future__ import annotations

import hashlib
import typing as t

MAX_EXAMPLES = 5


def first_examples(items: t.Iterable[str]) -> tuple[str, ...]:
    """The first five distinct items in alphabetical order (the evidence must not depend on the input order)."""
    return tuple(sorted(set(items))[:MAX_EXAMPLES])


def _quote(text: str) -> str:
    out = ['"']
    for ch in text:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def canonical(value: t.Any) -> str:
    """A deterministic text of plain data: dict (insertion order), list, tuple, str, int, float, bool, None, set."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _quote(value)
    if isinstance(value, dict):
        return "{" + ",".join(f"{_quote(str(k))}:{canonical(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (set, frozenset)):
        return "[" + ",".join(sorted(canonical(v) for v in value)) + "]"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical(v) for v in value) + "]"
    raise TypeError(f"not plain data: {type(value).__name__}")


def digest(value: t.Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()
