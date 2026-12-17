"""Reading and the few writes around the structure of a discovery (DESIGN 15.8, 15.9): the block the pages and MCP show, the
host part (``PUT``) and the owner's decisions on stack components. The settings are never touched here."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from application.catalogues import CatalogueCache
from application.ingest_run import IngestRefused
from application.settings import SettingsService
from domain.applicability import applicable
from domain.coverage import is_human_only
from ports.catalogue import Clock
from ports.discovery import DiscoveryRecord, StackDecision, StructureRecord, StructureStore
from ports.runs import GuardInventory
from ports.projects import UnknownProject

DECISIONS = ("confirmed", "rejected")
HOST_HISTORY = 20  # earlier host parts that a replacement keeps in the history of the record
_HOST_STATUSES = ("ok", "error", "partial")


def stack_keys(stack: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Components of a stack summary: ``root:ecosystem:name`` -> {root, ecosystem, name, version}."""
    out: dict[str, dict[str, Any]] = {}
    for root in (stack or {}).get("roots", []):
        for fw in root.get("frameworks", []):
            key = f"{root['path']}:{fw['ecosystem']}:{fw['name']}"
            out[key] = {"root": root["path"], "ecosystem": fw["ecosystem"], "name": fw["name"],
                        "version": fw.get("version")}
    return out


