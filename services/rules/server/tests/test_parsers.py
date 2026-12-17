"""Report parsers and their self-check (PLAN Task 8, DESIGN 4.1 / 4.3, 12 A6).

Fixtures are REAL reports (``testdata/reports``), produced on 29.11.2026:
  sample/vitest-web-green.xml            Vitest ``--reporter=junit``: src/architecture.test.ts + build/page-policy.test.ts
                                           (72 tests, 0 failures)
  sample/vitest-web-stale-dist.xml       the same plus build/dist-graph.test.ts against a stale ``web/dist``
                                           (96 tests, 2 REAL failures)
  sample/pytest-server-architecture.xml  pytest ``--junitxml`` of server/tests/test_architecture.py (481 tests, green)
  sample/pytest-tools-architecture.xml   tools/tests/test_architecture.py (5 tests, green)
  sample/go-test-helper-domain.jsonl     ``go test -json ./internal/domain/...`` of the helper (green)
  semgrep/findings.sarif, clean.sarif      Semgrep 1.183.0 ``--sarif`` over semgrep/bad.py with semgrep/rules.yml
Failing variants of the green reports are produced IN the tests by flipping one test (a deliberate failure).

Self-check (TEST/GATE rule: a gate has a red case): zero findings where the fixture has findings is a RED test here.

Interface (``ports.parsers``, adapters in ``adapters.driven.parsers``):
    SarifParser / JUnitParser / GoTestJsonParser / CanonicalParser   (no-arg constructors)   .parse(raw: bytes)
    -> ParseResult(status "ok"|"failed"|"invalid", tests_total int|None, findings list[RawFinding], tool, tool_version)
    RawFinding(raw_rule, path, line, symbol, message, test_id, tool_level, partial_fingerprint, value, threshold, unit)
    Test reports: raw_rule == test_id == the test NAME (JUnit ``name``, go ``Test``); path == JUnit ``classname`` /
    go ``Package``.  SARIF: raw_rule == result.ruleId; tool_level is the SARIF level ("note"|"warning"|"error"),
    taken from the rule's defaultConfiguration when the result has none (Semgrep does that).
    The parsers know nothing about catalogue rules and never raise on bad input: garbage is ``invalid``.
"""
import json
import signal
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from adapters.driven.parsers.canonical import CanonicalParser
from adapters.driven.parsers.go_test_json import GoTestJsonParser
from adapters.driven.parsers.junit import JUnitParser
from adapters.driven.parsers.sarif import SarifParser
from support import TESTDATA

R = TESTDATA / "reports"
AVA = R / "sample"


def raw(path: Path) -> bytes:
    return path.read_bytes()


def flip_first_testcase(xml: bytes, child: str = "failure") -> tuple[bytes, str]:
    """Add a <failure>/<error> to the first testcase of a JUnit report; returns (xml, that test's name)."""
    root = ET.fromstring(xml)
    tc = next(root.iter("testcase"))
    node = ET.SubElement(tc, child, {"message": "deliberate failure", "type": "AssertionError"})
    node.text = "deliberate failure"
    return ET.tostring(root), tc.get("name")


