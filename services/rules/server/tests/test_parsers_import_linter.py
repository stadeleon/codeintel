"""import-linter 2.x text output (PLAN 2B, Task B1, DESIGN 15.5) on REAL reports of Demo (``testdata/reports/demo``).

``importlinter-green.log``: 4 contracts KEPT, two of them with "(N ignored imports)" (2 and 40).
``importlinter-broken.log``: 3 kept + 1 BROKEN ("services не імпортують routers" with the import chain).
A cut or foreign output is ``invalid`` with a reason, never green. Self-check: 0 findings on the broken log is a RED test.
"""
import unittest

from adapters.driven.parsers.import_linter_text import ImportLinterTextParser
from support import TESTDATA

CL = TESTDATA / "reports" / "demo"
SERVICES = "services не імпортують routers"


def green() -> str:
    return (CL / "importlinter-green.log").read_text(encoding="utf-8")


def broken() -> str:
    return (CL / "importlinter-broken.log").read_text(encoding="utf-8")


class ImportLinterTextTest(unittest.TestCase):
    parser = ImportLinterTextParser()

    def parse(self, text: str):
        return self.parser.parse(text.encode("utf-8"))

    def test_green_has_four_checks_and_no_findings(self):
        res = self.parse(green())
        self.assertEqual((res.status, res.tests_total, res.findings), ("ok", 4, []))
        self.assertEqual(len(res.seen_names), 4)
        self.assertIn(SERVICES, res.seen_names)

    def test_broken_has_four_checks_and_one_finding_named_after_the_contract(self):
        res = self.parse(broken())
        self.assertEqual((res.status, res.tests_total), ("ok", 4))
        self.assertEqual([f.raw_rule for f in res.findings], [SERVICES])  # self-check: 0 here would be a green gate on a break
        self.assertEqual(res.findings[0].tool_level, "error")

    def test_the_chain_of_the_broken_contract_is_in_the_message(self):
        msg = self.parse(broken()).findings[0].message
        self.assertIn("app.services.zz_viol -> app.routers.auth", msg)

    def test_ignored_import_counters_are_read_per_contract(self):
        res = self.parse(green())
        self.assertEqual(sorted(res.ignored.values()), [2, 40])
        self.assertEqual(res.ignored["models не знають про services і routers"], 2)

    def test_the_tool_name_is_import_linter(self):
        self.assertEqual(self.parse(green()).tool, "import-linter")

    def test_no_contracts_line_is_invalid_with_a_reason(self):
        res = self.parse("Analyzed 3 files.\n")
        self.assertEqual(res.status, "invalid")
        self.assertTrue(res.reason)

    def test_no_summary_line_is_invalid(self):
        text = "\n".join(line for line in green().splitlines() if not line.startswith("Contracts:"))
        res = self.parse(text)
        self.assertEqual(res.status, "invalid")
        self.assertIn("summary", res.reason)

    def test_a_summary_count_different_from_the_contract_lines_is_invalid(self):
        res = self.parse(green().replace("Contracts: 4 kept, 0 broken.", "Contracts: 5 kept, 0 broken."))
        self.assertEqual(res.status, "invalid")
        self.assertIn("5", res.reason)

    def test_a_cut_output_with_one_contract_line_less_is_invalid(self):
        lines = [x for x in green().splitlines() if not x.startswith("schemas ")]
        self.assertEqual(self.parse("\n".join(lines)).status, "invalid")

    def test_zero_contracts_summary_is_invalid_not_green(self):
        self.assertEqual(self.parse("Contracts: 0 kept, 0 broken.\n").status, "invalid")

    def test_empty_and_garbage_and_non_utf8_are_invalid_and_never_raise(self):
        for raw in (b"", b"garbage", b"\xff\xfe\x00bad"):
            with self.subTest(raw=raw):
                self.assertEqual(self.parser.parse(raw).status, "invalid")

    def test_a_broken_contract_whose_section_is_missing_still_gives_a_finding(self):
        text = "\n".join(broken().splitlines()[:25])  # cut before the "Broken contracts" section
        res = self.parse(text)
        self.assertEqual([f.raw_rule for f in res.findings], [SERVICES])
        self.assertTrue(res.findings[0].message)

    def test_two_broken_contracts_get_their_own_chains(self):
        text = broken().replace("models не знають про services і routers KEPT (2 ignored imports)",
                                "models не знають про services і routers BROKEN (2 ignored imports)") \
            .replace("Contracts: 3 kept, 1 broken.", "Contracts: 2 kept, 2 broken.") \
            .rstrip() + ("\n\nmodels не знають про services і routers\n"
                         "---------------------------------------\n\n"
                         "app.models.x is not allowed to import app.services.y:\n\n-   app.models.x -> app.services.y (l.3)\n")
        res = self.parse(text)
        by = {f.raw_rule: f.message for f in res.findings}
        self.assertEqual(len(by), 2)
        self.assertIn("app.routers.auth", by[SERVICES])
        self.assertNotIn("app.routers.auth", by["models не знають про services і routers"])
        self.assertIn("app.models.x -> app.services.y", by["models не знають про services і routers"])


if __name__ == "__main__":
    unittest.main()
