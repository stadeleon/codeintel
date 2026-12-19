"""The matrix "directory -> directory" (DESIGN 15.2): in every cell two numbers. ``imports`` — import statements of the
commit (exact); ``uses`` — references of the code graph (a weight, may describe another commit). A cell against the
direction of the layers is marked. Pure and deterministic: the same inputs give the same JSON.

A directory is folded by ITS ROLE: a file of a bounded context stands for the whole context directory (so ``web/src/contexts/x``
and ``server/contexts/x`` are the same level for every layout), any other file is cut to ``depth`` directories below its code
root. An import that goes against the layers INSIDE one context has no cell between two directories; it makes the cell of the
context with itself (the diagonal), which is marked against and counts only such imports. ``via_surface`` is the number of imports of
a cell that go to files with the role of surface: when all of them do, the larger ``uses`` is the weight of references that pass
through the re-exports of that surface, not a violation.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from domain.discovery.structure import (COMPOSITION_ROOT, SHARED, SURFACE, TESTING, TOOLING, low_kind_breach, FileClass, ImportEdge, LayerModel, StructureSpec,
                                        classify, edge_allowed)


def fold_dir(directory: str, root: str | None, depth: int) -> str:
    """``directory`` cut to ``depth`` directories below its code root (a shorter one stays as it is)."""
    parts = [p for p in directory.split("/") if p]
    base = 0 if root in (None, ".") else len(root.split("/"))
    return "/".join(parts[:base + depth]) or "."


def graph_fold_depth(roots: Iterable[str], depth: int) -> int:
    """The depth, counted from the repository top, at which the graph query folds: deep enough for every root."""
    return max([(0 if r == "." else len(r.split("/"))) for r in roots] or [0]) + depth


def _against(a: FileClass, b: FileClass, model: LayerModel | None) -> bool:
    """The same decision as the layer-direction evaluator, so that the matrix and the findings never disagree."""
    if model is None or a.kind == TESTING or b.kind == TESTING:
        return False
    if b.kind == COMPOSITION_ROOT:
        return a.kind != COMPOSITION_ROOT
    if a.kind == COMPOSITION_ROOT or b.kind in (SHARED, TOOLING):
        return False
    if a.kind in (SHARED, TOOLING):
        return low_kind_breach(a, b, model) is not None  # the lowest kinds: the evaluator asks the same function
    if a.layer is None or b.layer is None or a.root != b.root or a.context != b.context or a.layer == b.layer:
        return False
    allowed = model.allowed.get(a.layer, ())
    return "*" not in allowed and b.layer not in allowed


def _folded(directory: str, cls: FileClass, depth: int) -> str:
    return cls.context if cls.context is not None else fold_dir(directory, cls.root, depth)


def build_matrix(spec: StructureSpec, roots: tuple[str, ...], classes: Mapping[str, FileClass],
                 edges: Iterable[ImportEdge], model: LayerModel | None,
                 uses: Mapping[tuple[str, str], int] | None, depth: int | None = None,
                 excepted: Callable[[str, str], bool] | None = None) -> dict[str, Any]:
    """``uses`` is None when the graph gave nothing (the cells then carry only ``imports``)."""
    depth = depth or spec.matrix_depth
    cells: dict[tuple[str, str], dict[str, Any]] = {}

    def cell(src: str, dst: str, a: FileClass, b: FileClass) -> dict[str, Any]:
        return cells.setdefault((src, dst), {"from": src, "to": dst, "root": a.root, "imports": 0, "uses": 0,
                                             "via_surface": 0, "against": False})

    for e in edges:
        a, b = classes.get(e.from_path), classes.get(e.to_path)
        if a is None or b is None or a.kind == TESTING or b.kind == TESTING:
            continue
        allowed = edge_allowed(spec.allow, e.from_path, e.to_path, e.type_only)
        src = _folded(e.from_path.rsplit("/", 1)[0] if "/" in e.from_path else ".", a, depth)
        dst = _folded(e.to_path.rsplit("/", 1)[0] if "/" in e.to_path else ".", b, depth)
        against = not allowed and _against(a, b, model)  # some import of the cell is against, and no allowance of the project covers it
        waived = against and excepted is not None and excepted(e.from_path, e.to_path)  # the project's own guard excepts it
        if waived:
            against = False
        if src != dst:
            c = cell(src, dst, a, b)
            c["imports"] += 1
            c["via_surface"] += 1 if b.kind == SURFACE else 0
            c["against"] = c["against"] or against
        elif against or waived:  # a violation inside one context: the diagonal cell carries only such imports
            c = cell(src, dst, a, b)
            c["imports"] += 1
            c["against"] = c["against"] or against
        if waived:
            cell(src, dst, a, b)["excepted"] = cells[(src, dst)].get("excepted", 0) + 1  # the key exists only when non-zero
    if uses:
        for (src_dir, dst_dir), n in sorted(uses.items()):
            a, b = classify(src_dir + "/x", roots, spec, model), classify(dst_dir + "/x", roots, spec, model)
            if a.kind == TESTING or b.kind == TESTING or a.root is None or b.root is None:
                continue
            src, dst = _folded(src_dir, a, depth), _folded(dst_dir, b, depth)
            if src != dst:
                cell(src, dst, a, b)["uses"] += n
    rows = sorted(cells.values(), key=lambda c: (str(c["root"]), c["from"], c["to"]))
    return {"depth": depth, "roots": sorted(roots), "cells": rows,
            "against": [c for c in rows if c["against"]], "has_uses": uses is not None}
