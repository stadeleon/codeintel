"""dependency-cruiser ``--output-type json`` (PLAN 2B, Task B1) on REAL reports of Demo's frontend.

green: 5 forbidden rules, 0 violations; violation: ``lib-not-ui`` from src/lib/zz_viol.ts (error). The mapping's
``path_prefix`` is applied by the run ingest (see test_path_prefix.py), not by the parser.
"""
import json
import unittest

from adapters.driven.parsers.depcruise_json import DepcruiseJsonParser
from support import TESTDATA

CL = TESTDATA / "reports" / "demo"
RULES = ["no-circular", "lib-not-ui", "hooks-not-pages", "ui-primitives-pure", "src-not-tests"]


def doc(name: str) -> dict:
    return json.loads((CL / name).read_text(encoding="utf-8"))


class DepcruiseJsonTest(unittest.TestCase):
    parser = DepcruiseJsonParser()

    def parse(self, d):
        return self.parser.parse(json.dumps(d).encode())

    def test_green_counts_one_check_per_forbidden_rule_and_has_no_findings(self):
        res = self.parser.parse((CL / "depcruise-frontend-green.json").read_bytes())
        self.assertEqual((res.status, res.tests_total, res.findings), ("ok", 5, []))
        self.assertEqual(res.seen_names, RULES)

    def test_violation_is_a_finding_named_after_the_rule_with_the_report_path(self):
        res = self.parser.parse((CL / "depcruise-frontend-violation.json").read_bytes())
        self.assertEqual(res.tests_total, 5)
        self.assertEqual(len(res.findings), 1)  # self-check: a gate that sees 0 here is green on a violation
        f = res.findings[0]
        self.assertEqual((f.raw_rule, f.path, f.target, f.tool_level),
                         ("lib-not-ui", "src/lib/zz_viol.ts", "src/components/ui/alert-dialog.tsx", "error"))
        self.assertEqual(res.tool, "dependency-cruiser")

    def test_severity_names_map_to_levels(self):
        d = doc("depcruise-frontend-violation.json")
        for sev, level in (("warn", "warning"), ("info", "note"), ("error", "error")):
            with self.subTest(sev=sev):
                d["summary"]["violations"][0]["rule"]["severity"] = sev
                self.assertEqual(self.parse(d).findings[0].tool_level, level)

    def test_no_summary_is_invalid(self):
        res = self.parse({"modules": []})
        self.assertEqual(res.status, "invalid")
        self.assertIn("summary", res.reason)

    def test_summary_without_the_rule_set_is_invalid(self):
        d = doc("depcruise-frontend-green.json")
        del d["summary"]["ruleSetUsed"]
        self.assertEqual(self.parse(d).status, "invalid")

    def test_an_empty_forbidden_list_is_invalid_not_green(self):
        d = doc("depcruise-frontend-green.json")
        d["summary"]["ruleSetUsed"]["forbidden"] = []
        self.assertEqual(self.parse(d).status, "invalid")

    def test_a_violation_without_a_rule_name_is_invalid(self):
        d = doc("depcruise-frontend-violation.json")
        del d["summary"]["violations"][0]["rule"]["name"]
        self.assertEqual(self.parse(d).status, "invalid")

    def test_not_json_and_not_utf8_are_invalid_and_never_raise(self):
        for raw in (b"", b"not json", b"[]", b"\xff\xfe", b"null"):
            with self.subTest(raw=raw):
                self.assertEqual(self.parser.parse(raw).status, "invalid")


if __name__ == "__main__":
    unittest.main()
