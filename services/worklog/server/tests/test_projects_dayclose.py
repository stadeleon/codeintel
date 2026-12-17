"""projects.yaml keys language / time_precision / day_close: validation, defaults, public() form."""
import copy
import json
import os
import unittest
from datetime import date, time

import projects
from demo_scenario import BASE_CFG
from test_projects import GOOD

GOLDEN = os.path.join(os.path.dirname(__file__), "testdata", "demo-golden", "demo-golden.json")


def with_sample(**extra):
    d = copy.deepcopy(GOOD)
    p = {"title": "Sample", "timezone": "Europe/Warsaw",
         "workday": {"start": "09:00", "end": "18:00", "lunch_start": "13:00", "lunch_end": "14:00"},
         "norm_hours": 8, "workdays": ["mon", "tue"], "keys": ["SMP"], "ticket_digits": 2, "since": "2026-11-20"}
    p.update(extra)
    d["projects"]["sample"] = p
    return d


DC = {"enabled": True, "from": "2026-11-20", "close_at": "06:00", "standup": True,
      "git": {"titles": "docs/BACKLOG.md"}}


class DefaultsTest(unittest.TestCase):
    def test_defaults_for_demo(self):
        c = projects.parse(GOOD)[0]["demo"]
        self.assertEqual((c.language, c.time_precision, c.day_close, c.closes_days), ("en", "second", None, False))

    def test_public_unchanged_for_demo(self):
        with open(GOLDEN, encoding="utf-8") as f:
            want = json.load(f)["project_show"]
        got = projects.parse(BASE_CFG)[0]["demo"].public()
        self.assertEqual(got, want)
        self.assertEqual(sorted(got), sorted(["id", "title", "timezone", "workday", "norm_hours", "workdays", "jira",
                                              "keys", "jira_keys", "since", "writes_enabled"]))

    def test_new_fields_are_last_so_positional_constructors_still_work(self):
        names = [f for f in projects.Project.__dataclass_fields__]
        # every field added after the first release has a default and comes after the earlier ones
        self.assertEqual(names[-5:], ["language", "time_precision", "day_close", "jira_property", "repo_env"])

    def test_non_default_language_alone_appears_in_public(self):
        a = projects.parse(with_sample(language="uk"))[0]["sample"].public()
        self.assertEqual(a["language"], "uk")
        self.assertNotIn("time_precision", a)
        self.assertNotIn("day_close", a)

    def test_explicit_defaults_are_not_published(self):
        a = projects.parse(with_sample(language="en", time_precision="second"))[0]["sample"].public()
        self.assertNotIn("language", a)
        self.assertNotIn("time_precision", a)


class ValuesTest(unittest.TestCase):
    def test_sample_like_project(self):
        a = projects.parse(with_sample(language="uk", time_precision="microsecond", day_close=DC))[0]["sample"]
        self.assertEqual((a.language, a.time_precision, a.closes_days), ("uk", "microsecond", True))
        dc = a.day_close
        self.assertEqual((dc.enabled, dc.since, dc.close_at, dc.standup, dc.git, dc.titles),
                         (True, date(2026, 11, 20), time(6), True, True, "docs/BACKLOG.md"))
        self.assertEqual(a.public()["day_close"], {"enabled": True, "from": "2026-11-20", "close_at": "06:00",
                                                   "standup": True, "git": {"titles": "docs/BACKLOG.md"}})

    def test_day_close_defaults(self):
        dc = projects.parse(with_sample(day_close={"enabled": True, "from": "2026-11-20"}))[0]["sample"].day_close
        self.assertEqual((dc.close_at, dc.standup, dc.git, dc.titles), (time(6), False, False, None))

    def test_git_without_titles(self):
        dc = projects.parse(with_sample(language="uk", day_close=dict(DC, git={})))[0]["sample"]
        self.assertEqual((dc.day_close.git, dc.day_close.titles), (True, None))
        self.assertEqual(dc.public()["day_close"]["git"], {})

    def test_disabled_block_does_not_close_days(self):
        a = projects.parse(with_sample(language="uk", day_close=dict(DC, enabled=False)))[0]["sample"]
        self.assertFalse(a.closes_days)
        self.assertIsNotNone(a.day_close)

    def test_day_close_allowed_with_jira_project_too(self):
        d = copy.deepcopy(GOOD)
        d["projects"]["other"]["day_close"] = {"enabled": True, "from": "2026-11-20"}
        self.assertTrue(projects.parse(d)[0]["other"].closes_days)

    def test_yaml_date_object_accepted_for_from(self):
        a = projects.parse(with_sample(day_close={"enabled": True, "from": date(2026, 11, 20)}))[0]["sample"]
        self.assertEqual(a.day_close.since, date(2026, 11, 20))


