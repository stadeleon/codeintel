"""Code roots (DESIGN 13.4 step 2): directories with a manifest and enough source files; a nested root does not count."""
from __future__ import annotations

from domain.discovery.facts import Root, StackConfig
from domain.discovery.rules import CodeRoots
from domain.discovery.tree import dir_prefixes, ext_of, under
from domain.globs import glob_match


def code_roots(paths: tuple[str, ...], rules: CodeRoots, stack: StackConfig) -> tuple[Root, ...]:
    """``paths`` are already free of ignored ones. A root is the directory of a manifest holding at least
    ``min_source_files`` source files (files whose extension has a language); the outermost one wins."""
    candidates: set[str] = set()
    for path in paths:
        base = path.rsplit("/", 1)[-1]
        if any(glob_match(g, base) for g in rules.manifests):
            candidates.add(path.rsplit("/", 1)[0] if "/" in path else ".")
    counts = dict.fromkeys(candidates, 0)
    for path in paths:
        if ext_of(path) in stack.languages:
            if "." in counts:
                counts["."] += 1
            for d in dir_prefixes(path):
                if d in counts:
                    counts[d] += 1
    kept = sorted(d for d, n in counts.items() if n >= rules.min_source_files)
    out: list[Root] = []
    for d in kept:
        if not any(o.path != d and under(o.path, d) for o in out):  # kept is sorted: an outer root comes first
            out.append(Root(path=d, source_files=counts[d]))
    return tuple(out)
