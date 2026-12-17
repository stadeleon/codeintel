"""gitlog.py against a dulwich-built repository: author dates, ref selection, ticket extraction, packs, backlog titles."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from dulwich import porcelain

import gitlog
from gitfixture import FixtureRepo, ts
from store import normalize_ticket

UTC = timezone.utc
KEYS = ("SMP",)


def norm(t):
    return normalize_ticket(t, KEYS, 2)


def win(a, b):
    return (datetime.fromisoformat(a).replace(tzinfo=UTC), datetime.fromisoformat(b).replace(tzinfo=UTC))


class GitCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "repo")
        self.fx = FixtureRepo(self.path)
        self.addCleanup(self.fx.close)

    def commits(self, a, b, git_dir=None):
        lo, hi = win(a, b)
        return gitlog.commits_in(git_dir or os.path.join(self.path, ".git"), lo, hi, KEYS, norm)


class CommitsTest(GitCase):
    def test_commits_by_author_date_in_window_with_zones(self):
        # the same UTC instant written in three zones; two other commits sit outside the window
        self.fx.commit("docs(SMP-1): +0100", ts("2026-11-28T11:00", 60))
        self.fx.commit("feat(SMP-2): -0500", ts("2026-11-28T05:00", -300))     # 10:00Z
        self.fx.commit("fix(SMP-3): +0200", ts("2026-11-28T12:00", 120))       # 10:00Z
        self.fx.commit("before", ts("2026-11-27T23:59:59", 0))
        self.fx.commit("after (SMP-9)", ts("2026-11-29T00:00:00", 0))
        got = self.commits("2026-11-28T00:00", "2026-11-29T00:00")
        self.assertEqual(sorted(c.subject for c in got), ["docs(SMP-1): +0100", "feat(SMP-2): -0500", "fix(SMP-3): +0200"])
        self.assertTrue(all(c.at_utc == datetime(2026, 11, 28, 10, tzinfo=UTC) for c in got))

    def test_window_is_half_open(self):
        self.fx.commit("start SMP-1", ts("2026-11-28T00:00", 0))
        self.fx.commit("end SMP-2", ts("2026-11-29T00:00", 0))
        self.assertEqual([c.subject for c in self.commits("2026-11-28T00:00", "2026-11-29T00:00")], ["start SMP-1"])

    def test_zone_of_the_commit_decides_nothing_only_the_instant(self):
        # 23:30 on the 28th at -0500 is 04:30Z on the 29th
        self.fx.commit("late SMP-1", ts("2026-11-28T23:30", -300))
        self.assertEqual(self.commits("2026-11-28T00:00", "2026-11-29T00:00"), [])
        self.assertEqual(len(self.commits("2026-11-29T00:00", "2026-11-30T00:00")), 1)

    def test_author_date_not_committer_date(self):
        # authored on the 27th, committed (rebased) on the 28th
        self.fx.commit("rebased SMP-1", author=ts("2026-11-27T12:00"), committer=ts("2026-11-28T12:00"))
        self.assertEqual(self.commits("2026-11-28T00:00", "2026-11-29T00:00"), [])
        self.assertEqual(len(self.commits("2026-11-27T00:00", "2026-11-28T00:00")), 1)

    def test_old_author_date_on_a_recent_commit_is_still_found_within_the_walk_margin(self):
        base = self.fx.commit("base", ts("2026-11-28T09:00"))
        self.fx.commit("cherry SMP-1", author=ts("2026-11-26T12:00"), committer=ts("2026-11-28T12:00"), parents=[base])
        self.assertEqual([c.subject for c in self.commits("2026-11-26T00:00", "2026-11-27T00:00")], ["cherry SMP-1"])

    def test_notes_tags_and_remote_refs_are_excluded(self):
        main = self.fx.commit("on main SMP-1", ts("2026-11-28T10:00"))
        note = self.fx.commit("note SMP-2", ts("2026-11-28T11:00"), parents=[], ref=None)
        self.fx.set_ref("refs/notes/commits", note)
        tagged = self.fx.commit("tag-only SMP-3", ts("2026-11-28T12:00"), parents=[], ref=None)
        self.fx.annotated_tag("v1", tagged)
        lightweight = self.fx.commit("light-tag SMP-4", ts("2026-11-28T13:00"), parents=[], ref=None)
        self.fx.set_ref("refs/tags/light", lightweight)
        remote = self.fx.commit("remote SMP-5", ts("2026-11-28T14:00"), parents=[], ref=None)
        self.fx.set_ref("refs/remotes/origin/feature", remote)
        stash = self.fx.commit("stash SMP-6", ts("2026-11-28T15:00"), parents=[], ref=None)
        self.fx.set_ref("refs/stash", stash)
        got = self.commits("2026-11-28T00:00", "2026-11-29T00:00")
        self.assertEqual([c.subject for c in got], ["on main SMP-1"])
        self.assertEqual(got[0].sha, main.decode())

    def test_every_local_branch_counts_and_shared_commits_are_not_duplicated(self):
        base = self.fx.commit("base SMP-1", ts("2026-11-28T09:00"))
        self.fx.commit("on dev SMP-2", ts("2026-11-28T10:00"), parents=[base], ref="refs/heads/dev")
        self.fx.commit("on feature SMP-3", ts("2026-11-28T11:00"), parents=[base], ref="refs/heads/SMP-03_x")
        got = self.commits("2026-11-28T00:00", "2026-11-29T00:00")
        self.assertEqual(sorted(c.subject for c in got), ["base SMP-1", "on dev SMP-2", "on feature SMP-3"])
        self.assertEqual(len({c.sha for c in got}), 3)

    def test_sorted_by_author_time_then_sha(self):
        a = self.fx.commit("b second SMP-1", ts("2026-11-28T11:00"))
        self.fx.commit("a first SMP-1", ts("2026-11-28T09:00"), parents=[], ref="refs/heads/other")
        self.assertEqual([c.subject for c in self.commits("2026-11-28T00:00", "2026-11-29T00:00")],
                         ["a first SMP-1", "b second SMP-1"])
        self.assertTrue(a)

    def test_merge_subject_carries_the_ticket(self):
        a = self.fx.commit("work", ts("2026-11-28T09:00"))
        b = self.fx.commit("feature work", ts("2026-11-28T10:00"), parents=[a], ref="refs/heads/SMP-35_stream-prep")
        self.fx.commit("Merge branch 'SMP-35_stream-prep' into dev", ts("2026-11-28T11:00"), parents=[a, b], ref="refs/heads/dev")
        merge = [c for c in self.commits("2026-11-28T00:00", "2026-11-29T00:00") if c.subject.startswith("Merge")][0]
        self.assertEqual(merge.tickets, ("SMP-35",))

    def test_ticket_extraction_and_normalisation(self):
        cases = {"docs(SMP-1): x": ("SMP-01",), "feat(SMP-02, SMP-3): y": ("SMP-02", "SMP-03"),
                 "SMP-1 and again SMP-01": ("SMP-01",), "fix: DEMO-5 other project": (), "no ticket": (),
                 "xSMP-1 glued": (), "SMP-123456789 too long": (), "SMP-1x": ("SMP-01",),
                 "Merge branch 'SMP-35_stream-prep' into dev": ("SMP-35",)}
        for subject, want in cases.items():
            with self.subTest(subject=subject):
                self.assertEqual(gitlog.tickets_in(subject, KEYS, norm), want)

    def test_only_first_line_of_message_is_the_subject(self):
        self.fx.commit("feat(SMP-1): subject\n\nbody mentions SMP-2", ts("2026-11-28T10:00"))
        got = self.commits("2026-11-28T00:00", "2026-11-29T00:00")
        self.assertEqual((got[0].subject, got[0].tickets), ("feat(SMP-1): subject", ("SMP-01",)))

    def test_non_utf8_message_does_not_crash(self):
        self.fx.commit("fix: caf\udcff SMP-1".encode("utf-8", "surrogateescape").decode("latin-1"), ts("2026-11-28T10:00"))
        self.assertEqual(len(self.commits("2026-11-28T00:00", "2026-11-29T00:00")), 1)

    def test_packed_objects_and_packed_refs(self):
        a = self.fx.commit("one SMP-1", ts("2026-11-28T10:00"))
        self.fx.commit("two SMP-2", ts("2026-11-28T11:00"), parents=[a])
        self.fx.close()
        porcelain.repack(self.path)
        import shutil
        objs = os.path.join(self.path, ".git", "objects")
        for d in [d for d in os.listdir(objs) if len(d) == 2]:   # the pack now holds them: drop the loose copies
            shutil.rmtree(os.path.join(objs, d))
        loose = [d for d in os.listdir(os.path.join(self.path, ".git", "objects")) if len(d) == 2]
        self.assertEqual(loose, [])
        self.assertTrue(os.listdir(os.path.join(self.path, ".git", "objects", "pack")))
        self.fx.repo = __import__("dulwich.repo", fromlist=["Repo"]).Repo(self.path)
        self.assertEqual([c.subject for c in self.commits("2026-11-28T00:00", "2026-11-29T00:00")],
                         ["one SMP-1", "two SMP-2"])

    def test_empty_repository_and_no_heads(self):
        self.assertEqual(self.commits("2026-11-28T00:00", "2026-11-29T00:00"), [])

    def test_read_only_the_repository_is_not_modified(self):
        self.fx.commit("one SMP-1", ts("2026-11-28T10:00"))
        git = os.path.join(self.path, ".git")

        def snapshot():
            return sorted((os.path.join(r, f), os.path.getmtime(os.path.join(r, f)), os.path.getsize(os.path.join(r, f)))
                          for r, _, fs in os.walk(git) for f in fs)
        before = snapshot()
        self.commits("2026-11-28T00:00", "2026-11-29T00:00")
        self.assertEqual(snapshot(), before)


class UnavailableTest(GitCase):
    def test_missing_git_dir_is_unavailable_without_a_path_in_the_message(self):
        missing = os.path.join(self.tmp.name, "nope", "secret-host-path")
        with self.assertRaises(gitlog.GitUnavailable) as cm:
            self.commits("2026-11-28T00:00", "2026-11-29T00:00", missing)
        self.assertNotIn("secret-host-path", str(cm.exception))
        self.assertNotIn(self.tmp.name, str(cm.exception))

    def test_not_a_repository(self):
        os.makedirs(os.path.join(self.tmp.name, "plain"))
        with self.assertRaises(gitlog.GitUnavailable):
            self.commits("2026-11-28T00:00", "2026-11-29T00:00", os.path.join(self.tmp.name, "plain"))

    def test_dulwich_not_installed_is_unavailable(self):
        with mock.patch.dict("sys.modules", {"dulwich": None, "dulwich.repo": None}):
            with self.assertRaises(gitlog.GitUnavailable) as cm:
                self.commits("2026-11-28T00:00", "2026-11-29T00:00")
        self.assertIn("dulwich", str(cm.exception))

    def test_corrupt_history_is_unavailable_not_a_crash(self):
        self.fx.commit("one SMP-1", ts("2026-11-28T10:00"))
        for r, _, fs in os.walk(os.path.join(self.path, ".git", "objects")):
            for f in fs:
                with open(os.path.join(r, f), "wb") as fh:
                    fh.write(b"garbage")
        with self.assertRaises(gitlog.GitUnavailable) as cm:
            self.commits("2026-11-28T00:00", "2026-11-29T00:00")
        self.assertNotIn(self.tmp.name, str(cm.exception))


BACKLOG = """# Беклог