class ErrorsTest(unittest.TestCase):
    def refuse(self, field, **extra):
        with self.assertRaises(ValueError, msg=field) as cm:
            projects.parse(with_sample(language="uk", **extra))
        self.assertIn(field, str(cm.exception))

    def test_language_and_precision_errors(self):
        with self.assertRaises(ValueError) as cm:
            projects.parse(with_sample(language="de"))
        self.assertIn("sample.language", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            projects.parse(with_sample(time_precision="ms"))
        self.assertIn("sample.time_precision", str(cm.exception))

    def test_day_close_not_a_mapping(self):
        self.refuse("sample.day_close", day_close="yes")

    def test_unknown_field(self):
        self.refuse("sample.day_close.limit", day_close=dict(DC, limit=3))

    def test_enabled_not_bool(self):
        self.refuse("sample.day_close.enabled", day_close=dict(DC, enabled="yes"))

    def test_from_missing_or_not_a_date(self):
        no_from = {k: v for k, v in DC.items() if k != "from"}
        self.refuse("sample.day_close.from", day_close=no_from)
        for bad in ("20.11.2026", "2026-13-01", 20261120, None, ""):
            self.refuse("sample.day_close.from", day_close=dict(DC, **{"from": bad}))

    def test_close_at_not_hhmm(self):
        for bad in ("6", "25:00", "06:00:00", 600, "ab:cd"):
            with self.assertRaises(ValueError, msg=repr(bad)) as cm:
                projects.parse(with_sample(language="uk", day_close=dict(DC, close_at=bad)))
            self.assertIn("sample.day_close.close_at", str(cm.exception))

    def test_close_at_in_dst_hour_refused(self):
        for bad in ("02:00", "02:30", "02:59"):
            self.refuse("sample.day_close.close_at", day_close=dict(DC, close_at=bad))
        for ok in ("01:59", "03:00", "00:00", "23:59"):
            projects.parse(with_sample(language="uk", day_close=dict(DC, close_at=ok)))

    def test_standup_not_bool(self):
        self.refuse("sample.day_close.standup", day_close=dict(DC, standup=1))

    def test_standup_requires_uk(self):
        for lang in ("en", None):
            extra = {} if lang is None else {"language": lang}
            with self.assertRaises(ValueError) as cm:
                projects.parse(with_sample(day_close=DC, **extra))
            self.assertIn("sample.day_close.standup", str(cm.exception))
        projects.parse(with_sample(day_close=dict(DC, standup=False)))   # en without a standup is fine

    def test_git_titles_must_be_a_relative_path_without_dotdot(self):
        for bad in ("/etc/passwd", "../x.md", "docs/../../x", 5, "docs/ BACKLOG.md", ""):
            self.refuse("sample.day_close.git.titles", day_close=dict(DC, git={"titles": bad}))

    def test_git_not_a_mapping_or_unknown_key(self):
        self.refuse("sample.day_close.git", day_close=dict(DC, git="docs/BACKLOG.md"))
        self.refuse("sample.day_close.git", day_close=dict(DC, git={"branch": "dev"}))


class ShippedYamlTest(unittest.TestCase):
    # /projects.yaml is the example the core ships (examples/private/worklog/projects.yaml, mounted by run-tests.sh);
    # the real projects.yaml lives in the private overlay and is checked there
    def test_example_project_without_jira(self):
        ps, default = projects.load(os.environ.get("WORKLOG_PROJECTS", "/projects.yaml"))
        n = ps["notes"]
        self.assertEqual((n.has_jira, n.keys, n.closes_days, n.day_close), (False, ("NOTE",), False, None))
        self.assertEqual((n.language, n.time_precision), ("en", "second"))

    def test_demo_in_example_yaml_has_no_day_close_and_defaults(self):
        c = projects.load(os.environ.get("WORKLOG_PROJECTS", "/projects.yaml"))[0]["demo"]
        self.assertEqual((c.language, c.time_precision, c.day_close), ("en", "second", None))
        for k in ("language", "time_precision", "day_close"):
            self.assertNotIn(k, c.public())


if __name__ == "__main__":
    unittest.main()