class StructureQueries:
    def __init__(self, *, projects: Callable[[], dict[str, Any]], store: Any, settings: SettingsService,
                 catalogues: CatalogueCache, runs: Any, clock: Clock, guards: GuardInventory | None = None,
                 mappings: Callable[[str], Any] | None = None,
                 checked_rules: Callable[[str], set[str]] | None = None):
        self._projects, self._store, self._settings = projects, store, settings
        self._catalogues, self._runs, self._clock = catalogues, runs, clock
        self._guards, self._mappings = guards, mappings
        self._checked = checked_rules  # rule ids that some suite of the branch checks (passed or failed): not "unchecked"

    def _require(self, project: str) -> None:
        known = self._projects()
        if project not in known:
            raise UnknownProject(project, list(known))

    @property
    def _structures(self) -> StructureStore:
        store: StructureStore = self._store
        return store

    # ---- the block of a record ---------------------------------------------------------------------
    def _rule_views(self, project: str, rules: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """``(every rule with a state, the rules that are not evaluated)``. Rules of the catalogue that apply to the project and
        have no evaluator are ``not-bound``; the page decides, with the coverage of the other suites, which of them nothing checks."""
        state = self._settings.get(project)
        version = state.catalogue_version if state.catalogue_version is not None else self._catalogues.latest_id()
        listed = list(rules)
        if version is not None:
            catalogue = self._catalogues.get(version)
            have = {r["rule_id"] for r in rules}
            for view in applicable(catalogue, state.selection, [o.as_override() for o in state.overrides]):
                if view.id not in have:
                    listed.append({"rule_id": view.id, "evaluator": None, "state": "not-bound",
                                   "reason": "no evaluator for this rule in bindings.yaml", "checked": 0, "findings": 0,
                                   "human_only": is_human_only(view.rule.check_kinds)})
        missing = [r for r in listed if r["state"] in ("not-bound", "not-applicable", "partial", "host")]
        return listed, missing

    def _recommendations(self, project: str, record: DiscoveryRecord, rules: list[dict[str, Any]],
                         decisions: dict[str, StackDecision]) -> list[dict[str, Any]]:
        """Computed on every read, never stored and with no state of its own: the same input gives the same list (DESIGN 4.6).
        Kinds: fix, adopt-check, mapping, confirm-stack."""
        out: list[dict[str, Any]] = []
        for r in rules:
            if r["findings"]:
                out.append({"kind": "fix", "rule_id": r["rule_id"], "priority": 0,
                            "text": f"Виправ порушення правила {r['rule_id']}: {r['findings']}"})
        checked = self._checked(project) if self._checked is not None else set()
        for r in rules:
            if r["state"] == "not-bound" and not r.get("human_only") and r["rule_id"] not in checked:
                out.append({"kind": "adopt-check", "rule_id": r["rule_id"], "priority": 1,
                            "text": f"Для правила {r['rule_id']} немає автоматичної перевірки: додай оцінювач або тест"})
        for rec in self._store.recommendations(project, "mapping"):
            if rec["status"] == "open":
                out.append({"kind": "mapping", "rule_id": rec.get("rule_id"), "priority": 2, "text": rec["text"]})
        undecided: dict[str, int] = {}
        for key, comp in stack_keys(record.stack).items():
            if key not in decisions:
                undecided[comp["root"]] = undecided.get(comp["root"], 0) + 1
        for root, n in sorted(undecided.items()):
            out.append({"kind": "confirm-stack", "rule_id": None, "priority": 3, "root": root,
                        "text": f"Підтверди стек кореня {root}: непідтверджених компонентів — {n}"})
        return sorted(out, key=lambda x: (x["priority"], x["kind"], str(x.get("rule_id")), str(x.get("root"))))

    def decisions(self, project: str) -> dict[str, StackDecision]:
        return {d.component_key: d for d in self._structures.stack_decisions(project)}

    def block(self, project: str, record: DiscoveryRecord, *, full: bool) -> dict[str, Any] | None:
        """The structure of ``record`` for the page (``full``: with the matrix and recommendations) and for agents (counts)."""
        s = self._structures.get_structure(project, int(record.id or 0)) if record.id is not None else None
        if s is None:
            return None
        listed, missing = self._rule_views(project, s.evaluators)
        out: dict[str, Any] = {
            "graph_sha": s.graph_sha, "graph_status": s.graph_status,
            "graph_kept": bool((s.detail.get("graph") or {}).get("kept")), "graph_reason": (s.detail.get("graph") or {}).get("reason"),
            "mismatch": bool(s.graph_sha and record.commit and s.graph_sha != record.commit),
            "evaluators": listed,
            "not_evaluated": [{"rule_id": r["rule_id"], "state": r["state"], "reason": r.get("reason"),
                               "human_only": bool(r.get("human_only"))} for r in missing],
            "host": s.host, "run_id": s.run_id, "computed_at": s.computed_at, "duration_ms": s.duration_ms}
        if full:
            decisions = self.decisions(project)
            out["matrix"] = s.matrix
            out["detail"] = s.detail
            out["recommendations"] = self._recommendations(project, record, listed, decisions)
            out["guards"] = self._guard_counts(project)
        return out

    def _guard_counts(self, project: str) -> list[dict[str, Any]]:
        """The guards of the overlay that this project's mapping uses (a suite of that tool), counted from the guard files."""
        if self._guards is None or self._mappings is None:
            return []
        try:
            tools = {s.tool for s in self._mappings(project).suites.values()}
        except ValueError:
            return []
        return [{"tool": tool, **info} for tool, info in sorted(self._guards.inventory().items()) if tool in tools]

    # ---- the host part ------------------------------------------------------------------------------
    def put_host(self, project: str, discovery_id: int, body: Any) -> dict[str, Any]:
        """The result of ``discover.sh``: ``{commit, status, runs: [run id], tools: {…}, duration_ms}``. It is a report, so it
        can change nothing but the host part of this record: 409 for another commit, 422 for a run of another project or
        commit. The same body again changes nothing."""
        self._require(project)
        record = self._store.get_discovery(project, discovery_id)
        if record is None:
            raise LookupError(f"discovery {discovery_id} does not exist in project {project!r}")
        if not isinstance(body, dict):
            raise IngestRefused(422, "the body must be a JSON object", "body")
        if body.get("commit") != record.commit:
            raise IngestRefused(409, f"the commit of the host part is not the commit of discovery {discovery_id}", "commit")
        if body.get("status") not in _HOST_STATUSES:
            raise IngestRefused(422, f"status must be one of {', '.join(_HOST_STATUSES)}", "status")
        runs, tools, duration = body.get("runs"), body.get("tools", {}), body.get("duration_ms", 0)
        if not isinstance(runs, list) or not all(isinstance(r, int) and not isinstance(r, bool) for r in runs):
            raise IngestRefused(422, "runs must be a list of run ids", "runs")
        if not isinstance(tools, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in tools.items()):
            raise IngestRefused(422, "tools must be a mapping tool -> version", "tools")
        if isinstance(duration, bool) or not isinstance(duration, int) or duration < 0:
            raise IngestRefused(422, "duration_ms must be a non-negative integer", "duration_ms")
        for run_id in runs:
            run = self._runs.run(project, run_id)
            if run is None or run["commit"] != record.commit:
                raise IngestRefused(422, f"run {run_id} is not a run of this project on commit {record.commit}", "runs")
        current = self._structures.get_structure(project, discovery_id)
        if current is None:
            raise IngestRefused(409, f"discovery {discovery_id} has no structure yet: try again after it is counted")
        new = {"commit": record.commit, "status": body["status"], "runs": sorted(set(runs)), "tools": dict(sorted(tools.items())),
               "duration_ms": duration}
        old = current.host
        if old is not None and all(old.get(k) == v for k, v in new.items()):
            return {"discovery_id": discovery_id, "host": old, "changed": False}
        history = ([{k: old.get(k) for k in ("status", "runs", "tools", "received_at")}, *old.get("history", [])]
                   if old else [])[:HOST_HISTORY]
        host = {**new, "received_at": self._clock.now().isoformat(), "history": history}
        self._structures.set_structure_host(project, discovery_id, host)
        return {"discovery_id": discovery_id, "host": host, "changed": True}

    # ---- the owner's decision on a stack component ------------------------------------------------------
    def decide_stack(self, project: str, key: str, body: Any) -> dict[str, Any]:
        """Confirm a component or mark it wrong (a reason is required). The proposal of discovery is a function of the commit and
        stays as it is: the decision only changes what the page shows. 404: no such component in the latest discovery."""
        self._require(project)
        if not isinstance(body, dict):
            raise IngestRefused(422, "the body must be a JSON object", "body")
        status, reason = body.get("status"), body.get("reason")
        if status not in DECISIONS:
            raise IngestRefused(422, f"status must be one of {', '.join(DECISIONS)}", "status")
        if reason is not None and not isinstance(reason, str):
            raise IngestRefused(422, "reason must be a string", "reason")
        reason = reason.strip() if isinstance(reason, str) else None
        if status == "rejected" and not reason:
            raise IngestRefused(422, "a reason is required to mark a component wrong", "reason")
        latest = self._store.latest_discovery(project)
        if latest is None or key not in stack_keys(latest.stack):
            raise LookupError(f"component {key!r} is not in the stack of the latest discovery of project {project!r}")
        decision = StackDecision(component_key=key, status=status, reason=reason or None,
                                 at=self._clock.now().isoformat(), by="owner")
        self._structures.set_stack_decision(project, decision)
        return {"component_key": key, "status": status, "reason": decision.reason, "at": decision.at}