| ID | Задача | Статус |
|---|---|---|
| SMP-01 | Перенести прототип у Vite (етап 1) | done |
| SMP-35 | **Генератор**: крок `Підготовка до стріму` — тло [SAM](http://x) | in progress |
| SMP-3 | Коротка ID без нулів | todo |
| DEMO-9 | Чужий ключ | todo |
| SMP-40 | 2. Нумерована назва — з дефісом (хвіст у дужках) | todo |
not a table line | SMP-77 | x |
| SMP-50 | | todo |
"""


class BacklogTest(GitCase):
    def test_parse_backlog_table(self):
        t = gitlog.parse_backlog(BACKLOG, KEYS, norm)
        self.assertEqual(t["SMP-01"], "Перенести прототип у Vite")
        self.assertEqual(t["SMP-35"], "Генератор: крок Підготовка до стріму — тло SAM")
        self.assertEqual(t["SMP-03"], "Коротка ID без нулів")
        self.assertEqual(t["SMP-40"], "Нумерована назва — з дефісом")
        self.assertNotIn("DEMO-09", t)
        self.assertNotIn("SMP-77", t)
        self.assertNotIn("SMP-50", t)

    def test_title_is_cut_at_120_characters(self):
        t = gitlog.parse_backlog("| SMP-01 | " + "я" * 300 + " | x |", KEYS, norm)
        self.assertEqual(len(t["SMP-01"]), gitlog.TITLE_MAX)

    def test_backlog_titles_read_from_the_branch_blob_not_the_working_copy(self):
        self.fx.commit("backlog", ts("2026-11-28T10:00"), files={"docs/BACKLOG.md": BACKLOG}, ref="refs/heads/dev")
        self.fx.commit("other branch", ts("2026-11-28T11:00"), parents=[], files={"docs/BACKLOG.md": "| SMP-01 | other |"},
                       ref="refs/heads/main")
        git = os.path.join(self.path, ".git")
        self.assertEqual(gitlog.backlog_titles(git, "dev", "docs/BACKLOG.md", KEYS, norm)["SMP-01"],
                         "Перенести прототип у Vite")
        self.assertEqual(gitlog.backlog_titles(git, "main", "docs/BACKLOG.md", KEYS, norm), {"SMP-01": "other"})

    def test_unknown_branch_and_missing_file_are_unavailable(self):
        self.fx.commit("backlog", ts("2026-11-28T10:00"), files={"docs/BACKLOG.md": BACKLOG}, ref="refs/heads/dev")
        git = os.path.join(self.path, ".git")
        with self.assertRaises(gitlog.GitUnavailable) as cm:
            gitlog.backlog_titles(git, "nope", "docs/BACKLOG.md", KEYS, norm)
        self.assertIn("nope", str(cm.exception))
        with self.assertRaises(gitlog.GitUnavailable):
            gitlog.backlog_titles(git, "dev", "docs/MISSING.md", KEYS, norm)
        with self.assertRaises(gitlog.GitUnavailable):
            gitlog.backlog_titles(os.path.join(self.tmp.name, "none"), "dev", "docs/BACKLOG.md", KEYS, norm)


if __name__ == "__main__":
    unittest.main()