class JUnitTest(unittest.TestCase):
    parser = JUnitParser()

    def test_vitest_green_has_no_findings(self):
        res = self.parser.parse(raw(AVA / "vitest-web-green.xml"))
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.tests_total, 72)
        self.assertEqual(list(res.findings), [])

    def test_vitest_with_real_failures_gives_one_finding_per_failed_test(self):
        res = self.parser.parse(raw(AVA / "vitest-web-stale-dist.xml"))
        self.assertIn(res.status, ("ok", "failed"))
        self.assertEqual(res.tests_total, 96)
        self.assertEqual(len(res.findings), 2, "self-check: 0 findings where the report has failures is red")
        ids = {f.test_id for f in res.findings}
        self.assertTrue(any(i.startswith("dist is the dist of the current sources (SMP-36 R25) > the dist exists")
                            for i in ids), ids)
        self.assertTrue(any("frames.html is a page of its own" in i for i in ids), ids)
        for f in res.findings:
            self.assertEqual(f.raw_rule, f.test_id)
            self.assertEqual(f.path, "build/dist-graph.test.ts")
            self.assertTrue(f.message)

    def test_pytest_server_green_and_deliberate_failure(self):
        green = raw(AVA / "pytest-server-architecture.xml")
        res = self.parser.parse(green)
        self.assertEqual((res.status, res.tests_total, list(res.findings)), ("ok", 481, []))
        bad, name = flip_first_testcase(green)
        res = self.parser.parse(bad)
        self.assertEqual(res.tests_total, 481)
        self.assertEqual([f.test_id for f in res.findings], [name])
        self.assertEqual(res.findings[0].path, "tests.test_architecture")

    def test_pytest_tools_green_and_deliberate_failure(self):
        green = raw(AVA / "pytest-tools-architecture.xml")
        res = self.parser.parse(green)
        self.assertEqual((res.status, res.tests_total, list(res.findings)), ("ok", 5, []))
        bad, name = flip_first_testcase(green)
        self.assertEqual([f.test_id for f in self.parser.parse(bad).findings], [name])

    def test_error_elements_are_findings_too(self):
        bad, name = flip_first_testcase(raw(AVA / "pytest-tools-architecture.xml"), child="error")
        self.assertEqual([f.test_id for f in self.parser.parse(bad).findings], [name])

    def test_skipped_tests_are_not_findings_and_not_counted_as_run(self):
        xml = (b'<testsuites><testsuite name="s" tests="2"><testcase classname="m" name="a"/>'
               b'<testcase classname="m" name="b"><skipped message="why"/></testcase></testsuite></testsuites>')
        res = self.parser.parse(xml)
        self.assertEqual((res.status, res.tests_total, res.tests_skipped, list(res.findings)), ("ok", 1, 1, []))

    def test_a_single_testsuite_root_is_accepted(self):
        xml = b'<testsuite name="s" tests="1"><testcase classname="m" name="a"/></testsuite>'
        res = self.parser.parse(xml)
        self.assertEqual((res.status, res.tests_total), ("ok", 1))

    def test_zero_tests_is_invalid_not_green(self):
        for xml in (b'<testsuites name="vitest tests" tests="0" failures="0" errors="0" time="0"></testsuites>',
                    b'<testsuite name="s" tests="0"/>', b"<testsuites/>"):
            with self.subTest(xml=xml):
                res = self.parser.parse(xml)
                self.assertEqual(res.status, "invalid")
                self.assertEqual(list(res.findings), [])

    def test_garbage_is_invalid_and_never_raises(self):
        for data in (b"", b"   ", b"not xml at all", b'{"json": true}', b"<testsuite", b"\x00\x01\x02",
                     b"<html><body/></html>"):
            with self.subTest(data=data[:20]):
                self.assertEqual(self.parser.parse(data).status, "invalid")

    def test_entity_expansion_bomb_is_refused_quickly(self):
        bomb = (b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
                b'<!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
                b'<!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">'
                b'<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">'
                b'<!ENTITY lol4 "&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;">'
                b'<!ENTITY lol5 "&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;">'
                b'<!ENTITY lol6 "&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;">'
                b'<!ENTITY lol7 "&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;">'
                b'<!ENTITY lol8 "&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;">'
                b'<!ENTITY lol9 "&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;">]>'
                b'<testsuite name="x" tests="1"><testcase classname="m" name="&lol9;"/></testsuite>')

        def on_alarm(*_):
            raise AssertionError("the parser hangs on an entity expansion bomb")

        old = signal.signal(signal.SIGALRM, on_alarm)
        signal.alarm(20)  # a safety net for the test run, not a wait
        try:
            started = time.monotonic()
            res = self.parser.parse(bomb)
            elapsed = time.monotonic() - started
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
        self.assertEqual(res.status, "invalid")
        self.assertLess(elapsed, 5)

    def test_external_entities_are_never_resolved(self):
        xxe = (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
               b'<testsuite name="x" tests="1"><testcase classname="m" name="&e;"/></testsuite>')
        res = self.parser.parse(xxe)
        self.assertEqual(res.status, "invalid")
        self.assertNotIn("root:", repr(res))


