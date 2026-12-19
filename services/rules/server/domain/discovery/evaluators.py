"""Evaluators of the structure (DESIGN 15.3): pure functions over classified files and IMPORT edges. An evaluator does
not know what a directory is called: roles, layers and their directory names are data (``structure.py``).

Every evaluator answers with a ``RuleResult``: ``evaluated``, ``partial`` (a part of the rule cannot be checked from the
data: say which), or ``not-applicable`` with the reason. A rule that has nothing to evaluate is never "passed".
The output is deterministic: edges and findings are sorted, so the order of the input does not matter.
"""
from __future__ import annotations

import dataclasses
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from domain.discovery.structure import (COMPOSITION_ROOT, SHARED, SURFACE, TESTING, TOOLING, low_kind_breach, Binding, FileClass,
                                        ImportEdge, LayerModel, StructureSpec, Allowance, edge_allowed, glob_hit, layer_dirs)

EVALUATED = "evaluated"
PARTIAL = "partial"
NOT_APPLICABLE = "not-applicable"
NOT_BOUND = "not-bound"  # the rule has no evaluator in the bindings: set by the caller, not by an evaluator
HOST = "host"  # a Semgrep evaluator: it runs on the host, its result arrives with the PUT of the host part


@dataclass(frozen=True)
class StructureFinding:
    path: str | None
    line: int | None
    message: str
    target: str | None = None  # the file an import points at (an edge finding); None when the finding is not about one import


@dataclass(frozen=True)
class RuleResult:
    rule_id: str
    evaluator: str
    state: str
    reason: str | None = None
    checked: int = 0  # edges or files the evaluator looked at
    findings: tuple[StructureFinding, ...] = ()


@dataclass(frozen=True)
class StructureInput:
    roots: tuple[str, ...]
    classes: Mapping[str, FileClass]  # every source file of the commit -> its class
    edges: tuple[ImportEdge, ...]
    model: LayerModel | None
    allow: tuple[Allowance, ...] = ()  # imports the project's own checks allow although the layer table does not


def _sorted_edges(edges: Iterable[ImportEdge]) -> list[ImportEdge]:
    return sorted(edges, key=lambda e: (e.from_path, e.line if e.line is not None else -1, e.to_path))


def _na(binding: Binding, reason: str) -> RuleResult:
    return RuleResult(binding.rule_id, binding.evaluator, NOT_APPLICABLE, reason)


# ---------------------------------------------------------------------------------------------------- layer-direction

def layer_direction(binding: Binding, data: StructureInput) -> RuleResult:
    """An import goes only to a layer the table of the approach allows from the layer of the importer. A layer may always
    import itself. Tests import anything; the composition root imports anything and nobody imports it; the shared kernel
    imports no bounded context."""
    model = data.model
    if model is None:
        return _na(binding, "no selected approach has a layer table in the catalogue")
    if not any(c.layer is not None and c.kind is None for c in data.classes.values()):
        return _na(binding, f"no directory of the project stands for a layer of approach {model.approach}: "
                            "add directory names to layer_aliases of bindings.yaml")
    findings: list[StructureFinding] = []
    checked = 0
    for e in _sorted_edges(data.edges):
        a, b = data.classes.get(e.from_path), data.classes.get(e.to_path)
        if a is None or b is None or a.kind == TESTING or b.kind == TESTING:  # tests import anything; a test file is no layer
            continue
        if b.kind == COMPOSITION_ROOT:
            if a.kind != COMPOSITION_ROOT:
                findings.append(StructureFinding(e.from_path, e.line, f"imports the composition root {e.to_path}", e.to_path))
            checked += 1
            continue
        if a.kind == COMPOSITION_ROOT or b.kind in (SHARED, TOOLING):
            continue
        if a.kind in (SHARED, TOOLING):  # the lowest kinds: one decision, shared with the matrix (structure.low_kind_breach)
            breach = low_kind_breach(a, b, model)
            if breach is not None and not edge_allowed(data.allow, e.from_path, e.to_path, e.type_only):
                findings.append(StructureFinding(e.from_path, e.line, f"{breach} {e.to_path}", e.to_path))
            checked += 1
            continue
        if a.layer is None or b.layer is None or a.root != b.root or a.context != b.context:
            continue
        checked += 1
        allowed = model.allowed.get(a.layer, ())
        if b.layer != a.layer and "*" not in allowed and b.layer not in allowed and not edge_allowed(
                data.allow, e.from_path, e.to_path, e.type_only):
            findings.append(StructureFinding(
                e.from_path, e.line, f"layer {a.layer} imports layer {b.layer} ({e.to_path}); "
                                     f"allowed: {', '.join(allowed) or 'none'}", e.to_path))
    return RuleResult(binding.rule_id, binding.evaluator, EVALUATED, checked=checked, findings=tuple(findings))


