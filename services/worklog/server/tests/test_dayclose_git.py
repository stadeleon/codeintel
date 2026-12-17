"""Closer + git: commits and titles in the snapshot, commits-only days, git failures never stop the closing."""
import os
import unittest

import closer
from daytest_env import SAMPLE, DayEnv
from gitfixture import FixtureRepo, ts

GIT_AVA = dict(SAMPLE, day_close=dict(SAMPLE["day_close"], git={"titles": "docs/BACKLOG.md"}))
BACKLOG = "| ID | Задача |\n|---|---|\n| SMP-01 | Перша задача (деталі) |\n| SMP-02 | Друга задача |\n| SMP-09 | Невикористана |\n"


class GitDayEnv(DayEnv):
    SMP = GIT_AVA

    def setUp(self):
        super().setUp()
        self.git_dir = os.path.join(self.tmp.name, "repo")
        self.fx = FixtureRepo(self.git_dir)
        self.addCleanup(self.fx.close)
        self.fx.commit("backlog", ts("2026-11-20T09:00"), files={"docs/BACKLOG.md": BACKLOG}, ref="refs/heads/dev")
        self.svc.git = closer.GitSource(os.path.join(self.git_dir, ".git"), "dev")


class GitSnapshotTest(GitDayEnv):
    def test_commits_and_titles_in_snapshot_and_standup(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "Робота.")
        self.fx.commit("feat(SMP-1): перше", ts("2026-11-28T10:30", 60), ref="refs/heads/dev")      # 09:30Z, 10:30 local
        self.fx.commit("docs(SMP-2): без часу", ts("2026-11-28T21:00", 60), ref="refs/heads/dev")   # 22:00 local
        self.fx.commit("chore: без ключа", ts("2026-11-28T12:00", 60), ref="refs/heads/dev")
        s = self.close("2026-11-28")["snapshot"]
        self.assertIsNone(s["commits_error"])
        self.assertEqual([(c["at"], c["tickets"], c["subject"], len(c["sha"])) for c in s["commits"]],
                         [("10:30", ["SMP-01"], "feat(SMP-1): перше", 8), ("12:00", [], "chore: без ключа", 8),
                          ("21:00", ["SMP-02"], "docs(SMP-2): без часу", 8)])
        self.assertEqual(s["titles"], {"SMP-01": "Перша задача", "SMP-02": "Друга задача"})   # SMP-09 not in the day
        text = self.st.standup_get(self.st.day_row("2026-11-28")["standup_id"])["text"]
        self.assertIn("- SMP-01 — 1 год: Перша задача.", text)
        self.assertIn("Коміти: ", text)
        self.assertIn("- SMP-02: 1 (", text)
        self.assertIn("- інше: 1 (", text)

    def test_commits_are_bucketed_by_the_project_calendar_day_not_utc(self):
        self.fx.commit("late SMP-1", ts("2026-11-28T23:30", 0), ref="refs/heads/dev")      # 00:30 on the 29th in Warsaw
        self.fx.commit("early SMP-1", ts("2026-11-28T22:30", 0), ref="refs/heads/dev")     # 23:30 on the 28th
        self.assertEqual([c["subject"] for c in self.close("2026-11-28")["snapshot"]["commits"]], ["early SMP-1"])
        self.assertEqual([c["at"] for c in self.close("2026-11-29")["snapshot"]["commits"]], ["00:30"])

    def test_commits_only_day_has_a_standup(self):
        self.fx.commit("feat(SMP-1): тільки коміт", ts("2026-11-28T10:00"), ref="refs/heads/dev")
        row = self.close("2026-11-28")
        self.assertEqual(row["snapshot"]["calendar_sec"], 0.0)
        self.assertIsNotNone(row["standup_id"])
        text = self.st.standup_get(row["standup_id"])["text"]
        self.assertIn("Фактичний час дня: 0 хв (записів часу немає).", text)
        self.assertIn("Коміти без записаного часу:", text)

    def test_day_without_work_and_commits_has_no_standup(self):
        self.assertIsNone(self.close("2026-11-27")["standup_id"])

    def test_commits_do_not_change_hours(self):
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00")
        before = self.close("2026-11-28")["snapshot"]["calendar_sec"]
        self.svc.day_reopen("2026-11-28", "x")
        for i in range(5):
            self.fx.commit(f"feat(SMP-1): n{i}", ts(f"2026-11-28T1{i}:00"), ref="refs/heads/dev")
        self.assertEqual(self.close("2026-11-28")["snapshot"]["calendar_sec"], before)

    def test_unavailable_git_gives_null_commits_error_note_and_still_closes(self):
        self.svc.git = closer.GitSource(os.path.join(self.tmp.name, "gone", "secret-dir"), "dev")
        self.add(["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "Робота.")
        row = self.close("2026-11-28")
        s = row["snapshot"]
        self.assertEqual((row["state"], s["commits"], s["titles"]), ("closed", None, {}))
        self.assertTrue(s["commits_error"])
        self.assertNotIn("secret-dir", s["commits_error"])
        text = self.st.standup_get(row["standup_id"])["text"]
        self.assertIn("Коміти недоступні:", text)
        self.assertNotIn("secret-dir", text)
        self.assertEqual(self.svc.day_tick()[0], "2026-11-20")   # the closer carries on

    def test_missing_backlog_branch_keeps_commits_but_reports_the_error(self):
        self.svc.git = closer.GitSource(os.path.join(self.git_dir, ".git"), "nope")
        self.fx.commit("feat(SMP-1): x", ts("2026-11-28T10:00"), ref="refs/heads/dev")
        s = self.close("2026-11-28")["snapshot"]
        self.assertEqual(len(s["commits"]), 1)
        self.assertIn("nope", s["commits_error"])
        self.assertEqual(s["titles"], {})

    def test_git_not_configured_means_no_commits_and_no_error(self):
        self.svc.git = None
        s = self.close("2026-11-28")["snapshot"]
        self.assertEqual((s["commits"], s["commits_error"], s["titles"]), (None, None, {}))

    def test_git_is_read_outside_the_transaction(self):
        seen = []
        real = closer.gitlog.commits_in

        def spy(*a, **kw):
            seen.append(self.db._depth)
            return real(*a, **kw)
        closer.gitlog.commits_in = spy
        try:
            self.close("2026-11-28")
        finally:
            closer.gitlog.commits_in = real
        self.assertEqual(seen, [0])


class GitSourceForTest(unittest.TestCase):
    def project(self, git):
        import projects
        from daytest_env import SAMPLE
        from demo_scenario import BASE_CFG
        import copy
        cfg = copy.deepcopy(BASE_CFG)
        cfg["projects"]["sample"] = dict(SAMPLE, day_close=dict(SAMPLE["day_close"], **({"git": git} if git is not None else {})))
        return projects.parse(cfg)[0]

    def test_none_without_git_block_and_for_demo(self):
        ps = self.project(None)
        self.assertIsNone(closer.git_source_for(ps["sample"]))
        self.assertIsNone(closer.git_source_for(ps["demo"]))

    def test_directory_per_project_and_branch_from_registry_mapping(self):
        p = self.project({"titles": "docs/BACKLOG.md"})["sample"]
        s = closer.git_source_for(p, base="/run/g", branches="other=main,sample=dev")
        self.assertEqual((s.git_dir, s.branch), ("/run/g/sample", "dev"))
        self.assertIsNone(closer.git_source_for(p, base="/run/g", branches="").branch)


if __name__ == "__main__":
    unittest.main()
