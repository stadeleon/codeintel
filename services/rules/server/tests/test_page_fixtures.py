"""The JSON fixtures of the page-logic tests (tests/js/fixtures) must keep the shape of the REAL API answers.

The fixtures are generated from the live service by ``tests/js/gen_page_fixtures.py``.  Here the same scenario is built
again and the two are compared by SHAPE (keys and value types; values such as commit SHAs and timestamps differ per
run).  The filter-parity cases are compared exactly: they come from the domain, not from the pages.
When this test fails, either the API changed (regenerate the fixtures and review the JS tests) or a fixture was
edited by hand.
"""
import importlib.util
import json
import unittest
from pathlib import Path

JS = Path(__file__).resolve().parent / "js"


def shape(value):
    if isinstance(value, dict):
        return {k: shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        uniq = {json.dumps(shape(v), sort_keys=True) for v in value}
        return [json.loads(u) for u in sorted(uniq)]
    return type(value).__name__


def load_generator():
    spec = importlib.util.spec_from_file_location("gen_page_fixtures", JS / "gen_page_fixtures.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FixtureShapeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.live = {k: v for k, v in load_generator().build().items() if not k.startswith("_")}

    def test_every_fixture_file_is_one_the_generator_makes_and_the_other_way_round(self):
        files = {p.stem for p in (JS / "fixtures").glob("*.json")}
        self.assertEqual(files, set(self.live))

    def test_each_fixture_has_the_shape_of_the_live_answer(self):
        for name, live in self.live.items():
            with self.subTest(fixture=name):
                stored = json.loads((JS / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))
                self.assertEqual(shape(stored), shape(live))

    def test_filter_parity_cases_are_exactly_what_the_domain_says(self):
        stored = json.loads((JS / "fixtures" / "filter-parity.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["cases"], self.live["filter-parity"]["cases"])
        self.assertEqual(len(stored["rules"]), 149)


if __name__ == "__main__":
    unittest.main()