# ---------------------------------------------------------------------------------------------------- closed-world

def closed_world(binding: Binding, data: StructureInput, examples: int, ignore: tuple[str, ...] = ()) -> RuleResult:
    """Every source file of a root that has layers lies in exactly one layer or role. One finding per root: the count and the
    first ``examples`` paths (a finding per file would be hundreds of lines about one fact)."""
    loose: dict[str, list[str]] = {}
    layered: set[str] = set()
    for path, c in data.classes.items():
        if c.root is None:
            continue
        if c.layer is not None and c.kind is None:
            layered.add(c.root)
        if c.layer is None and c.kind is None and not glob_hit(ignore, path):
            loose.setdefault(c.root, []).append(path)
    roots = sorted(layered)
    if not roots:
        return _na(binding, "no root of the project has layers: nothing to close")
    findings = []
    for root in roots:
        files = sorted(loose.get(root, []))
        if files:
            shown = ", ".join(files[:examples]) + (" …" if len(files) > examples else "")
            findings.append(StructureFinding(root, None,
                                             f"{len(files)} source file(s) belong to no layer or role: {shown}"))
    return RuleResult(binding.rule_id, binding.evaluator, EVALUATED, checked=len(roots), findings=tuple(findings))


# ---------------------------------------------------------------------------------------------------- public-only

PARTIAL_NOTE = "the arrow map between contexts is not checked: it lives in the project's decisions, not in data"


def _context_edges(data: StructureInput) -> list[tuple[ImportEdge, FileClass, FileClass]]:
    out = []
    for e in _sorted_edges(data.edges):
        a, b = data.classes.get(e.from_path), data.classes.get(e.to_path)
        if (a is not None and b is not None and a.context is not None and b.context is not None
                and a.context != b.context and a.kind != TESTING):
            out.append((e, a, b))
    return out


def public_only(binding: Binding, data: StructureInput) -> RuleResult:
    """An import between two bounded contexts goes only to a file with the role of surface. Partial: which context may
    import which is the arrow map of the project, and it is not in the data."""
    if not any(c.context is not None for c in data.classes.values()):
        return _na(binding, "the project has no bounded contexts")
    pairs = _context_edges(data)
    findings = [StructureFinding(e.from_path, e.line,
                                 f"imports {e.to_path}, which is not the surface of context {b.context}",
                                 e.to_path)
                for e, _a, b in pairs if b.kind != SURFACE]
    return RuleResult(binding.rule_id, binding.evaluator, PARTIAL, reason=PARTIAL_NOTE, checked=len(pairs),
                      findings=tuple(findings))


# ---------------------------------------------------------------------------------------------------- context-acyclic

def _shortest_cycle(start: str, graph: Mapping[str, list[str]]) -> list[str] | None:
    """The shortest cycle through ``start`` (BFS, neighbours in sorted order): ``[start, ..., start]``."""
    prev: dict[str, str | None] = {start: None}
    queue = deque([start])
    while queue:
        cur = queue.popleft()
        for nxt in graph.get(cur, ()):
            if nxt == start:
                back = [cur]
                while prev[back[-1]] is not None:
                    back.append(prev[back[-1]] or "")
                return [*reversed(back), start]
            if nxt not in prev:
                prev[nxt] = cur
                queue.append(nxt)
    return None


