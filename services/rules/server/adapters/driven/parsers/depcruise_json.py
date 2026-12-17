"""dependency-cruiser ``--output-type json``. ``summary.ruleSetUsed.forbidden`` lists the checks (one per rule),
``summary.violations`` the findings: ``rule.name`` is the raw rule, ``from`` the place (relative to the cruised package, the
mapping's ``path_prefix`` turns it into a repository path), ``to`` the imported module, ``rule.severity`` the level.
"""
from __future__ import annotations

import json
from typing import Any

from ports.parsers import ParseResult, RawFinding, invalid

_LEVEL = {"error": "error", "warn": "warning", "info": "note"}


class DepcruiseJsonParser:
    def parse(self, raw: bytes) -> ParseResult:
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            return invalid("not valid JSON")
        summary = doc.get("summary") if isinstance(doc, dict) else None
        if not isinstance(summary, dict):
            return invalid("not a dependency-cruiser report: no `summary`")
        used = summary.get("ruleSetUsed")
        forbidden = used.get("forbidden") if isinstance(used, dict) else None
        if not isinstance(forbidden, list):
            return invalid("no `summary.ruleSetUsed.forbidden`: the report does not say which rules ran")
        names = [r["name"] for r in forbidden if isinstance(r, dict) and isinstance(r.get("name"), str)]
        if not names:
            return invalid("the rule set has no named `forbidden` rules: nothing was checked")
        violations: Any = summary.get("violations")
        if not isinstance(violations, list):
            return invalid("`summary.violations` must be a list")
        findings: list[RawFinding] = []
        for v in violations:
            if not isinstance(v, dict) or not isinstance(v.get("rule"), dict) or not isinstance(
                    v["rule"].get("name"), str) or not isinstance(v.get("from"), str):
                return invalid("a violation without `rule.name` or `from`")
            target = v.get("to") if isinstance(v.get("to"), str) else None
            findings.append(RawFinding(
                raw_rule=v["rule"]["name"], path=v["from"], target=target,
                tool_level=_LEVEL.get(str(v["rule"].get("severity")), "warning"),
                message=f"{v['from']} -> {target}" if target else v["from"]))
        return ParseResult(status="ok", tests_total=len(names), findings=findings, tool="dependency-cruiser",
                           seen_names=names)
