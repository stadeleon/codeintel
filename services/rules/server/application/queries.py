"""Reading a project: the state of a branch, coverage, findings, comparison, trend, runs and the rules that apply.

The state of a branch is the union of the last runs of every suite on that branch. A suite whose last run was made on
a commit other than the live head of the branch is stale. Nothing here writes.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from application.catalogues import CatalogueCache
from application.settings import SettingsService, SettingsState
from domain.applicability import applicable
from domain.catalogue import Catalogue
from domain.coverage import rule_state
from domain.findings import baseline_run, bucket, counts
from domain.globs import glob_match
from domain.mapping import Mapping, unknown_rules
from domain.severity import severity_for
from ports.catalogue import Clock
from ports.projects import ProjectRef, UnknownProject
from ports.runs import GitRepo, RunStore, ToolExceptionSource, ToolExceptionsUnavailable

TREND_DAYS = 14


def settings_dict(state: SettingsState, catalogue: dict[str, Any] | None = None) -> dict[str, Any]:
    """``catalogue`` is the pinned version as ``{version, sha, imported_at}`` (``CatalogueCache.label``); ``catalogue_version``
    stays as the bare internal number for compatibility."""
    s = state.selection
    return {"profile": s.profile, "approaches": sorted(s.approaches), "facets": sorted(s.facets),
            "dims": {k: sorted(v) for k, v in sorted(s.dims.items())}, "level": s.level,
            "confirmed": state.confirmed, "set_by": state.set_by,
            "discovery": ({"id": state.discovery_id, "commit": state.discovery_commit, "at": state.discovery_at}
                          if state.discovery_id is not None else None),
            "pending": state.pending, "catalogue_version": state.catalogue_version, "catalogue": catalogue}


class Queries:
    def __init__(self, *, projects: dict[str, ProjectRef], settings: SettingsService, catalogues: CatalogueCache,
                 runs: RunStore, git: GitRepo, mappings: Callable[[str], Mapping], clock: Clock,
                 exceptions: ToolExceptionSource | None = None):
        self._projects, self._settings, self._catalogues, self._runs, self._git = (
            projects, settings, catalogues, runs, git)
        self._mappings, self._clock = mappings, clock
        self._exceptions = exceptions

    # ---- project identity ---------------------------------------------------------------------------------
    def _settings_dict(self, state: SettingsState) -> dict[str, Any]:
        return settings_dict(state, self._catalogues.label(state.catalogue_version))

    def require_project(self, project: str) -> ProjectRef:
        if project not in self._projects:
            raise UnknownProject(project, list(self._projects))
        return self._projects[project]

    def catalogue_of(self, project: str) -> tuple[int | None, Catalogue | None, SettingsState]:
        """The catalogue the project is pinned to (the latest while the settings are unconfirmed)."""
        state = self._settings.get(project)
        version_id = state.catalogue_version if state.catalogue_version is not None else self._catalogues.latest_id()
        return version_id, (self._catalogues.get(version_id) if version_id is not None else None), state

    def _mapping(self, project: str) -> Mapping | None:
        try:
            return self._mappings(project)
        except ValueError:
            return None

    # ---- the state of a branch ----------------------------------------------------------------------------
    def branch_state(self, project: str, branch: str) -> list[dict[str, Any]]:
        """Last run of every suite on ``branch``, each with ``stale`` and the live ``branch_head``."""
        self.require_project(project)
        head = self._git.branch_head(project, branch)
        return [{**run, "branch_head": head, "stale": head is not None and run["commit"] != head}
                for run in self._runs.state_runs(project, branch)]

    @staticmethod
    def _decorate(rows: list[dict[str, Any]], state: list[dict[str, Any]]) -> list[dict[str, Any]]:
        info = {r["id"]: r for r in state}
        return [{**f, "suite": info[f["run_id"]]["suite"], "branch": info[f["run_id"]]["branch"]}
                for f in rows if f["run_id"] in info]

    def state_findings(self, project: str, branch: str, include_outside: bool = False) -> list[dict[str, Any]]:
        state = self.branch_state(project, branch)
        rows = self._runs.findings_of(project, [r["id"] for r in state])
        if not include_outside:
            rows = [r for r in rows if not r["outside_profile"] and not r.get("excepted_source")]  # excepted: a tool's own exception file lists it
        return self._decorate(rows, state)

    def failing_rules(self, project: str, branch: str | None = None) -> set[str]:
        """Rules that fail now on the branch (one entry per rule, not per finding)."""
        branch = branch or self.require_project(project).branch
        return {f["rule_id"] for f in self.state_findings(project, branch) if f["rule_id"]}

    def summary(self, project: str, branch: str | None = None) -> dict[str, Any]:
        ref = self.require_project(project)
        branch = branch or ref.branch
        state = self.branch_state(project, branch)
        findings = self._runs.findings_of(project, [r["id"] for r in state])
        s = self._settings_dict(self._settings.get(project))
        return {
            "project": project, "branch": branch,
            "branch_head": state[0]["branch_head"] if state else self._git.branch_head(project, branch),
            "set_by": s["set_by"], "discovery": s["discovery"], "pending": s["pending"],
            "catalogue": s["catalogue"],
            "suites": [{"suite": r["suite"], "run_id": r["id"], "tool": r["tool"], "format": r["format"],
                        "commit": r["commit"], "status": r["status"], "status_reason": r["status_reason"],
                        "stale": r["stale"], "branch_head": r["branch_head"], "dirty": r["dirty"],
                        "counts": r["counts"], "tests_total": r["tests_total"], "tests_skipped": r["tests_skipped"],
                        "received_at": r["received_at"]} for r in state],
            "counts": counts(findings),
            "coverage": self._coverage(project, state),
            "trend": self._trend(project, ref.branch),
            "recommendations": self._recommendations(project),
        }

    def _checks(self, project: str, state: list[dict[str, Any]]) -> dict[str, list[tuple[str, str]]]:
        suite_of = {r["id"]: r["suite"] for r in state}
        checks: dict[str, list[tuple[str, str]]] = {}
        for row in self._runs.coverage_of(project, [r["id"] for r in state if r["status"] != "error"]):
            checks.setdefault(row["rule_id"], []).append((suite_of[row["run_id"]], row["state"]))
        return checks

    def _coverage(self, project: str, state: list[dict[str, Any]]) -> dict[str, Any]:
        _version, catalogue, settings = self.catalogue_of(project)
        totals = {"passed": 0, "failed": 0, "not_checked": 0, "human": 0}
        if catalogue is None:
            return {"rules": [], "totals": totals}
        checks = self._checks(project, state)
        rules = []
        for view in applicable(catalogue, settings.selection, [o.as_override() for o in settings.overrides]):
            result, by = rule_state(view.rule.check_kinds, checks.get(view.id, []))
            totals[result] += 1
            rules.append({"rule_id": view.id, "state": result, "checked_by": by,
                          "disabled_paths": list(view.disabled_paths), "only_paths": list(view.only_paths)})
        return {"rules": rules, "totals": totals}

    def checked_rules(self, project: str) -> set[str]:
        """Rules that some suite of the main branch checks (state passed or failed): a rule in this set is not "unchecked"."""
        ref = self.require_project(project)
        state = self.branch_state(project, ref.branch)
        return {r["rule_id"] for r in self._coverage(project, state)["rules"] if r["state"] in ("passed", "failed")}

    def _trend(self, project: str, main_branch: str) -> list[dict[str, Any]]:
        """Per day of the last 14: the last run of each suite on the main branch, clean runs only."""
        first = (self._clock.now() - timedelta(days=TREND_DAYS)).date().isoformat()
        last: dict[tuple[str, str], dict[str, Any]] = {}
        for run in self._runs.runs(project, branch=main_branch):  # ascending: a later run replaces an earlier one
            day = str(run["received_at"])[:10]
            if run["dirty"] or run["status"] not in ("ok", "failed") or day < first:
                continue
            last[(day, run["suite"])] = run
        days: dict[str, dict[str, int]] = {}
        for (day, _suite), run in last.items():
            entry = days.setdefault(day, {"critical": 0, "warning": 0})
            entry["critical"] += int(run["counts"].get("critical", 0))
            entry["warning"] += int(run["counts"].get("warning", 0)) + int(run["counts"].get("note", 0))
        return [{"date": d, **days[d]} for d in sorted(days)]

    def _recommendations(self, project: str) -> list[dict[str, Any]]:
        rows = [r for r in self._runs.recommendations(project) if r["status"] == "open"]
        rows.sort(key=lambda r: (-int(r["priority"]), int(r["id"])))
        return rows

    # ---- findings -----------------------------------------------------------------------------------------
    def findings(self, project: str, *, branch: str | None = None, run_id: int | None = None,
                 severity: str | None = None, rule_id: str | None = None, path_prefix: str | None = None,
                 new_only: bool = False, limit: int | None = None,
                 include_outside: bool = False) -> dict[str, Any]:
        ref = self.require_project(project)
        branch = branch or ref.branch
        if run_id is not None:
            run = self._runs.run(project, run_id)
            rows = [{**f, "suite": run["suite"], "branch": run["branch"]}
                    for f in self._runs.findings_of(project, [run_id])] if run else []
        else:
            state = self.branch_state(project, branch)
            rows = self.state_findings(project, branch, include_outside=include_outside)
            if new_only:
                before = self._previous_fingerprints(project, branch, state)
                rows = [f for f in rows if f["fingerprint"] not in before.get(f["suite"], set())]
        if severity:
            # the same grouping as the counters: unmapped and outside-profile findings are not "critical" or "warning"
            rows = [f for f in rows if bucket(f["rule_id"], f["raw_rule"], f["severity"], f["outside_profile"], f.get("severity_source"), bool(f.get("excepted_source"))) == severity]
        if rule_id:
            rows = [f for f in rows if f["rule_id"] == rule_id]
        if path_prefix:
            rows = [f for f in rows if (f["path"] or "").startswith(path_prefix)]
        truncated = limit is not None and len(rows) > limit
        return {"findings": rows[:limit] if limit is not None else rows, "truncated": truncated}

    def _previous_fingerprints(self, project: str, branch: str, state: list[dict[str, Any]]) -> dict[str, set[str]]:
        """Per suite: fingerprints of the run before the one that makes the current state."""
        out: dict[str, set[str]] = {}
        main = self.require_project(project).branch
        for current in state:
            on_branch = self._runs.runs(project, branch=branch, suite=current["suite"])
            earlier = baseline_run(on_branch, int(current["id"]))
            if earlier is None and branch != main:  # the first run of a branch is measured against the main branch
                earlier = baseline_run(self._runs.runs(project, branch=main, suite=current["suite"]), 1 << 62)
            if earlier is not None:
                out[current["suite"]] = {f["fingerprint"] for f in self._runs.findings_of(project, [int(earlier["id"])])}
        return out

    def run_compare(self, project: str, base: str, head: str) -> dict[str, Any]:
        """New (in ``head`` only), fixed (in ``base`` only) and unchanged findings, matched by fingerprint."""
        self.require_project(project)

        def state(branch: str) -> dict[str, dict[str, Any]]:
            rows = [f for f in self.state_findings(project, branch, include_outside=True)
                    if bucket(f["rule_id"], f["raw_rule"], f["severity"], f["outside_profile"], f.get("severity_source"), bool(f.get("excepted_source"))) not in ("outside_profile", "excepted")]
            return {f["fingerprint"]: f for f in rows}

        old, new = state(base), state(head)
        head_suites = {r["suite"] for r in self.branch_state(project, head)}
        base_only = sorted({f["suite"] for f in old.values()} - head_suites)
        # a suite that did not run on `head` has not fixed anything: its findings are "not run", not "fixed"
        return {"new": [f for k, f in new.items() if k not in old],
                "fixed": [f for k, f in old.items() if k not in new and f["suite"] in head_suites],
                "unchanged": [f for k, f in new.items() if k in old],
                "not_run": [f for k, f in old.items() if k not in new and f["suite"] not in head_suites],
                "not_run_suites": base_only}

    # ---- runs ---------------------------------------------------------------------------------------------
    def runs_list(self, project: str, branch: str | None = None, suite: str | None = None) -> list[dict[str, Any]]:
        self.require_project(project)
        rows = self._runs.runs(project, branch=branch, suite=suite)
        return [{**{k: r[k] for k in ("id", "suite", "tool", "format", "branch", "commit", "status", "dirty",
                                      "trigger", "received_at", "counts", "tests_total", "tests_skipped")},
                 "project": project, "reason": r["status_reason"]} for r in reversed(rows)]

    def run_detail(self, project: str, run_id: int,
                   raw_exists: Callable[[str, str], bool] | None = None) -> dict[str, Any]:
        self.require_project(project)
        run = self._runs.run(project, run_id)
        if run is None:
            raise LookupError(f"run {run_id} does not exist in project {project!r}")
        return {**{k: run[k] for k in ("id", "suite", "tool", "format", "branch", "commit", "dirty", "trigger",
                                       "status", "tool_version", "started_at", "received_at", "catalogue_version",
                                       "settings_hash", "mapping_hash", "counts", "tests_total", "tests_skipped")},
                "project": project, "reason": run["status_reason"], "has_raw": bool(run["raw_ref"]) and (raw_exists is None or raw_exists(project, run["raw_ref"])),
                "findings": self._runs.findings_of(project, [run_id])}

    def raw_report(self, project: str, run_id: int, read: Callable[[str, str], bytes | None]) -> bytes:
        self.require_project(project)
        run = self._runs.run(project, run_id)
        if run is None or not run["raw_ref"]:
            raise LookupError(f"run {run_id} of project {project!r} has no stored report")
        data = read(project, run["raw_ref"])
        if data is None:
            raise LookupError(f"the stored report of run {run_id} is gone (kept only for the retention period)")
        return data

    # ---- projects -----------------------------------------------------------------------------------------
    def project_card(self, project: str) -> dict[str, Any]:
        ref = self.require_project(project)
        s = self._settings_dict(self._settings.get(project))
        findings = self._runs.findings_of(project, [r["id"] for r in self._runs.state_runs(project, ref.branch)])
        return {"key": project, "title": ref.title, "branch": ref.branch, "profile": s["profile"],
                "approaches": s["approaches"], "level": s["level"], "confirmed": s["confirmed"],
                "set_by": s["set_by"], "discovery": s["discovery"], "pending": s["pending"],
                "catalogue_version": s["catalogue_version"], "catalogue": s["catalogue"], "summary": counts(findings)}

    def list_projects(self) -> list[dict[str, Any]]:
        return [self.project_card(key) for key in sorted(self._projects)]

    @staticmethod
    def overrides_of(state: SettingsState) -> list[dict[str, Any]]:
        return [{"id": o.id, "rule_id": o.rule_id, "action": o.action, "severity": o.severity,
                 "paths": list(o.paths), "reason": o.reason, "created_at": o.created_at, "review_by": o.review_by}
                for o in state.overrides]

    def tool_exceptions(self, mapping: Mapping | None) -> list[dict[str, Any]]:
        """The exceptions the guards' own files hold, per suite (read only; they change by a commit of the overlay, not here)."""
        out: list[dict[str, Any]] = []
        for name, suite in (mapping.suites.items() if mapping else ()):
            if suite.exceptions is None:
                continue
            item: dict[str, Any] = {"suite": name, "source": suite.exceptions.source, "format": suite.exceptions.format,
                                    "reason": suite.exceptions.reason, "entries": [], "error": None}
            try:
                if self._exceptions is None:
                    raise ToolExceptionsUnavailable("the service has no access to the guards")
                item["entries"] = self._exceptions.load(suite.exceptions.source, suite.exceptions.format).listing()
            except ToolExceptionsUnavailable as exc:
                item["error"] = str(exc)
            out.append(item)
        return out

    def project_show(self, project: str) -> dict[str, Any]:
        ref = self.require_project(project)
        version_id, catalogue, state = self.catalogue_of(project)
        mapping = self._mapping(project)
        warnings: list[str] = []
        suites: list[str] = []
        if mapping is None:
            warnings.append("the mapping file of the project is invalid; it is ignored")
        else:
            suites = list(mapping.suites)
            if catalogue is not None:
                warnings += [f"the mapping names a rule that is not in catalogue version {version_id}: {rid}"
                             for rid in unknown_rules(mapping, [r.id for r in catalogue.rules])]
        return {"key": project, "title": ref.title, "branch": ref.branch, "settings": self._settings_dict(state),
                "overrides": self.overrides_of(state), "suites": suites, "mapping_warnings": warnings,
                "tool_exceptions": self.tool_exceptions(mapping)}

    # ---- rules of a project -------------------------------------------------------------------------------
    def rules_for(self, project: str, *, paths: list[str] | None = None, kinds: list[str] | None = None,
                  include: str = "applicable") -> list[dict[str, Any]]:
        ref = self.require_project(project)
        if include not in ("applicable", "all"):
            raise ValueError("include must be 'applicable' or 'all'")
        _version, catalogue, state = self.catalogue_of(project)
        if catalogue is None:
            raise ValueError("no catalogue version is imported yet")
        mapping = self._mapping(project)
        applies_to = mapping.applies_to if mapping else {}
        overrides = [o.as_override() for o in state.overrides]
        effective = {v.id: v for v in applicable(catalogue, state.selection, overrides)}
        checks = self._checks(project, self.branch_state(project, ref.branch))
        out = []
        for rule in catalogue.rules:
            view = effective.get(rule.id)
            if view is None and include != "all":
                continue
            if kinds and not set(kinds) & set(rule.check_kinds):
                continue
            if paths and rule.id in applies_to and not any(glob_match(g, p) for g in applies_to[rule.id]
                                                           for p in paths):
                continue
            severity = view.severity if view else severity_for(rule, state.selection.level, overrides)[0]
            out.append({"id": rule.id, "title": rule.title, "level": rule.level, "severity": severity,
                        "check_kinds": list(rule.check_kinds), "doc": rule.doc,
                        "checked_by": sorted({s for s, _ in checks.get(rule.id, [])}),
                        "scope": "paths" if rule.id in applies_to else "project-wide",
                        "applicable": view is not None,
                        "disabled_paths": list(view.disabled_paths) if view else [],
                        "only_paths": list(view.only_paths) if view else []})
        return out

    def rule_usage(self, project: str, rule_id: str) -> dict[str, Any]:
        """Whether a rule applies in the project and how many findings it has on the main branch (own database)."""
        ref = self.require_project(project)
        _version, catalogue, state = self.catalogue_of(project)
        is_applicable = catalogue is not None and rule_id in {
            v.id for v in applicable(catalogue, state.selection, [o.as_override() for o in state.overrides])}
        n = sum(1 for f in self.state_findings(project, ref.branch) if f["rule_id"] == rule_id)
        return {"project": project, "applicable": is_applicable, "findings": n}
