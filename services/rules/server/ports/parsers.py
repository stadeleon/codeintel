"""Port of the report parsers: bytes of a tool report in, tool-neutral findings out. Parsers know nothing of rules."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class RawFinding:
    """One thing a tool reported. ``raw_rule`` is the tool's own id (SARIF ruleId, a test name, a canonical rule_id)."""

    raw_rule: str
    path: str | None = None
    line: int | None = None
    symbol: str | None = None
    message: str = ""
    test_id: str | None = None
    tool_level: str | None = None  # "note" | "warning" | "error" as the tool says it
    partial_fingerprint: str | None = None
    value: float | None = None  # measurements
    threshold: float | None = None
    unit: str | None = None
    target: str | None = None  # what the finding points at (dependency-cruiser: the module imported), for exception matching


@dataclass(frozen=True)
class ParseResult:
    """``ok``: the report was understood and the tool ran; ``failed``: understood, but the tool says it did not
    complete; ``invalid``: not a usable report (garbage, nothing was checked). An empty report is never ``ok``."""

    status: str
    tests_total: int | None = None
    findings: list[RawFinding] = field(default_factory=list)
    tool: str | None = None
    tool_version: str | None = None
    reason: str | None = None
    seen_names: list[str] = field(default_factory=list)  # names of ALL checks in the report (stale-pattern detection)
    ran_names: list[str] | None = None  # names of the checks that actually ran (not skipped); None = all of seen_names
    tests_skipped: int = 0  # checks the tool skipped: they are not tests_total and never count as passed
    ignored: dict[str, int] = field(default_factory=dict)  # check name -> imports the tool itself ignores (import-linter)
    checked_rules: list[str] = field(default_factory=list)  # catalogue rules the tool says it checked and found clean


class ReportParser(Protocol):
    def parse(self, raw: bytes) -> ParseResult:
        """Never raises on bad input: garbage is ``invalid``."""
        ...


def invalid(reason: str) -> ParseResult:
    return ParseResult(status="invalid", reason=reason)