class GoTestJsonTest(unittest.TestCase):
    parser = GoTestJsonParser()
    green = AVA / "go-test-helper-domain.jsonl"

    def events(self):
        return [json.loads(line) for line in self.green.read_text().splitlines() if line.strip()]

    def test_green_run_has_no_findings_and_counts_tests(self):
        ev = self.events()
        expected = len({(e["Package"], e["Test"]) for e in ev if e.get("Test") and e["Action"] in
                        ("pass", "fail", "skip")})
        self.assertGreater(expected, 10)
        res = self.parser.parse(raw(self.green))
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.tests_total, expected)
        self.assertEqual(list(res.findings), [])

    def test_a_deliberately_failed_test_is_a_finding_with_its_name_and_package(self):
        victim = "TestBackoffGrowsAndCaps"
        lines = []
        for line in self.green.read_text().splitlines():
            e = json.loads(line)
            if e.get("Test") == victim and e["Action"] == "pass":
                e["Action"] = "fail"
            if "Test" not in e and e["Action"] == "pass":  # package verdict follows its tests
                e["Action"] = "fail"
            lines.append(json.dumps(e))
        res = self.parser.parse("\n".join(lines).encode())
        self.assertEqual([f.test_id for f in res.findings], [victim], "self-check: red when 0 findings")
        self.assertEqual(res.findings[0].raw_rule, victim)
        self.assertEqual(res.findings[0].path, "github.com/sample/helper/internal/domain")

    def test_no_run_events_is_invalid(self):
        only_start = '{"Time":"2026-11-29T22:37:18Z","Action":"start","Package":"p"}\n' \
                     '{"Time":"2026-11-29T22:37:18Z","Action":"pass","Package":"p"}\n'
        for data in (only_start.encode(), b"", b"not json", b"{}", b"[]"):
            with self.subTest(data=data[:20]):
                self.assertEqual(self.parser.parse(data).status, "invalid")

    def test_build_output_lines_between_events_do_not_break_parsing(self):
        data = b"# some build chatter\n" + raw(self.green)
        res = self.parser.parse(data)
        self.assertEqual(res.status, "ok")


class SarifTest(unittest.TestCase):
    parser = SarifParser()

    def test_semgrep_findings(self):
        res = self.parser.parse(raw(R / "semgrep" / "findings.sarif"))
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.tool, "Semgrep OSS")
        self.assertEqual(res.tool_version, "1.183.0")
        self.assertEqual(len(res.findings), 2, "self-check: red when 0 findings")
        by_rule = {f.raw_rule: f for f in res.findings}
        self.assertEqual(set(by_rule), {"rules.no-print-debug", "rules.no-eval"})
        p = by_rule["rules.no-print-debug"]
        self.assertEqual((p.path, p.line), ("tree/bad.py", 2))
        self.assertEqual(p.message, "Do not leave print() calls in service code")
        # the result has no level: it comes from the rule's defaultConfiguration
        self.assertEqual(p.tool_level, "warning")
        self.assertEqual(by_rule["rules.no-eval"].tool_level, "error")
        self.assertEqual(by_rule["rules.no-eval"].line, 3)

    def test_semgrep_login_placeholder_is_not_a_fingerprint(self):
        res = self.parser.parse(raw(R / "semgrep" / "findings.sarif"))
        for f in res.findings:  # Semgrep puts "requires login" into ``fingerprints``; that is not a fingerprint
            self.assertIsNone(f.partial_fingerprint)

    def test_semgrep_clean_run_is_ok_with_no_findings(self):
        res = self.parser.parse(raw(R / "semgrep" / "clean.sarif"))
        self.assertEqual((res.status, list(res.findings)), ("ok", []))

    def test_partial_fingerprints_are_kept(self):
        doc = json.loads(raw(R / "semgrep" / "findings.sarif"))
        doc["runs"][0]["results"][0]["partialFingerprints"] = {"primaryLocationLineHash": "abc123"}
        res = self.parser.parse(json.dumps(doc).encode())
        self.assertEqual(res.findings[0].partial_fingerprint, "abc123")

    def test_result_level_beats_the_rule_default(self):
        doc = json.loads(raw(R / "semgrep" / "findings.sarif"))
        doc["runs"][0]["results"][0]["level"] = "note"
        res = self.parser.parse(json.dumps(doc).encode())
        self.assertEqual(res.findings[0].tool_level, "note")

    def test_result_without_location_has_no_path_and_line(self):
        doc = json.loads(raw(R / "semgrep" / "findings.sarif"))
        del doc["runs"][0]["results"][0]["locations"]
        res = self.parser.parse(json.dumps(doc).encode())
        self.assertEqual(len(res.findings), 2)
        f = res.findings[0]
        self.assertEqual((f.path, f.line), (None, None))

    def test_several_runs_are_all_read(self):
        doc = json.loads(raw(R / "semgrep" / "findings.sarif"))
        doc["runs"].append(json.loads(json.dumps(doc["runs"][0])))
        res = self.parser.parse(json.dumps(doc).encode())
        self.assertEqual(len(res.findings), 4)

    def test_a_tool_that_reports_its_own_failure_is_not_ok(self):
        doc = json.loads(raw(R / "semgrep" / "clean.sarif"))
        doc["runs"][0]["invocations"][0]["executionSuccessful"] = False
        res = self.parser.parse(json.dumps(doc).encode())
        self.assertIn(res.status, ("failed", "invalid"))

    def test_sarif_without_runs_is_invalid(self):
        for doc in ({"version": "2.1.0", "runs": []}, {"version": "2.1.0"}, {}, {"runs": "x"}, [], 5):
            with self.subTest(doc=doc):
                self.assertEqual(self.parser.parse(json.dumps(doc).encode()).status, "invalid")

    def test_garbage_is_invalid_and_never_raises(self):
        for data in (b"", b"not json", b"<xml/>", b"\x00\x01"):
            with self.subTest(data=data):
                self.assertEqual(self.parser.parse(data).status, "invalid")


