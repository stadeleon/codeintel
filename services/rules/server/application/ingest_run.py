"""Accept a run: a report of one check suite on one commit of one project (DESIGN 3.3, 4.2, 4.3).

Every refusal is explicit and carries its reason. An empty report is never green, a tool that died without a report
is an ``error`` and not "0 findings", a commit of another project is refused.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from application.catalogues import CatalogueCache
from application.settings import SettingsService, selection_to_dict
from domain.applicability import applicable, applies_at
from domain.findings import STALE_RULE, counts, tool_severity
from domain.fingerprint import fingerprint
from domain.mapping import Mapping, mapping_hash, match, skipped_only_patterns, stale_patterns
from domain.severity import severity_for
from ports.catalogue import Clock
from ports.parsers import ParseResult, RawFinding, ReportParser
from domain.tool_exceptions import ToolExceptionSet, edge_exception, is_excepted, reconcile_ignored
from ports.runs import (GitRepo, NewFinding, NewRun, RawStore, RunStore, ToolExceptionSource,
                        ToolExceptionsUnavailable)

_SHA = re.compile(r"^[0-9a-f]{40}$")
_TRIGGERS = ("agent", "manual")
_TEST_FORMATS = ("junit", "go-test-json")
# reports that list EVERY check, so a pattern with no match is stale and a mapped check that ran clean is covered
_CHECK_LIST_FORMATS = (*_TEST_FORMATS, "import-linter-text", "depcruise-json")
_RAW_EXT = {"junit": "xml", "sarif": "sarif.json", "go-test-json": "jsonl", "canonical-json": "json",
            "import-linter-text": "log", "depcruise-json": "json"}


def _with_prefix(raw: RawFinding, prefix: str) -> RawFinding:
    """A report names places relative to its package; the service shows them from the repository root. A finding with
    no place at all gets the package itself."""
    if not prefix:
        return raw
    path = prefix + raw.path if raw.path else prefix.rstrip("/")
    return dataclasses.replace(raw, path=path)


class IngestRefused(Exception):
    """The run is refused with an HTTP-like status (404, 409, 413, 422) and a reason."""

    def __init__(self, status: int, message: str, field: str | None = None):
        super().__init__(message)
        self.status, self.message, self.field = status, message, field


@dataclass(frozen=True)
class _Meta:
    suite: str
    tool: str
    format: str
    branch: str
    commit: str
    dirty: bool
    trigger: str
    tool_version: str | None
    tool_error: int | None
    started_at: str | None


def _text(meta: dict[str, Any], key: str, required: bool = True) -> str | None:
    value = meta.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise IngestRefused(422, f"meta.{key} must be a non-empty string", f"meta.{key}")
    return value.strip()


def parse_meta(meta: Any) -> _Meta:
    if not isinstance(meta, dict):
        raise IngestRefused(422, "meta must be a JSON object", "meta")
    commit = _text(meta, "commit") or ""
    if not _SHA.match(commit):
        raise IngestRefused(422, "meta.commit must be a full 40-character lowercase commit SHA", "meta.commit")
    dirty = meta.get("dirty", False)
    if not isinstance(dirty, bool):
        raise IngestRefused(422, "meta.dirty must be a boolean", "meta.dirty")
    trigger = meta.get("trigger", "agent")
    if trigger not in _TRIGGERS:
        raise IngestRefused(422, f"meta.trigger must be one of {', '.join(_TRIGGERS)}", "meta.trigger")
    tool_error = meta.get("tool_error")
    if tool_error is not None and (isinstance(tool_error, bool) or not isinstance(tool_error, int)):
        raise IngestRefused(422, "meta.tool_error must be an integer exit code", "meta.tool_error")
    return _Meta(suite=_text(meta, "suite") or "", tool=_text(meta, "tool") or "", format=_text(meta, "format") or "",
                 branch=_text(meta, "branch") or "", commit=commit, dirty=dirty, trigger=trigger,
                 tool_version=_text(meta, "tool_version", required=False), tool_error=tool_error,
                 started_at=_text(meta, "started_at", required=False))


def settings_hash(selection: dict[str, Any], overrides: list[dict[str, Any]]) -> str:
    text = json.dumps({"selection": selection, "overrides": overrides}, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class RunIngest:
    def __init__(self, *, projects: Callable[[], list[str]], settings: SettingsService, catalogues: CatalogueCache,
                 mappings: Callable[[str], Mapping], parsers: dict[str, ReportParser], runs: RunStore,
                 raw: RawStore, git: GitRepo, clock: Clock, max_bytes: int, runs_per_branch: int | None = None,
                 main_branch: Callable[[str], str | None] = lambda _p: None,
                 on_ingested: Callable[[str], None] | None = None,
                 exceptions: ToolExceptionSource | None = None):
        self._projects, self._settings, self._catalogues = projects, settings, catalogues
        self._mappings, self._parsers, self._runs = mappings, parsers, runs
        self._raw, self._git, self._clock, self._max_bytes = raw, git, clock, max_bytes
        self._keep = runs_per_branch  # retention.runs_per_branch; None keeps everything
        self._main_branch = main_branch
        self._on_ingested = on_ingested  # discovery: recount when the branch head moved; never waited for
        self._exceptions = exceptions  # the exception files of the guards (read-only mount of the overlay); None: no such files

    def require_project(self, project: str) -> None:
        known = self._projects()
        if project not in known:
            raise IngestRefused(404, f"unknown project {project!r}; known projects: {', '.join(sorted(known))}")

    def ingest(self, project: str, meta_raw: Any, report: bytes | None, *,
               mapping_hash_override: str | None = None) -> dict[str, Any]:
        """Returns ``{run_id, status, counts, reason}``; raises ``IngestRefused``."""
        self.require_project(project)
        meta = parse_meta(meta_raw)
        if report is None and meta.tool_error is None:
            raise IngestRefused(422, "a report is required unless the tool failed (meta.tool_error)", "report")
        if report is not None and len(report) > self._max_bytes:
            raise IngestRefused(413, f"the report is {len(report)} bytes; the limit is {self._max_bytes}")
        if not self._git.has_commit(project, meta.commit):
            raise IngestRefused(422, f"commit {meta.commit} is not in the repository of project {project!r}",
                                "meta.commit")
        state = self._settings.get(project)
        version_id = state.catalogue_version if state.catalogue_version is not None else self._catalogues.latest_id()
        if version_id is None:
            raise IngestRefused(409, "no catalogue version is imported yet; import the catalogue first")
        try:
            mapping = self._mappings(project)
        except ValueError as exc:
            raise IngestRefused(409, f"the mapping file of project {project!r} is invalid: {exc}") from exc
        catalogue = self._catalogues.get(version_id)
        overrides = [o.as_override() for o in state.overrides]
        effective = {v.id: v for v in applicable(catalogue, state.selection, overrides)}
        rules = {r.id: r for r in catalogue.rules}
        suite_def = mapping.suites.get(meta.suite)

        status, reason = "ok", None
        tests_total: int | None = None
        tests_skipped = 0
        findings: list[NewFinding] = []
        coverage: list[tuple[str, str]] = []
        recommendations: list[dict[str, Any]] = []
        if meta.tool_error is not None:
            status, reason = "error", f"the tool exited with code {meta.tool_error} and left no report"
        else:
            assert report is not None
            parser = self._parsers.get(meta.format)
            parsed: ParseResult = parser.parse(report) if parser else ParseResult(
                status="invalid", reason=f"unknown report format {meta.format!r}")
            tests_total = parsed.tests_total
            tests_skipped = parsed.tests_skipped
            if parsed.status == "invalid":
                status, reason = "invalid", parsed.reason or "the report is not usable"
            else:
                status, reason = ("failed" if parsed.status == "failed" else "ok"), parsed.reason
                policy = suite_def.unmapped if suite_def else "note"
                prefix = suite_def.path_prefix if suite_def else ""
                known, problems = self._load_exceptions(suite_def)
                for message in problems:
                    findings.append(self._stale(meta.suite, "exceptions", recommendations, message))
                for raw in parsed.findings:
                    mark = suite_def.exceptions if (known is not None and suite_def and suite_def.exceptions
                                                    and is_excepted(known, raw.path, raw.target, raw.raw_rule)) else None
                    if mark is None and meta.format == "canonical-json" and raw.target and raw.path:
                        mark = self._edge_exception(mapping, raw)  # the guard of the project excepts this import itself
                    raw = _with_prefix(raw, prefix)
                    made = self._classify(raw, meta, mapping, suite_def is not None, policy, rules, effective,
                                          state.selection.level, overrides, recommendations)
                    if mark is not None:
                        made = [dataclasses.replace(f, excepted_source=mark.source, excepted_reason=mark.reason)
                                for f in made]
                    findings.extend(made)
                if known is not None and suite_def and suite_def.exceptions and suite_def.exceptions.format == "importlinter-ignore":
                    for message in reconcile_ignored(known, parsed.ignored, parsed.seen_names):
                        findings.append(self._stale(meta.suite, "exceptions", recommendations, message))
                if suite_def and meta.format in _CHECK_LIST_FORMATS:
                    stale = set(stale_patterns(mapping, meta.suite, parsed.seen_names))
                    for pattern in sorted(stale):
                        findings.append(self._stale(meta.suite, pattern, recommendations))
                    failing = {f.rule_id for f in findings if f.rule_id and not f.outside_profile and not f.excepted_source}
                    ran = parsed.seen_names if parsed.ran_names is None else parsed.ran_names
                    unmeasured = stale | set(skipped_only_patterns(mapping, meta.suite, parsed.seen_names, ran))
                    checked = {r for p, rs in suite_def.map.items() if p not in unmeasured for r in rs if r in rules}
                    coverage = [(r, "failed" if r in failing else "passed") for r in sorted(checked)]
                if meta.format == "canonical-json":  # a rule the tool says it checked and found clean is covered as passed
                    failing_now = {f.rule_id for f in findings if f.rule_id and not f.outside_profile and not f.excepted_source}
                    coverage += [(r, "passed") for r in sorted(set(parsed.checked_rules)) if r in rules and r not in failing_now]
                covered = {r for r, _ in coverage}
                coverage += [(r, "failed") for r in sorted({f.rule_id for f in findings
                                                           if f.rule_id and not f.outside_profile and not f.excepted_source}) if r not in covered]
        run_counts = counts([{"rule_id": f.rule_id, "raw_rule": f.raw_rule, "severity": f.severity, "severity_source": f.severity_source,
                              "outside_profile": f.outside_profile, "excepted_source": f.excepted_source} for f in findings])
        run_id = self._runs.add_run(project, NewRun(
            suite=meta.suite, tool=meta.tool, format=meta.format, branch=meta.branch, commit=meta.commit,
            dirty=meta.dirty, trigger=meta.trigger, tool_version=meta.tool_version, started_at=meta.started_at,
            received_at=self._clock.now().isoformat(), status=status, status_reason=reason,
            catalogue_version=version_id,
            settings_hash=settings_hash(selection_to_dict(state.selection, state.catalogue_version),
                                        [{"rule_id": o.rule_id, "action": o.action, "severity": o.severity,
                                          "paths": list(o.paths), "reason": o.reason} for o in overrides]),
            mapping_hash=mapping_hash_override or mapping_hash(mapping), counts=run_counts, tests_total=tests_total, tests_skipped=tests_skipped, findings=findings,
            coverage=coverage,
            recommendations=recommendations))
        if report is not None:
            self._runs.set_raw_ref(project, run_id, self._raw.put(
                project, run_id, _RAW_EXT.get(meta.format, "bin"), report))
        if self._keep is not None:  # retention: the history stays bounded, the state of every branch stays whole
            for ref in self._runs.prune_runs(project, self._keep, self._main_branch(project)):
                self._raw.remove(project, ref)
        if self._on_ingested is not None:
            self._on_ingested(project)
        excepted_by_rule: dict[str, int] = {}
        for f in findings:
            if f.rule_id and f.excepted_source:
                excepted_by_rule[f.rule_id] = excepted_by_rule.get(f.rule_id, 0) + 1
        return {"run_id": run_id, "status": status, "counts": run_counts, "reason": reason, "excepted_by_rule": excepted_by_rule}

    def edge_excepted(self, project: str, rule_id: str, path: str, target: str) -> bool:
        """Does a guard of the project itself except the import ``path`` -> ``target`` for the rule ``rule_id``?"""
        try:
            mapping = self._mappings(project)
        except ValueError:
            return False
        return self._edge_exception(mapping, RawFinding(raw_rule=rule_id, path=path, target=target)) is not None

    def exceptions_digest(self, project: str) -> str:
        """A digest of the exception files the mapping uses (DESIGN 15.5), for the key of the structure count: a new
        ``ignore_imports`` line or baseline entry changes which findings are excepted, so the structure must be recounted.
        Empty when the project declares none. An unreadable file digests as its problem (and so changes when it is fixed)."""
        try:
            mapping = self._mappings(project)
        except ValueError:
            return ""
        parts: list[Any] = []
        for name in sorted(mapping.suites):
            declared = mapping.suites[name].exceptions
            if declared is None:
                continue
            known, problems = self._load_exceptions(mapping.suites[name])
            parts.append([declared.source, declared.format, known.listing() if known is not None else problems])
        if not parts:
            return ""
        return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    def _edge_exception(self, mapping: Mapping, raw: RawFinding) -> Any:
        """The exception declaration of a suite of the project whose file excepts the import ``raw`` (an evaluator finding), or None.
        Not a decision of the owner: the files are the guards' own, changed by a commit; the finding stays, marked with them."""
        assert raw.path is not None and raw.target is not None
        for name, other in mapping.suites.items():
            if other.exceptions is None:
                continue
            known, _problems = self._load_exceptions(other)  # a broken file is already reported by the suite of its tool
            if known is not None and edge_exception(known, other.exceptions.format, other.path_prefix,
                                                    lambda raw_name, s=name: match(mapping, s, raw_name), raw.raw_rule,
                                                    raw.path, raw.target):
                return other.exceptions
        return None

    def _load_exceptions(self, suite_def: Any) -> tuple[ToolExceptionSet | None, list[str]]:
        """The exceptions the suite declares: (the set or None, problems to report as findings about the mapping)."""
        declared = suite_def.exceptions if suite_def else None
        if declared is None:
            return None, []
        if self._exceptions is None:
            return None, [f"the exception file {declared.source} is declared but the service has no access to the guards"]
        try:
            return self._exceptions.load(declared.source, declared.format), []
        except ToolExceptionsUnavailable as exc:
            return None, [str(exc)]

    # ---- one tool finding -> stored findings -----------------------------------------------------------
    def _classify(self, raw: RawFinding, meta: _Meta, mapping: Mapping, has_suite: bool, policy: str,
                  rules: dict[str, Any], effective: dict[str, Any], level: str, overrides: list[Any],
                  recommendations: list[dict[str, Any]]) -> list[NewFinding]:
        if raw.threshold is not None and (raw.value is None or raw.value <= raw.threshold):
            return []  # a measurement within its threshold (or not measured) is not a finding
        if meta.format == "canonical-json" and raw.raw_rule in rules:
            rule_ids = [raw.raw_rule]
        elif has_suite:
            rule_ids = [r for r in match(mapping, meta.suite, raw.raw_rule) if r in rules]
        else:
            rule_ids = []
        place = None if (raw.test_id and meta.format in _TEST_FORMATS) else raw.path
        out: list[NewFinding] = []
        if not rule_ids:
            if policy == "ignore":
                return []
            severity, source = ("critical", "mapping") if policy == "error" else (tool_severity(raw.tool_level), "tool")
            fp = fingerprint(rule=raw.raw_rule, path=place, symbol=raw.symbol, message=raw.message,
                             test_id=raw.test_id, partial=raw.partial_fingerprint)
            out.append(self._finding(raw, None, severity, source, False, fp))
            recommendations.append({"kind": "mapping", "fingerprint": fp, "rule_id": None,
                                    "text": f"Для «{raw.raw_rule[:120]}» (набір «{meta.suite}») немає правила: "
                                            "додай відповідність у файл відповідностей проєкту"})
            return out
        for rule_id in rule_ids:
            severity, source = severity_for(rules[rule_id], level, overrides, raw.path)
            fp = fingerprint(rule=rule_id, path=place, symbol=raw.symbol, message=raw.message,
                             test_id=raw.test_id, partial=raw.partial_fingerprint)
            view = effective.get(rule_id)
            outside = view is None or not applies_at(view, raw.path)  # a path-scoped exception switches the rule off only there
            out.append(self._finding(raw, rule_id, severity, source, outside, fp))
        return out

    @staticmethod
    def _finding(raw: RawFinding, rule_id: str | None, severity: str, source: str, outside: bool,
                 fp: str) -> NewFinding:
        return NewFinding(rule_id=rule_id, raw_rule=raw.raw_rule, severity=severity, severity_source=source,
                          path=raw.path, line=raw.line, symbol=raw.symbol, message=raw.message, fingerprint=fp,
                          test_id=raw.test_id, outside_profile=outside, value=raw.value, threshold=raw.threshold,
                          unit=raw.unit)

    @staticmethod
    def _stale(suite: str, pattern: str, recommendations: list[dict[str, Any]],
               problem: str | None = None) -> NewFinding:
        message = problem or (f"mapping pattern {pattern!r} of suite {suite!r} matched no check in the report: "
                              "it was renamed or removed")
        fp = fingerprint(rule=STALE_RULE, path=None, symbol=None, message=message, test_id=f"{suite}:{pattern}")
        recommendations.append({"kind": "mapping", "fingerprint": fp, "rule_id": None,
                                "text": (f"Виправ або прибери застарілий шаблон «{pattern}» у відповідностях набору «{suite}»" if problem is None
                                         else f"Файл винятків сторожа набору «{suite}» розійшовся з виводом сторожа: {problem[:200]}")})
        return NewFinding(rule_id=None, raw_rule=STALE_RULE, severity="warning", severity_source="mapping",
                          path=None, line=None, symbol=None, message=message, fingerprint=fp,
                          test_id=f"{suite}:{pattern}", outside_profile=False)