def _components(graph: Mapping[str, list[str]]) -> list[list[str]]:
    """Strongly connected components with more than one member (Tarjan, iterative), each sorted, the list sorted."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    out: list[list[str]] = []
    counter = 0
    for root in sorted(graph):
        if root in index:
            continue
        work: list[tuple[str, int]] = [(root, 0)]
        while work:
            cur, i = work.pop()
            if i == 0:
                index[cur] = low[cur] = counter
                counter += 1
                stack.append(cur)
                on_stack.add(cur)
            nbrs = graph.get(cur, [])
            if i < len(nbrs):
                work.append((cur, i + 1))
                nxt = nbrs[i]
                if nxt not in index:
                    work.append((nxt, 0))
                elif nxt in on_stack:
                    low[cur] = min(low[cur], index[nxt])
                continue
            if low[cur] == index[cur]:
                comp = []
                while True:
                    top = stack.pop()
                    on_stack.discard(top)
                    comp.append(top)
                    if top == cur:
                        break
                if len(comp) > 1:
                    out.append(sorted(comp))
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[cur])
    return sorted(out)


def context_acyclic(binding: Binding, data: StructureInput) -> RuleResult:
    """The graph "context -> context" built from the imports that go to a surface has no cycle. One finding per cycle
    (the shortest one in each strongly connected component) with the path and the first import of every link."""
    if not any(c.context is not None for c in data.classes.values()):
        return _na(binding, "the project has no bounded contexts")
    first: dict[tuple[str, str], ImportEdge] = {}
    for e, a, b in _context_edges(data):
        if b.kind == SURFACE and a.context is not None and b.context is not None:
            first.setdefault((a.context, b.context), e)
    graph: dict[str, list[str]] = {}
    for src, dst in sorted(first):
        graph.setdefault(src, []).append(dst)
        graph.setdefault(dst, [])
    findings = []
    for comp in _components(graph):
        cycle = _shortest_cycle(comp[0], {n: [m for m in graph[n] if m in comp] for n in comp})
        if cycle is None:
            continue
        links = [first[(cycle[i], cycle[i + 1])] for i in range(len(cycle) - 1)]
        where = "; ".join(f"{cycle[i]} -> {cycle[i + 1]} at {k.from_path}:{k.line}" for i, k in enumerate(links))
        findings.append(StructureFinding(links[0].from_path, links[0].line,
                                         f"cycle between contexts: {' -> '.join(cycle)} ({where})"))
    return RuleResult(binding.rule_id, binding.evaluator, EVALUATED, checked=len(first), findings=tuple(findings))


# ---------------------------------------------------------------------------------------------------- cross-root

def cross_root(binding: Binding, data: StructureInput) -> RuleResult:
    """Code of one service does not import another service's code (an import between two code roots)."""
    if len(data.roots) < 2:
        return _na(binding, "the project has a single code root")
    findings = []
    checked = 0
    for e in _sorted_edges(data.edges):
        a, b = data.classes.get(e.from_path), data.classes.get(e.to_path)
        if a is None or b is None or a.root is None or b.root is None or a.kind == TESTING:
            continue
        checked += 1
        if a.root != b.root:
            findings.append(StructureFinding(e.from_path, e.line, f"imports {e.to_path} of another root {b.root}", e.to_path))
    return RuleResult(binding.rule_id, binding.evaluator, EVALUATED, checked=checked, findings=tuple(findings))


# ---------------------------------------------------------------------------------------------------- all of them

def evaluate_all(spec: StructureSpec, data: StructureInput) -> list[RuleResult]:
    """One result per binding, in the order of the bindings. A Semgrep binding is ``host``: its run comes from the host."""
    if not data.allow and spec.allow:
        data = dataclasses.replace(data, allow=spec.allow)
    results: list[RuleResult] = []
    for b in spec.bindings:
        if b.evaluator == "layer-direction":
            results.append(layer_direction(b, data))
        elif b.evaluator == "closed-world":
            results.append(closed_world(b, data, spec.closed_world_examples, spec.closed_world_ignore))
        elif b.evaluator == "public-only":
            results.append(public_only(b, data))
        elif b.evaluator == "context-acyclic":
            results.append(context_acyclic(b, data))
        elif b.evaluator == "cross-root":
            results.append(cross_root(b, data))
        else:
            results.append(_host_rule(b, data))
    return results


def _host_rule(binding: Binding, data: StructureInput) -> RuleResult:
    """A Semgrep evaluator with a ``scope_layer`` scans the directories of that layer (names resolved from the approach and its
    aliases). A commit with no such directory has nothing for it to scan: that is not applicable, not an unmeasured scan."""
    layer = binding.scope_layer
    if binding.evaluator == "semgrep" and layer:
        if not any(c.layer == layer and c.kind is None for c in data.classes.values()):
            names = ", ".join(layer_dirs(data.model, layer)) or f"the approach has no layer {layer}"
            return _na(binding, f"the commit has no directory of the layer {layer} ({names})")
    return RuleResult(binding.rule_id, binding.evaluator, HOST, "runs on the host (discover.sh)")
