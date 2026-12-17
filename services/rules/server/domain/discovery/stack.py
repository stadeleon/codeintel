"""The stack of a commit (DESIGN 13.6): languages by share of source files and frameworks with exact versions."""
from __future__ import annotations

import re
import typing as t

from domain.discovery.facts import PkgDep, Root, StackConfig
from domain.discovery.tree import ext_of, under
from domain.globs import glob_match


def norm_name(ecosystem: str, name: str) -> str:
    """PyPI names compare case-insensitively with ``-``, ``_`` and ``.`` alike (PEP 503); others as they are."""
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "pypi" else name


def language_shares(paths: t.Iterable[str], stack: StackConfig, share_min: float) -> list[dict[str, t.Any]]:
    """Languages with at least ``share_min`` of the source files: ``[{language, files, share}]``, biggest first."""
    counts: dict[str, int] = {}
    for p in paths:
        lang = stack.languages.get(ext_of(p))
        if lang:
            counts[lang] = counts.get(lang, 0) + 1
    total = sum(counts.values())
    rows = [{"language": lang, "files": n, "share": round(n / total, 4)} for lang, n in counts.items()
            if total and n / total >= share_min]
    return sorted(rows, key=lambda r: (-r["files"], r["language"]))


def manifest_files(paths: t.Iterable[str], roots: tuple[Root, ...], stack: StackConfig) -> tuple[tuple[str, str], ...]:
    """Manifests and lock files (``stack.manifests``) that lie under a code root: ``(path, format)``, sorted."""
    out = set()
    for p in paths:
        if not any(under(r.path, p) for r in roots):
            continue
        for glob, fmt in stack.manifests:
            if glob_match(glob, p):
                out.add((p, fmt))
                break
    return tuple(sorted(out))


def collapse_deps(deps: t.Iterable[PkgDep]) -> list[PkgDep]:
    """One entry per (root, ecosystem, package): a lock file (exact) wins over a manifest range."""
    best: dict[tuple[str, str, str], PkgDep] = {}
    for d in sorted(deps, key=lambda x: (x.root, x.ecosystem, norm_name(x.ecosystem, x.name), x.source, x.version)):
        key = (d.root, d.ecosystem, norm_name(d.ecosystem, d.name))
        cur = best.get(key)
        if cur is None or (d.exact and not cur.exact):
            best[key] = d
    return list(best.values())


def build_stack(paths: tuple[str, ...], roots: tuple[Root, ...], deps: t.Iterable[PkgDep], stack: StackConfig,
                share_min: float, manifests: tuple[tuple[str, str], ...]) -> dict[str, t.Any]:
    collapsed = collapse_deps(deps)
    shown = {eco: {norm_name(eco, n) for n in names} for eco, names in stack.frameworks.items()}
    roots_out = []
    for root in roots:
        files = [p for p in paths if under(root.path, p)]
        fws = [{"name": d.name, "ecosystem": d.ecosystem, "version": d.version, "exact": d.exact, "source": d.source}
               for d in collapsed if d.root == root.path and norm_name(d.ecosystem, d.name) in shown.get(d.ecosystem, set())]
        roots_out.append({
            "path": root.path,
            "languages": language_shares(files, stack, share_min),
            "frameworks": sorted(fws, key=lambda f: (f["name"], f["ecosystem"])),
            "manifests": [p for p, _ in manifests if under(root.path, p)],
        })
    return {"roots": roots_out, "languages": language_shares(paths, stack, share_min)}