class CanonicalTest(unittest.TestCase):
    """Canonical JSON: {"tool", "tool_version"?, "tests_total": int >= 1, "findings": [ {rule_id, ...} ]}."""

    parser = CanonicalParser()

    @staticmethod
    def doc(**kw):
        base = {"tool": "repo-check", "tool_version": "1.0", "tests_total": 3, "findings": []}
        base.update(kw)
        return json.dumps(base).encode()

    def test_green(self):
        res = self.parser.parse(self.doc())
        self.assertEqual((res.status, res.tests_total, list(res.findings)), ("ok", 3, []))
        self.assertEqual((res.tool, res.tool_version), ("repo-check", "1.0"))

    def test_violation_keeps_the_rule_id_and_place(self):
        res = self.parser.parse(self.doc(findings=[{"rule_id": "VER-004", "message": "the gate printed no digest",
                                                   "path": "scripts/check.sh", "line": 12}]))
        self.assertEqual(res.status, "ok")
        f = res.findings[0]
        self.assertEqual((f.raw_rule, f.message, f.path, f.line), ("VER-004", "the gate printed no digest",
                                                                  "scripts/check.sh", 12))

    def test_measurement_with_a_number_and_without(self):
        res = self.parser.parse(self.doc(findings=[
            {"rule_id": "TEST-016", "message": "suite time", "value": 12.5, "threshold": 10, "unit": "s"},
            {"rule_id": "TEST-017", "message": "not measured", "value": None, "threshold": 10, "unit": "s"}]))
        a, b = res.findings
        self.assertEqual((a.value, a.threshold, a.unit), (12.5, 10, "s"))
        self.assertIsNone(b.value)
        self.assertEqual(b.threshold, 10)

    def test_level_symbol_and_test_id_are_kept(self):
        res = self.parser.parse(self.doc(findings=[{"rule_id": "X-1", "level": "warning", "symbol": "pkg.f",
                                                   "test_id": "t1", "message": "m"}]))
        f = res.findings[0]
        self.assertEqual((f.tool_level, f.symbol, f.test_id), ("warning", "pkg.f", "t1"))

    def test_zero_checks_is_invalid_not_green(self):
        for tt in (0, -1, None, "3", 1.5, True):
            with self.subTest(tests_total=tt):
                self.assertEqual(self.parser.parse(self.doc(tests_total=tt)).status, "invalid")

    def test_malformed_documents_are_invalid(self):
        bad = [b"", b"not json", b"[]", b"5", b'{"tool": "x"}', self.doc(tool=""), self.doc(findings="x"),
               self.doc(findings=[{"message": "no rule id"}]), self.doc(findings=[5]),
               self.doc(findings=[{"rule_id": ""}])]
        for data in bad:
            with self.subTest(data=data[:30]):
                self.assertEqual(self.parser.parse(data).status, "invalid")


class SelfCheckTest(unittest.TestCase):
    """The red cases of the fixtures themselves: they must really contain what the tests above claim."""

    def test_fixtures_contain_failures_where_the_tests_expect_them(self):
        self.assertEqual((AVA / "vitest-web-stale-dist.xml").read_text().count("<failure"), 2)
        self.assertEqual((AVA / "vitest-web-green.xml").read_text().count("<failure"), 0)
        self.assertEqual(json.loads((R / "semgrep" / "findings.sarif").read_text())["runs"][0]["results"].__len__(), 2)
        self.assertEqual(json.loads((R / "semgrep" / "clean.sarif").read_text())["runs"][0]["results"], [])


if __name__ == "__main__":
    unittest.main()
