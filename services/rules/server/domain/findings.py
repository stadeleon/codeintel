"""Findings of a run: how a tool's level becomes a severity, and in which counter a finding lands."""
from __future__ import annotations

from collections.abc import Iterable, Mapping

STALE_RULE = "mapping.stale"  # the meta finding: a mapping pattern matched no check of the report
BUCKETS = ("critical", "warning", "note", "unmapped", "outside_profile")
EXCEPTED = "excepted"  # a tool's own exception file lists the finding (DESIGN 15.5): in no severity total; shown as a line of its own


def tool_severity(level: str | None) -> str:
    """The severity a tool's own level stands for (SARIF ``error``/``warning``/``note``); unknown is a warning."""
    return {"error": "critical", "critical": "critical", "warning": "warning", "note": "note"}.get(
        (level or "").lower(), "warning")


def bucket(rule_id: str | None, raw_rule: str | None, severity: str, outside_profile: bool,
           severity_source: str | None = None, excepted: bool = False) -> str:
    """The counter of a finding. Findings outside the profile and unmapped ones stay out of the severity totals;
    a stale-mapping meta finding is a remark on the mapping, counted by its own severity."""
    if excepted:
        return EXCEPTED
    if outside_profile:
        return "outside_profile"
    if rule_id is None and raw_rule != STALE_RULE:
        if severity_source == "mapping" and severity == "critical":  # `unmapped: error` of the mapping file: a failure
            return "critical"
        return "unmapped"
    return severity


def counts(rows: Iterable[Mapping[str, object]]) -> dict[str, int]:
    """``rows``: mappings with rule_id, raw_rule, severity and outside_profile."""
    out = dict.fromkeys(BUCKETS, 0)
    for r in rows:
        key = bucket(r.get("rule_id") if isinstance(r.get("rule_id"), str) else None,
                     r.get("raw_rule") if isinstance(r.get("raw_rule"), str) else None,
                     str(r.get("severity")), bool(r.get("outside_profile")),
                     r.get("severity_source") if isinstance(r.get("severity_source"), str) else None,
                     bool(r.get("excepted_source")))
        if key in out:
            out[key] += 1
        elif key == EXCEPTED:
            out[EXCEPTED] = out.get(EXCEPTED, 0) + 1  # the key exists only when there is one: a run without exceptions has the old counters
    return out


COMPARABLE_STATUSES = ("ok", "failed")  # a run that measured something: only these are a baseline for "new since"


def baseline_run(runs: Iterable[Mapping[str, object]], current_id: int) -> Mapping[str, object] | None:
    """The run ``new_only`` compares ``current_id`` with: the latest earlier run (``runs`` is ascending) that measured
    something. One predicate for the query and for retention, so retention never deletes what a comparison needs."""
    found = None
    for run in runs:
        if isinstance(run["id"], int) and run["id"] < current_id and run["status"] in COMPARABLE_STATUSES:
            found = run
    return found
