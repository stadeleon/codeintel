"""The git adapter of discovery (PLAN Task D3, DESIGN 13.2): reads the COMMIT of a project, never the working tree, never the
contents of excluded files or of ``.claude/``, and leaves the repository exactly as it was.
Seam: ``discovery_support.COMMIT_TREE_SEAM``.

Real ``git`` on throw-away repositories.  No sleeping.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from discovery_support import commit_as, make_commit_tree, stat_snapshot
from ports.catalogue import SourceError
from support import Repo

NEEDLE = "NEEDLE_TOKEN_42"
BIG = b"x" * (6 * 1024 * 1024)
EXCLUDED = (".env", "secrets.env", ".claude/agents/a.md", ".claude/hooks/guard-x.sh", "deploy/x.pem", "deploy/ok.txt",
            "certs/server.key")


class Fixture:
    """A repository with a commit that holds excluded files next to ordinary ones, and a working tree that has moved on."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Repo(Path(self.tmp.name) / "r", "dev")
        commit_as(self.repo, {
            ".env": f"KEY={NEEDLE}\n", "secrets.env": f"A={NEEDLE}\n", ".env.example": "KEY=\n", "env.example": "KEY=\n",
            ".claude/agents/a.md": f"{NEEDLE}\n", ".claude/hooks/guard-x.sh": f"{NEEDLE}\n",
            "deploy/x.pem": f"{NEEDLE}\n", "deploy/ok.txt": "fine\n", "certs/server.key": f"{NEEDLE}\n",
            "package.json": '{"name": "p"}\n', "src/app.py": f"x = '{NEEDLE}'\n", "src/other.py": f"y = '{NEEDLE}'\n",
            "src/lib.ts": f"const z = '{NEEDLE}'\n", "tests/test_a.py": f"{NEEDLE}\n", "dir with space/файл.py": "pass\n",
            "big.bin": BIG, "blob.dat": b"\x00\x01" + NEEDLE.encode() + b"\x00",
            ".mailmap": "Same Person <one@x.test> <two@x.test>\n",
        }, "one@x.test", "first")
        self.sha = commit_as(self.repo, {"src/more.py": "pass\n"}, "two@x.test", "second")
        # the working tree moves on after the commit: an uncommitted edit, a new untracked file, a deleted file
        (self.repo.path / "package.json").write_text('{"name": "changed"}\n')
        (self.repo.path / "untracked.py").write_text(f"{NEEDLE}\n")
        (self.repo.path / "src" / "other.py").unlink()
        self.tree = make_commit_tree(self.repo)

    def close(self):
        self.tmp.cleanup()


class ReadsTheCommitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = Fixture()
        cls.addClassCleanup(cls.f.close)

    def test_head_is_the_branch_tip(self):
        self.assertEqual(self.f.tree.head("dev"), self.f.sha)

    def test_head_of_an_unknown_branch_is_none(self):
        self.assertIsNone(self.f.tree.head("nope"))

    def test_head_rejects_a_branch_that_is_an_option_or_a_traversal(self):
        for bad in ("--output=/tmp/x", "../dev", "-h", "a..b", ""):
            self.assertIsNone(self.f.tree.head(bad), bad)

    def test_paths_name_every_path_of_the_commit_sorted_excluded_files_included(self):
        paths = self.f.tree.paths(self.f.sha)
        self.assertEqual(list(paths), sorted(paths))
        for name in (*EXCLUDED, "package.json", "dir with space/файл.py", "src/other.py", "big.bin"):
            self.assertIn(name, paths)

    def test_paths_are_those_of_the_commit_not_of_the_working_tree(self):
        paths = self.f.tree.paths(self.f.sha)
        self.assertIn("src/other.py", paths)  # deleted from the working tree afterwards
        self.assertNotIn("untracked.py", paths)

    def test_read_returns_the_committed_bytes_not_the_edited_file(self):
        self.assertEqual(self.f.tree.read(self.f.sha, "package.json"), b'{"name": "p"}\n')

    def test_read_of_a_file_deleted_from_the_working_tree_still_works(self):
        self.assertEqual(self.f.tree.read(self.f.sha, "src/other.py"), f"y = '{NEEDLE}'\n".encode())

    def test_read_of_a_path_that_is_not_in_the_commit_is_none(self):
        self.assertIsNone(self.f.tree.read(self.f.sha, "untracked.py"))
        self.assertIsNone(self.f.tree.read(self.f.sha, "nope/nothing.txt"))

    def test_read_never_returns_an_excluded_file_a_claude_file_or_a_file_over_the_limit(self):
        for path in (*EXCLUDED, "big.bin"):
            self.assertIsNone(self.f.tree.read(self.f.sha, path), path)

    def test_the_plus_lines_of_the_exclude_list_never_make_reading_more_permissive(self):
        # rsync `+ name` re-includes a file for the copy; discovery reads the stricter set (it needs no example env file)
        self.assertIsNone(self.f.tree.read(self.f.sha, ".env.example"))  # `.env*` matches and no `+` line names this spelling

    def test_read_rejects_a_path_with_traversal_or_an_option_shape(self):
        for bad in ("../.git/config", "-p", "src/../.env", "/etc/passwd"):
            self.assertIsNone(self.f.tree.read(self.f.sha, bad), bad)


class GrepTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = Fixture()
        cls.addClassCleanup(cls.f.close)

    def grep(self, regex=NEEDLE, include=("**/*.py", "**/*.ts"), exclude=(), tree=None):
        return (tree or self.f.tree).grep_files(self.f.sha, regex, list(include), list(exclude))

    def test_a_string_that_is_only_in_excluded_files_is_not_found(self):
        found = self.grep(include=("**/*",))
        for hidden in (".env", "secrets.env", ".claude/agents/a.md", "deploy/x.pem", "certs/server.key"):
            self.assertNotIn(hidden, found)
        self.assertIn("src/app.py", found)

    def test_only_names_come_back_sorted_without_lines(self):
        found = self.grep()
        self.assertEqual(list(found), sorted(found))
        self.assertTrue(all(NEEDLE not in name and ":" not in name for name in found))

    def test_grep_reads_the_commit_not_the_working_tree(self):
        found = self.grep()
        self.assertIn("src/other.py", found)  # deleted from the working tree
        self.assertNotIn("untracked.py", found)

    def test_include_globs_limit_the_files(self):
        self.assertEqual(self.grep(include=("**/*.ts",)), ("src/lib.ts",))

    def test_exclude_globs_remove_files(self):
        found = self.grep(exclude=("**/tests/**", "**/other.py"))
        self.assertNotIn("tests/test_a.py", found)
        self.assertNotIn("src/other.py", found)
        self.assertIn("src/app.py", found)

    def test_binary_files_are_skipped(self):
        self.assertNotIn("blob.dat", self.grep(include=("**/*",)))

    def test_extended_regular_expressions_work(self):
        self.assertEqual(self.grep(regex="NEEDLE_(TOKEN|OTHER)_4[0-9]", include=("**/lib.ts",)), ("src/lib.ts",))

    def test_the_number_of_files_is_capped_deterministically(self):
        small = make_commit_tree(self.f.repo, max_grep_files=2)
        found = self.grep(include=("**/*.py", "**/*.ts"), tree=small)
        self.assertEqual(len(found), 2)
        self.assertEqual(found, tuple(sorted(found)))
        self.assertEqual(found, self.grep(include=("**/*.py", "**/*.ts"), tree=small))

    def test_a_regex_that_git_rejects_is_a_source_error(self):
        with self.assertRaises(SourceError):
            self.grep(regex="(unclosed")

    def test_no_match_is_an_empty_tuple_not_an_error(self):
        self.assertEqual(self.grep(regex="no-such-text-anywhere"), ())

    def test_a_regex_that_starts_with_a_dash_is_not_an_option(self):
        self.assertEqual(self.grep(regex="--help"), ())


class AuthorCountTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = Fixture()
        cls.addClassCleanup(cls.f.close)

    @staticmethod
    def two_author_repo(tmp):
        repo = Repo(Path(tmp) / "r", "dev")
        commit_as(repo, {"a.txt": "1"}, "one@x.test")
        return repo, commit_as(repo, {"a.txt": "2"}, "two@x.test")

    def test_two_addresses_that_the_mailmap_joins_are_one_author(self):
        self.assertEqual(self.f.tree.author_count(self.f.sha, 200), 1)

    def test_without_a_mailmap_in_the_commit_they_are_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, sha = self.two_author_repo(tmp)
            self.assertEqual(make_commit_tree(repo).author_count(sha, 200), 2)

    def test_the_mailmap_of_the_working_tree_is_not_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, sha = self.two_author_repo(tmp)
            (repo.path / ".mailmap").write_text("Same <one@x.test> <two@x.test>\n")  # uncommitted
            self.assertEqual(make_commit_tree(repo).author_count(sha, 200), 2)

    def test_only_the_last_n_commits_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, sha = self.two_author_repo(tmp)
            tree = make_commit_tree(repo)
            self.assertEqual(tree.author_count(sha, 1), 1)
            self.assertEqual(tree.author_count(sha, 2), 2)

    def test_the_result_is_a_number_never_an_address(self):
        self.assertIsInstance(self.f.tree.author_count(self.f.sha, 200), int)

    def test_a_commit_count_below_one_is_rejected(self):
        for bad in (0, -1):
            with self.assertRaises((SourceError, ValueError)):
                self.f.tree.author_count(self.f.sha, bad)


class RejectsBadInputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = Fixture()
        cls.addClassCleanup(cls.f.close)

    def test_a_sha_that_is_not_in_this_repository_is_a_source_error_everywhere(self):
        foreign = "0" * 40
        for call in (lambda: self.f.tree.paths(foreign), lambda: self.f.tree.grep_files(foreign, "x", ["**/*"], []),
                     lambda: self.f.tree.author_count(foreign, 5)):
            with self.assertRaises(SourceError):
                call()

    def test_reading_a_file_of_a_commit_that_is_not_here_gives_no_content(self):
        try:
            got = self.f.tree.read("0" * 40, "package.json")
        except SourceError:
            return
        self.assertIsNone(got)

    def test_a_sha_that_looks_like_an_option_or_a_ref_is_a_source_error(self):
        for bad in ("--output=/tmp/pwn", "-p", "HEAD~1", "dev", "abc", "", "g" * 40):
            with self.assertRaises(SourceError, msg=bad):
                self.f.tree.paths(bad)

    def test_the_error_text_never_carries_file_contents(self):
        with self.assertRaises(SourceError) as cm:
            self.f.tree.grep_files(self.f.sha, "(unclosed", ["**/*"], [])
        self.assertNotIn(NEEDLE, str(cm.exception))

    def test_a_git_dir_that_is_missing_is_a_source_error(self):
        tree = make_commit_tree(self.f.repo, git_dir=self.f.repo.path / "no-such-git-dir")
        with self.assertRaises(SourceError):
            tree.paths(self.f.sha)

    def test_the_adapter_does_not_depend_on_the_working_directory(self):
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as elsewhere:
            os.chdir(elsewhere)
            try:
                self.assertEqual(self.f.tree.head("dev"), self.f.sha)
            finally:
                os.chdir(old)


class LeavesTheRepositoryAloneTest(unittest.TestCase):
    @staticmethod
    def porcelain(repo):
        return subprocess.run(["git", "-c", "safe.directory=*", "status", "--porcelain"], cwd=repo.path, capture_output=True,
                              text=True, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0")).stdout

    def test_after_every_call_nothing_in_the_repository_changed(self):
        f = Fixture()
        self.addCleanup(f.close)
        porcelain = self.porcelain(f.repo)
        before = stat_snapshot(f.repo.path)
        f.tree.head("dev")
        f.tree.paths(f.sha)
        for p in (".env", "package.json", "src/app.py", "big.bin"):
            f.tree.read(f.sha, p)
        f.tree.grep_files(f.sha, NEEDLE, ["**/*"], [])
        f.tree.author_count(f.sha, 200)
        self.assertEqual(stat_snapshot(f.repo.path), before)
        self.assertEqual(self.porcelain(f.repo), porcelain)

    def test_no_index_lock_is_left_behind(self):
        f = Fixture()
        self.addCleanup(f.close)
        f.tree.paths(f.sha)
        f.tree.grep_files(f.sha, NEEDLE, ["**/*"], [])
        self.assertFalse((f.repo.path / ".git" / "index.lock").exists())


if __name__ == "__main__":
    unittest.main()
