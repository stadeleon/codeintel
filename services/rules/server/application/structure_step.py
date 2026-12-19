"""The structure step of discovery (DESIGN 15): after a successful discovery of a commit, read the IMPORTS of that commit,
classify the files, run the evaluators, build the matrix "directory -> directory" (imports from the commit, usage weights from
the code graph) and send the findings of the evaluators as an ordinary run of the suite ``discovery-structure``.

It never touches the settings and never fails a discovery: a problem here is logged and the step is tried again with the
next trigger. It recounts only what changed: new bindings -> everything; a new graph for the same commit -> only the matrix.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
import dataclasses
from dataclasses import dataclass
from typing import Any

from application.catalogues import CatalogueCache
from domain.discovery.evaluators import EVALUATED, PARTIAL, RuleResult, StructureInput, evaluate_all
from domain.discovery.evidence import digest as _digest
from domain.discovery.facts import StackConfig
from domain.discovery.matrix import build_matrix, graph_fold_depth
from domain.discovery.roots import code_roots
from domain.discovery.structure import (StructureSpec, classify_all, layer_dirs, layer_model, root_of, spec_digest, test_files_regex,
                                         with_project_block)
from domain.discovery.tree import ext_of, visible_paths
from domain.mapping import Mapping
from ports.catalogue import Clock
from ports.discovery import (CommitTree, DiscoveryRecord, GraphPort, ImportGraph, StructureRecord, StructureStore)
from ports.projects import ProjectRef

log = logging.getLogger("rules")
STRUCTURE_ENGINE = "5"  # part of the key of an assessment: a change of the algorithm recounts every structure
SUITE = "discovery-structure"
FINDING_PATH_LIMIT = 300  # findings per rule that go into the run (a rule with more is cut and says so)


@dataclass
class StructureStep:
    projects: Callable[[], dict[str, ProjectRef]]
    store: StructureStore
    tree_for: Callable[[str], CommitTree]
    bindings: Any  # an object with load() -> StructureSpec
    scanner: ImportGraph
    graph: GraphPort | None
    graph_limit: int
    mappings: Callable[[str], Mapping]
    catalogues: CatalogueCache
    stack: Callable[[], StackConfig]
    submit: Callable[[str, dict[str, Any], bytes, str], dict[str, Any]]  # (project, meta, report, mapping_hash) -> result
    clock: Clock
    # (project, rule id, importing file, imported file) -> does a guard of the project itself except this import? (DESIGN 15.5)
    excepted: Callable[[str, str, str, str], bool] | None = None
    # project -> digest of the tool exception files used by the mapping ("" when none); part of the structure key (DESIGN 15.5)
    exceptions_digest: Callable[[str], str] | None = None

    def run(self, project: str, record: DiscoveryRecord) -> None:
        """Never raises: the step is an addition to discovery, not a part of it."""
        try:
            self._run(project, record)
        except Exception as exc:
            log.warning("structure step of project %s (discovery %s) failed: %s: %s", project, record.id,
                        type(exc).__name__, str(exc)[:300])

    # ------------------------------------------------------------------------------------------------
    def _spec(self, project: str) -> StructureSpec:
        try:
            block = self.mappings(project).structure
        except ValueError:
            block = None
        return with_project_block(self.bindings.load(), block)

    def _run(self, project: str, record: DiscoveryRecord) -> None:
        if record.status != "ok" or record.id is None or record.commit is None or record.proposal is None:
            return
        spec = self._spec(project)
        digest = spec_digest(spec)
        ex_digest = self.exceptions_digest(project) if self.exceptions_digest is not None else ""
        if ex_digest:  # a new exception line changes which findings are excepted: recount on the next discovery
            digest = _digest({"spec": digest, "exceptions": ex_digest})
        existing = self.store.get_structure(project, record.id)
        info = self.graph.info(project) if self.graph is not None else None
        down = info.failure if info is not None and info.failure else None  # the graph answered nothing, and says why
        if down is not None:
            info = None
        graph_sha = info.sha if info is not None else None
        full = existing is None or existing.engine != STRUCTURE_ENGINE or existing.bindings_sha != digest
        if not full and existing is not None:
            if info is not None and existing.graph_sha == graph_sha and existing.graph_status != "unavailable":
                return  # nothing changed since the last count
            if info is None:  # the graph does not answer: the weights that we have stay, marked stale, and are never dropped
                if existing.graph_status != "unavailable":
                    self._mark_stale(project, existing, down or "the graph does not answer or is not configured")
                return
        t0 = time.monotonic()
        tree = self.tree_for(project)
        catalogue = self.catalogues.get(int(record.catalogue_version or 0))
        stack = self.stack()
        visible = visible_paths(tree.paths(record.commit), catalogue.discovery)
        roots = tuple(r.path for r in code_roots(visible, catalogue.discovery.code_roots, stack)) if catalogue.discovery else ()
        source = tuple(p for p in visible if ext_of(p) in stack.languages and root_of(p, roots) is not None)
        approaches = set(record.proposal.get("approaches", []))
        model = layer_model(catalogue.approaches, approaches, spec)
        scan = self.scanner.scan(tree, record.commit, source, roots)
        classes = classify_all(source, roots, spec, model)
        uses = self.graph.uses(project, graph_fold_depth(roots, spec.matrix_depth), self.graph_limit,
                                                     test_files_regex(spec)) \
            if self.graph is not None and info is not None else None
        measured = uses is not None and uses.status in ("ok", "truncated")
        # A graph that fails NOW must not wipe the weights of a good count: the previous ``uses`` stay in the matrix, marked stale
        # with the reason (DESIGN 15.2), and the matrix is not recomputed from the imports alone.
        prior = existing.matrix if existing is not None and existing.matrix.get("has_uses") else None
        kept = None if measured or prior is None else {(c["from"], c["to"]): int(c["uses"]) for c in prior["cells"] if c["uses"]}
        reason = uses.reason if uses is not None and uses.reason else (down or "the graph does not answer or is not configured")
        layer_rule = next((b.rule_id for b in spec.bindings if b.evaluator == "layer-direction"), None)
        matrix = build_matrix(spec, roots, classes, scan.edges, model, uses.pairs if measured and uses else kept,
                              excepted=(lambda a, b: self.excepted(project, layer_rule, a, b))
                              if self.excepted is not None and layer_rule is not None else None)
        results: list[RuleResult] = []
        run_id: int | None = existing.run_id if existing is not None and not full else None
        excepted: dict[str, int] = {}
        if full:
            results = evaluate_all(spec, StructureInput(roots=roots, classes=classes, edges=scan.edges, model=model, allow=spec.allow))
            run_id, excepted = self._submit(project, record, results, digest)
        evaluators = [_summary(r, excepted.get(r.rule_id, 0)) for r in results] if full else (existing.evaluators if existing else [])
        cut = [f"{r.rule_id}: {len(r.findings)} findings, only the first {FINDING_PATH_LIMIT} went into the run"
               for r in results if len(r.findings) > FINDING_PATH_LIMIT]
        if not full:  # a recount of the matrix only: the evaluators are not rerun, so their cut notes are rebuilt from the kept summaries
            cut = [f"{e['rule_id']}: {FINDING_PATH_LIMIT + int(e['cut'])} findings, only the first {FINDING_PATH_LIMIT} went into the run"
                   for e in evaluators if e.get("cut")]
        graph_sha = existing.graph_sha if kept is not None and existing is not None else graph_sha  # the weights describe that commit
        detail = {"roots": list(roots), "source_files": len(source), "edges": len(scan.edges),
                  "unresolved_imports": scan.unresolved, "notes": [*scan.notes, *cut],
                  "approach": model.approach if model else None,
                  "scopes": {b.rule_id: list(layer_dirs(model, b.scope_layer)) for b in spec.bindings  # directories the host Semgrep evaluators scan
                             if b.evaluator == "semgrep" and b.scope_layer},
                  "graph": {"status": uses.status if measured and uses else "unavailable",
                            "reason": reason if not measured else (uses.reason if uses else None),
                            "sha": graph_sha, "stale": bool(info.stale) if info and measured else kept is not None,
                            "kept": kept is not None}}
        self.store.save_structure(project, StructureRecord(
            discovery_id=record.id, engine=STRUCTURE_ENGINE, bindings_sha=digest, graph_sha=graph_sha,
            graph_status=uses.status if measured and uses else "unavailable", matrix=matrix, evaluators=evaluators, detail=detail,
            run_id=run_id, host=existing.host if existing else None, duration_ms=int((time.monotonic() - t0) * 1000),
            computed_at=self.clock.now().isoformat()))

    def _mark_stale(self, project: str, existing: StructureRecord, reason: str) -> None:
        """The graph is down and the count is otherwise current: keep it, say that its weights are stale and why."""
        graph = {**existing.detail.get("graph", {}), "status": "unavailable", "reason": reason, "stale": True, "kept": True}
        self.store.save_structure(project, dataclasses.replace(
            existing, graph_status="unavailable", detail={**existing.detail, "graph": graph},
            computed_at=self.clock.now().isoformat()))

    def _submit(self, project: str, record: DiscoveryRecord, results: list[RuleResult],
                digest: str) -> tuple[int | None, dict[str, int]]:
        """The findings of the evaluators as a run of the suite ``discovery-structure``: the same path as a test report, so they
        reach Findings, coverage and ``run_compare`` as every other finding. Nothing evaluated -> no run (empty is not green)."""
        done = [r for r in results if r.state in (EVALUATED, PARTIAL)]
        if not done or record.commit is None:
            return None, {}
        findings = [{"rule_id": r.rule_id, "path": f.path, "line": f.line, "message": f.message,
                     **({"target": f.target} if f.target else {})}
                    for r in done for f in r.findings[:FINDING_PATH_LIMIT]]
        report = {"tool": SUITE, "tool_version": STRUCTURE_ENGINE, "tests_total": len(done), "findings": findings,
                  "checked_rules": [r.rule_id for r in done if r.state == EVALUATED]}  # one with findings fails by them; with only excepted ones it passes
        branch = self.projects()[project].branch
        meta = {"suite": SUITE, "tool": SUITE, "format": "canonical-json", "branch": branch, "commit": record.commit,
                "dirty": False, "trigger": "agent", "tool_version": STRUCTURE_ENGINE}
        result = self.submit(project, meta, json.dumps(report, ensure_ascii=False).encode("utf-8"), digest)
        return int(result["run_id"]), dict(result.get("excepted_by_rule", {}))


def _summary(r: RuleResult, excepted: int = 0) -> dict[str, Any]:
    """``findings`` are the violations; the ones that the project's own guard excepts are counted apart (``excepted``, only when
    there are some) and are no violation (DESIGN 15.5)."""
    row = {"rule_id": r.rule_id, "evaluator": r.evaluator, "state": r.state, "reason": r.reason, "checked": r.checked,
           "findings": len(r.findings) - excepted}
    if len(r.findings) > FINDING_PATH_LIMIT:
        row["cut"] = len(r.findings) - FINDING_PATH_LIMIT  # findings beyond the limit are counted, but not in the run
    if excepted:
        row["excepted"] = excepted
    return row
