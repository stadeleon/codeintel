"""JUnit XML (Vitest ``--reporter=junit``, pytest ``--junitxml``). Parsed with defusedxml: DTDs are refused, so entity
expansion bombs and external entities never get evaluated."""
from __future__ import annotations

import xml.etree.ElementTree as ET

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring

from ports.parsers import ParseResult, RawFinding, invalid


class JUnitParser:
    def parse(self, raw: bytes) -> ParseResult:
        try:
            root = fromstring(raw, forbid_dtd=True)
        except (ET.ParseError, DefusedXmlException, ValueError, UnicodeError):
            return invalid("not a well-formed XML report (or it carries a DTD)")
        if root.tag not in ("testsuites", "testsuite"):
            return invalid("not a JUnit report: the root is <%s>" % root.tag)
        cases = list(root.iter("testcase"))
        if not cases:
            return invalid("the report contains no tests (0 testcases)")
        skipped = [c for c in cases if c.find("skipped") is not None]
        if len(skipped) == len(cases):
            return invalid(f"all {len(cases)} tests of the report were skipped: nothing was checked")
        findings: list[RawFinding] = []
        for case in cases:
            bad = case.find("failure")
            if bad is None:
                bad = case.find("error")
            if bad is None:
                continue
            name = case.get("name") or "(unnamed test)"
            message = (bad.get("message") or (bad.text or "")).strip()
            findings.append(RawFinding(raw_rule=name, test_id=name, path=case.get("classname"),
                                       message=message[:2000], tool_level="error"))
        ran = [c for c in cases if c not in skipped]
        return ParseResult(status="ok", tests_total=len(ran), tests_skipped=len(skipped), findings=findings, tool=root.get("name"),
                           seen_names=[c.get("name") or "(unnamed test)" for c in cases],
                           ran_names=[c.get("name") or "(unnamed test)" for c in ran])
