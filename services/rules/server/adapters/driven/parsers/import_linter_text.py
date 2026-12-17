"""import-linter 2.x text output (``lint-imports``): one ``<contract> KEPT|BROKEN [(N ignored imports)]`` line per contract,
a ``Contracts: K kept, B broken.`` summary and a ``Broken contracts`` section with the import chains.

A contract is a check (``tests_total``); a BROKEN one is a finding named after the contract. The number of contract lines
must equal ``K + B`` of the summary: anything else (no summary, no contracts, a mismatch) is ``invalid``, never green.
"""
from __future__ import annotations

import re

from ports.parsers import ParseResult, RawFinding, invalid

_CONTRACT = re.compile(r"^(?P<name>.+) (?P<state>KEPT|BROKEN)(?: \((?P<ignored>\d+) ignored imports?\))?$")
_SUMMARY = re.compile(r"^Contracts: (?P<kept>\d+) kept, (?P<broken>\d+) broken")
_RULER = re.compile(r"^[-=]{3,}$")
_DETAIL_LINES = 20


def _chains(lines: list[str], broken: set[str]) -> dict[str, str]:
    """The text under ``Broken contracts``: a contract name, a ruler, then the lines up to the next contract."""
    start = next((i for i, line in enumerate(lines) if line.strip() == "Broken contracts"), None)
    if start is None:
        return {}
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    i = start + 1
    while i < len(lines):
        line = lines[i].rstrip()
        if line in broken and i + 1 < len(lines) and _RULER.match(lines[i + 1].strip()):
            current = line
            blocks[current] = []
            i += 2
            continue
        if current is not None and line.strip():
            blocks[current].append(line.strip())
        i += 1
    return {name: "\n".join(body[:_DETAIL_LINES]) for name, body in blocks.items()}


class ImportLinterTextParser:
    def parse(self, raw: bytes) -> ParseResult:
        try:
            text = raw.decode("utf-8")
        except UnicodeError:
            return invalid("not UTF-8 text")
        lines = text.splitlines()
        contracts: list[tuple[str, str]] = []
        ignored: dict[str, int] = {}
        summary: re.Match[str] | None = None
        for line in lines:
            if (m := _SUMMARY.match(line.strip())) is not None:
                summary = m
            elif (m := _CONTRACT.match(line.rstrip())) is not None:
                contracts.append((m["name"], m["state"]))
                if m["ignored"] is not None:
                    ignored[m["name"]] = int(m["ignored"])
        if not contracts:
            return invalid("no contract lines (`<name> KEPT|BROKEN`) in the output: nothing was checked")
        if summary is None:
            return invalid("no `Contracts: K kept, B broken.` summary line: the output is cut or is not import-linter's")
        total = int(summary["kept"]) + int(summary["broken"])
        if total != len(contracts):
            return invalid(f"the summary counts {total} contracts but {len(contracts)} contract lines were read")
        names = [name for name, _ in contracts]
        broken = {name for name, state in contracts if state == "BROKEN"}
        chains = _chains(lines, broken)
        findings = [RawFinding(raw_rule=name, path=None, tool_level="error",
                               message=chains.get(name) or f"import-linter contract broken: {name}")
                    for name, state in contracts if state == "BROKEN"]
        return ParseResult(status="ok", tests_total=len(contracts), findings=findings, tool="import-linter",
                           seen_names=names, ignored=ignored)
