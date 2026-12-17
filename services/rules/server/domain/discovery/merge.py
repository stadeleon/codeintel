"""Three-way merge of the owner's settings with a new discovery (DESIGN 13.8) and the difference of two proposals.

A proposal is the plain mapping ``{profile, approaches, dims: {dim: [values]}, facets, level}``. ``base`` is the
proposal the settings last took values from, ``proposal`` the new one, ``current`` what the settings hold now.
"""
from __future__ import annotations

import typing as t

Doc = dict[str, t.Any]
_SETS = ("approaches", "facets")


def _set_merge(base: t.Iterable[str], found: t.Iterable[str], current: t.Iterable[str]) -> list[str]:
    b, f = set(base), set(found)
    return sorted((set(current) | (f - b)) - (b - f))


def merge(base: Doc | None, proposal: Doc, current: Doc) -> Doc:
    """Only the changes ``base -> proposal`` are laid over ``current``; the rest of the owner's edits stays.
    A missing base counts as an empty one, so every value of the proposal is a change."""
    b: Doc = base or {"profile": None, "approaches": [], "facets": [], "dims": {}, "level": None}
    out: Doc = {
        "profile": proposal["profile"] if proposal["profile"] != b.get("profile") else current["profile"],
        "level": proposal["level"] if proposal["level"] != b.get("level") else current["level"],
    }
    for key in _SETS:
        out[key] = _set_merge(b.get(key, []), proposal.get(key, []), current.get(key, []))
    dims: dict[str, list[str]] = {}
    names = sorted(set(b.get("dims", {})) | set(proposal.get("dims", {})) | set(current.get("dims", {})))
    for name in names:
        dims[name] = _set_merge(b.get("dims", {}).get(name, []), proposal.get("dims", {}).get(name, []),
                                current.get("dims", {}).get(name, []))
    out["dims"] = dims
    return out


def difference(base: Doc | None, proposal: Doc) -> Doc | None:
    """What ``proposal`` changes against ``base``; None when nothing."""
    b: Doc = base or {"profile": None, "approaches": [], "facets": [], "dims": {}, "level": None}
    out: Doc = {}
    for key in ("profile", "level"):
        if proposal[key] != b.get(key):
            out[key] = {"from": b.get(key), "to": proposal[key]}
    for key in _SETS:
        added = sorted(set(proposal.get(key, [])) - set(b.get(key, [])))
        removed = sorted(set(b.get(key, [])) - set(proposal.get(key, [])))
        if added or removed:
            out[key] = {"added": added, "removed": removed}
    dims: Doc = {}
    for name in sorted(set(b.get("dims", {})) | set(proposal.get("dims", {}))):
        added = sorted(set(proposal.get("dims", {}).get(name, [])) - set(b.get("dims", {}).get(name, [])))
        removed = sorted(set(b.get("dims", {}).get(name, [])) - set(proposal.get("dims", {}).get(name, [])))
        if added or removed:
            dims[name] = {"added": added, "removed": removed}
    if dims:
        out["dims"] = dims
    return out or None
