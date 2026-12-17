"""Canonical JSON: ``{"tool", "tool_version"?, "tests_total": int >= 1, "findings": [{rule_id, ...}], "checked_rules"?: [rule id]}``
(``checked_rules``: the rules the tool checked and found clean; they are covered as passed).

Used by the MCP ``run_submit`` and by runners for ``script`` and ``measurement`` checks. A report that checked nothing
(``tests_total`` < 1) is invalid, never green."""
from __future__ import annotations

import json
from typing import Any

from ports.parsers import ParseResult, RawFinding, invalid


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _opt_number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


class CanonicalParser:
    def parse(self, raw: bytes) -> ParseResult:
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            return invalid("not valid JSON")
        if not isinstance(doc, dict):
            return invalid("the report must be a JSON object")
        tool = doc.get("tool")
        if not isinstance(tool, str) or not tool:
            return invalid("`tool` must be a non-empty string")
        total = doc.get("tests_total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 1:
            return invalid("`tests_total` must be an integer >= 1: a report that checked nothing is not green")
        items = doc.get("findings")
        if not isinstance(items, list):
            return invalid("`findings` must be a list")
        findings: list[RawFinding] = []
        for i, item in enumerate(items):
            if not isinstance(item, dict) or not isinstance(item.get("rule_id"), str) or not item["rule_id"]:
                return invalid(f"findings[{i}].rule_id must be a non-empty string")
            line = item.get("line")
            findings.append(RawFinding(
                raw_rule=item["rule_id"], path=_opt_str(item.get("path")),
                line=line if isinstance(line, int) and not isinstance(line, bool) else None,
                symbol=_opt_str(item.get("symbol")), message=str(item.get("message") or ""),
                target=_opt_str(item.get("target")),
                test_id=_opt_str(item.get("test_id")), tool_level=_opt_str(item.get("level")),
                value=_opt_number(item.get("value")), threshold=_opt_number(item.get("threshold")),
                unit=_opt_str(item.get("unit"))))
        version = doc.get("tool_version")
        checked = doc.get("checked_rules", [])
        if not isinstance(checked, list) or not all(isinstance(r, str) and r for r in checked):
            return invalid("`checked_rules` must be a list of rule ids")
        return ParseResult(status="ok", tests_total=total, findings=findings, tool=tool,
                           tool_version=version if isinstance(version, str) else None, checked_rules=list(checked))
