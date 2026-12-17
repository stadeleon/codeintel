"""SARIF 2.1.0 (Semgrep ``--sarif``, golangci-lint v2, any analyser). Every run is read."""
from __future__ import annotations

import json
from typing import Any

from ports.parsers import ParseResult, RawFinding, invalid


def _first_str(*values: Any) -> str | None:
    for v in values:
        if isinstance(v, str) and v:
            return v
    return None


class SarifParser:
    def parse(self, raw: bytes) -> ParseResult:
        """Never raises: a document of an unexpected shape is `invalid`, not a crash of the request."""
        try:
            return self._parse(raw)
        except (AttributeError, TypeError, KeyError, IndexError, ValueError, RecursionError) as exc:
            return invalid(f"the SARIF document has an unexpected shape ({type(exc).__name__})")

    def _parse(self, raw: bytes) -> ParseResult:
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            return invalid("not valid JSON")
        runs = doc.get("runs") if isinstance(doc, dict) else None
        if not isinstance(runs, list) or not runs or not all(isinstance(r, dict) for r in runs):
            return invalid("not a SARIF report: no `runs`")
        findings: list[RawFinding] = []
        tool: str | None = None
        version: str | None = None
        succeeded = True
        for run in runs:
            driver = ((run.get("tool") or {}).get("driver") or {}) if isinstance(run.get("tool"), dict) else {}
            tool = tool or _first_str(driver.get("name"))
            version = version or _first_str(driver.get("semanticVersion"), driver.get("version"))
            rules = driver.get("rules") if isinstance(driver.get("rules"), list) else []
            defaults = {r.get("id"): ((r.get("defaultConfiguration") or {}).get("level")) for r in rules
                        if isinstance(r, dict)}
            for inv in run.get("invocations") or []:
                if isinstance(inv, dict) and inv.get("executionSuccessful") is False:
                    succeeded = False
            for res in run.get("results") or []:
                if not isinstance(res, dict) or res.get("suppressions"):
                    continue
                rule_id = _first_str(res.get("ruleId"), (res.get("rule") or {}).get("id") if isinstance(
                    res.get("rule"), dict) else None)
                if rule_id is None and isinstance(res.get("ruleIndex"), int) and 0 <= res["ruleIndex"] < len(rules):
                    rule_id = _first_str(rules[res["ruleIndex"]].get("id")) if isinstance(
                        rules[res["ruleIndex"]], dict) else None
                if rule_id is None:
                    rule_id = "(no rule id)"
                path = line = symbol = None
                locations = res.get("locations") if isinstance(res.get("locations"), list) else []
                if locations and isinstance(locations[0], dict):
                    phys = locations[0].get("physicalLocation") or {}
                    path = _first_str(((phys.get("artifactLocation") or {}).get("uri")))
                    start = (phys.get("region") or {}).get("startLine")
                    line = start if isinstance(start, int) and not isinstance(start, bool) else None
                    logical = locations[0].get("logicalLocations")
                    if isinstance(logical, list) and logical and isinstance(logical[0], dict):
                        symbol = _first_str(logical[0].get("fullyQualifiedName"), logical[0].get("name"))
                partial = res.get("partialFingerprints")
                fingerprint = None
                if isinstance(partial, dict):  # `fingerprints` (Semgrep: "requires login") is not a fingerprint
                    fingerprint = _first_str(*[v for v in partial.values()])
                message = ((res.get("message") or {}).get("text")) if isinstance(res.get("message"), dict) else ""
                findings.append(RawFinding(
                    raw_rule=rule_id, path=path, line=line, symbol=symbol, message=str(message or ""),
                    tool_level=_first_str(res.get("level"), defaults.get(rule_id)) or "warning",
                    partial_fingerprint=fingerprint))
        return ParseResult(status="ok" if succeeded else "failed", tests_total=None, findings=findings,
                           tool=tool, tool_version=version,
                           reason=None if succeeded else "the tool reported that its execution failed")
