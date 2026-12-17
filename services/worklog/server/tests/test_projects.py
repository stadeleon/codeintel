import os
import unittest
from datetime import date, time

import yaml

import projects

HERE = os.path.dirname(os.path.abspath(__file__))
GOOD = {"default": "demo", "projects": {
    "demo": {"title": "Demo", "timezone": "Europe/Warsaw",
                "workday": {"start": "09:00", "end": "18:00", "lunch_start": "13:00", "lunch_end": "14:00"},
                "norm_hours": 8, "workdays": ["mon", "tue", "wed", "thu", "fri"],
                "jira": {"keys": ["DEMO"], "secrets": "demo.env"}, "since": "2026-11-13", "seed": "/seed"},
    "other": {"timezone": "Europe/Kyiv",
              "workday": {"start": "10:00", "end": "19:00", "lunch_start": "14:00", "lunch_end": "15:00"},
              "norm_hours": 6, "workdays": ["mon", "tue", "wed", "thu", "fri", "sat"],
              "jira": {"keys": ["OPS", "INF"], "secrets": "other.env"}, "since": "2026-11-01",
              "writes_enabled": True}}}


def bad(**patch):
    import copy
    d = copy.deepcopy(GOOD)
    pid, field, value = patch["pid"], patch["field"], patch["value"]
    cur = d["projects"][pid]
    *path, last = field.split(".")
    for k in path:
        cur = cur[k]
    cur[last] = value
    return d


class ProjectsTest(unittest.TestCase):
    def test_projects_yaml_valid(self):
        ps, default = projects.parse(GOOD)
        self.assertEqual(default, "demo")
        c, o = ps["demo"], ps["other"]
        self.assertEqual((c.tz.key, c.norm_min, c.workdays, c.keys, c.writes_enabled),
                         ("Europe/Warsaw", 480, frozenset(range(5)), ("DEMO",), False))
        self.assertEqual((o.window.start, o.norm_min, o.workdays, o.keys, o.writes_enabled, o.since),
                         (time(10), 360, frozenset(range(6)), ("OPS", "INF"), True, date(2026, 11, 1)))
        self.assertNotIn("secrets", str(c.public()))
        self.assertEqual(c.public()["workday"]["lunch_start"], "13:00")

    def test_projects_yaml_errors(self):
        cases = [("demo", "timezone", "Mars/Base"), ("demo", "workday.start", "9"),
                 ("demo", "workday.lunch_start", "19:00"), ("demo", "norm_hours", 7.1),
                 ("demo", "workdays", ["monday"]), ("demo", "jira.keys", ["clic"]),
                 ("demo", "jira.keys", []), ("demo", "jira.secrets", "../x.env"),
                 ("demo", "since", "17.11"), ("demo", "writes_enabled", "yes")]
        for pid, field, value in cases:
            with self.assertRaises(ValueError, msg=field) as cm:
                projects.parse(bad(pid=pid, field=field, value=value))
            self.assertIn(field.split(".")[0], str(cm.exception))
        with self.assertRaises(ValueError):
            projects.parse({"default": "nope", "projects": GOOD["projects"]})
        with self.assertRaises(ValueError):
            projects.parse({"projects": {"Bad Id": GOOD["projects"]["demo"]}})

    def test_shipped_projects_yaml(self):
        path = os.environ.get("WORKLOG_PROJECTS", "/projects.yaml")
        ps, default = projects.load(path)
        # the example the core ships (examples/private/worklog/projects.yaml, mounted by run-tests.sh); the real
        # projects.yaml lives in the private overlay and is checked there
        self.assertEqual(default, "demo")
        c = ps["demo"]
        self.assertEqual((c.keys, c.norm_min, c.since), (("DEMO",), 480, date(2026, 1, 1)))
        self.assertIsInstance(c.writes_enabled, bool)
        with open(path) as f:
            text = f.read().lower()
        for word in ("token", "password", "@"):
            self.assertNotIn(word, text.replace("jira_api_token", ""))


    def test_norm_zero_or_negative_refused(self):
        for v in (0, -8, 0.0):
            with self.assertRaises(ValueError):
                projects.parse(bad(pid="demo", field="norm_hours", value=v))

    def test_norm_bool_refused(self):
        with self.assertRaises(ValueError):
            projects.parse(bad(pid="demo", field="norm_hours", value=True))


    def _local(self, **extra):
        import copy
        d = copy.deepcopy(GOOD)
        p = {k: v for k, v in d["projects"]["other"].items() if k not in ("jira", "writes_enabled")}
        p.update({"keys": ["SMP"]}, **extra)
        d["projects"]["sample"] = p
        return d

    def test_project_without_jira(self):
        ps, _ = projects.parse(self._local(ticket_digits=2))
        a = ps["sample"]
        self.assertEqual((a.has_jira, a.secrets, a.keys, a.writes_enabled, a.ticket_digits),
                         (False, None, ("SMP",), False, 2))
        self.assertTrue(ps["demo"].has_jira)
        self.assertEqual((ps["demo"].ticket_digits, a.public()["jira"], a.public()["jira_keys"], a.public()["keys"]),
                         (0, False, [], ["SMP"]))

    def test_project_without_jira_errors(self):
        for extra, field in [({"writes_enabled": True}, "writes_enabled"), ({"keys": []}, "keys"),
                             ({"keys": ["ava"]}, "keys"), ({"ticket_digits": 9}, "ticket_digits"),
                             ({"ticket_digits": True}, "ticket_digits"), ({"jira": "SMP"}, "jira")]:
            with self.assertRaises(ValueError, msg=extra) as cm:
                projects.parse(self._local(**extra))
            self.assertIn(f"sample.{field}", str(cm.exception))
        # у проєкту з Jira ключі лише в jira.keys і без нулів попереду
        for field, value in (("keys", ["DEMO"]), ("ticket_digits", 2)):
            with self.assertRaises(ValueError) as cm:
                projects.parse(bad(pid="demo", field=field, value=value))
            self.assertIn(f"demo.{field}", str(cm.exception))

    def test_key_overlap_refused_with_and_without_jira(self):
        with self.assertRaises(ValueError) as cm:
            projects.parse(self._local(keys=["SMP", "DEMO"]))
        self.assertIn("DEMO", str(cm.exception))
        self.assertIn("sample.keys", str(cm.exception))
        import copy
        d = self._local()
        d["projects"]["sample2"] = copy.deepcopy(d["projects"]["sample"])
        with self.assertRaises(ValueError) as cm:
            projects.parse(d)
        self.assertIn("SMP", str(cm.exception))

    def test_key_overlap_refused(self):
        import copy
        d = copy.deepcopy(GOOD)
        d["projects"]["other"]["jira"]["keys"] = ["OPS", "DEMO"]
        with self.assertRaises(ValueError) as cm:
            projects.parse(d)
        self.assertIn("DEMO", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
