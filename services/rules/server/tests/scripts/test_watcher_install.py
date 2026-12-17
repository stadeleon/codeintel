"""install.sh watcher and bin/reindex-if-changed.sh: launchd runs the watcher with ONLY the PATH of the plist.

* the plist PATH carries the directory where the installing shell finds docker (OrbStack: ~/.orbstack/bin), and the target
  directory of a symlinked docker; without docker on PATH the step fails before writing anything;
* after loading, the step waits (bounded, on state) for the first run and prints watcher_alive and the first log error;
  nothing written in time fails loudly;
* macOS privacy protection (TCC): the step refuses when the core or a registry repo_path lies under ~/Desktop, ~/Documents,
  ~/Downloads or iCloud Drive (raw or physical path), naming both ways out; CODEINTEL_WATCHER_ALLOW_PROTECTED=1 overrides;
* bin/status.sh prints watcher_alive and, when false, launchd's last exit code, the last log line and the TCC hint;
* reindex-if-changed.sh says "docker not found in PATH=…" or "docker not running", not a vague "unavailable".
No launchd: CODEINTEL_LAUNCHCTL is a stub that, like RunAtLoad, runs the plist's program once with `env -i` and exactly the
plist's PATH and CODEINTEL_DIR (plus the watcher's own test overrides), output appended to the plist's log.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY = Path("/overlay")   # the core under test (read only)
SHA = "a" * 40

LAUNCHCTL = r'''#!/bin/sh
echo "launchctl $*" >> "$LAUNCHCTL_LOG"
[ "$1" = bootstrap ] || exit 0
[ -z "${LAUNCHCTL_NOOP:-}" ] || exit 0
plist="$3"
val() { sed -n "s|.*<key>$1</key><string>\(.*\)</string>.*|\1|p" "$plist" | head -1; }
prog="$(sed -n 's|.*<key>ProgramArguments</key><array><string>\(.*\)</string></array>.*|\1|p' "$plist")"
log="$(val StandardOutPath)"
env -i HOME="$HOME" PATH="$(val PATH)" CODEINTEL_DIR="$(val CODEINTEL_DIR)" \
  CODEINTEL_TEST_PROJECTS="$CODEINTEL_TEST_PROJECTS" CODEINTEL_TEST_LOCAL_SHA="$CODEINTEL_TEST_LOCAL_SHA" \
  CODEINTEL_TEST_GRAPH_SHA="$CODEINTEL_TEST_GRAPH_SHA" CODEINTEL_NOTIFY_CMD=true CODEINTEL_REINDEX_CMD=true \
  "$prog" >> "$log" 2>&1
exit 0
'''


class WatcherCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.core = self.tmp / "core"
        shutil.copytree(OVERLAY / "bin", self.core / "bin")
        shutil.copy(OVERLAY / "install.sh", self.core / "install.sh")
        self.shim = self.tmp / "shim"
        self.shim.mkdir()
        self.exe(self.shim / "launchctl", LAUNCHCTL)
        self.orb = self.tmp / "orbstack" / "bin"      # docker lives only here, like OrbStack's ~/.orbstack/bin
        self.orb.mkdir(parents=True)
        self.docker(self.orb / "docker")
        self.agents = self.tmp / "LaunchAgents"
        self.env = {"PATH": f"{self.shim}:{self.orb}:/usr/local/bin:/usr/bin:/bin", "HOME": str(self.tmp),
                    "CODEINTEL_LAUNCH_AGENTS_DIR": str(self.agents), "CODEINTEL_LAUNCHCTL": str(self.shim / "launchctl"),
                    "LAUNCHCTL_LOG": str(self.tmp / "launchctl.log"), "CODEINTEL_WATCHER_WAIT": "10",
                    "CODEINTEL_TEST_PROJECTS": f"sample\t{self.tmp}/repo\tdev", "CODEINTEL_TEST_LOCAL_SHA": SHA,
                    "CODEINTEL_TEST_GRAPH_SHA": SHA}
        self.log = self.core / ".cache/reindex.log"

    def exe(self, p: Path, body: str):
        p.write_text(body)
        p.chmod(0o755)

    def docker(self, p: Path, info_rc=0):
        self.exe(p, f'#!/bin/sh\n[ "$1" = info ] && exit {info_rc}\nexit 0\n')

    def install(self, **env):
        e = dict(self.env, **env)
        return subprocess.run(["bash", str(self.core / "install.sh"), "watcher"], capture_output=True, text=True, env=e,
                              timeout=60)

    def plist_path(self) -> str:
        plist = self.agents / "local.codeintel.reindex.plist"
        if not plist.exists():   # a core without the CODEINTEL_LAUNCH_AGENTS_DIR seam writes to $HOME (= tmp) as launchd's default
            plist = self.tmp / "Library/LaunchAgents/local.codeintel.reindex.plist"
        text = plist.read_text()
        return re.search(r"<key>PATH</key><string>(.*?)</string>", text).group(1)


class InstallWatcherTest(WatcherCase):
    def test_the_plist_path_carries_the_installing_shells_docker_and_the_first_run_is_alive(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        path = self.plist_path().split(":")
        self.assertEqual(path[0], str(self.orb))
        self.assertIn("/usr/bin", path)
        self.assertIn("watcher_alive: true", r.stdout)
        self.assertTrue((self.core / ".cache/graph-status/sample/status.json").is_file())
        self.assertNotIn("docker not found", self.log.read_text())

    def test_a_symlinked_docker_adds_its_target_directory(self):
        link_dir = self.tmp / "links"
        link_dir.mkdir()
        os.symlink(self.orb / "docker", link_dir / "docker")
        r = self.install(PATH=f"{self.shim}:{link_dir}:/usr/local/bin:/usr/bin:/bin")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        path = self.plist_path().split(":")
        self.assertEqual(path[:2], [str(link_dir), str(self.orb)])

    def test_no_docker_on_path_fails_before_writing_or_loading(self):
        (self.orb / "docker").unlink()
        r = self.install()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("docker not found in PATH=", r.stderr)
        self.assertFalse((self.agents / "local.codeintel.reindex.plist").exists())
        self.assertFalse((self.tmp / "launchctl.log").exists())

    def test_the_first_log_error_is_printed(self):
        self.docker(self.orb / "docker", info_rc=1)          # installed, daemon down
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)    # it ran and wrote status: alive, but say why it is idle
        self.assertIn("watcher_alive: true", r.stdout)
        self.assertIn("first error in the log:", r.stdout)
        self.assertIn("docker not running", r.stdout)

    def test_a_watcher_that_never_runs_fails_loudly(self):
        r = self.install(LAUNCHCTL_NOOP="1", CODEINTEL_WATCHER_WAIT="2")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("watcher_alive: false", r.stdout)


class ReindexIfChangedTest(WatcherCase):
    def run_watcher(self, path):
        e = {"PATH": path, "HOME": str(self.tmp), "CODEINTEL_DIR": str(self.core), "CODEINTEL_NOTIFY_CMD": "true",
             "CODEINTEL_REINDEX_CMD": "true", "CODEINTEL_TEST_PROJECTS": f"sample\t{self.tmp}/repo\tdev",
             "CODEINTEL_TEST_LOCAL_SHA": SHA, "CODEINTEL_TEST_GRAPH_SHA": "b" * 40}
        return subprocess.run(["bash", str(self.core / "bin/reindex-if-changed.sh")], capture_output=True, text=True,
                              env=e, timeout=60)

    def test_it_names_a_missing_docker_and_its_path(self):
        r = self.run_watcher("/usr/bin:/bin")
        self.assertIn("docker not found in PATH=/usr/bin:/bin", r.stdout)
        status = (self.core / ".cache/graph-status/sample/status.json").read_text()
        self.assertIn("docker not found in PATH", status)

    def test_it_names_a_daemon_that_does_not_answer(self):
        self.docker(self.orb / "docker", info_rc=1)
        r = self.run_watcher(f"{self.orb}:/usr/bin:/bin")
        self.assertIn("docker not running", r.stdout)


class ProtectedFoldersTest(WatcherCase):
    """The colleague's case: the core in ~/Desktop/Work/codeintel, launchd exit 126, "Operation not permitted"."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.home.mkdir()
        (self.core / "services/graph/server").mkdir(parents=True)
        shutil.copy(OVERLAY / "services/graph/server/projects.py", self.core / "services/graph/server/projects.py")
        self.priv = self.tmp / "priv"
        self.priv.mkdir()
        self.repo = self.tmp / "work" / "app"
        (self.repo / ".git").mkdir(parents=True)
        self.registry(self.repo)
        self.env.update(HOME=str(self.home), CODEINTEL_PRIVATE_DIR=str(self.priv), CODEINTEL_PYRUN="python")

    def registry(self, repo):
        (self.priv / "codeintel-projects.yaml").write_text(
            "version: 1\nprojects:\n  app:\n    title: App\n"
            f"    repo_path: {repo}\n    branch: dev\n    graph:\n      services:\n        - {{name: api, indexer: scip-python}}\n")

    def core_at(self, where: Path) -> Path:
        where.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(self.core, where)
        return where

    def install_from(self, core: Path, **env):
        e = dict(self.env, **env)
        return subprocess.run(["bash", str(core / "install.sh"), "watcher"], capture_output=True, text=True, env=e, timeout=60)

    def assert_refused(self, r, path):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("TCC", r.stderr)
        self.assertIn(f"  {path}", r.stderr)
        self.assertIn("Full Disk Access", r.stderr)
        self.assertIn("move the core / the checkout", r.stderr)
        self.assertFalse((self.agents / "local.codeintel.reindex.plist").exists())
        self.assertFalse((self.tmp / "launchctl.log").exists())

    def test_a_core_on_the_desktop_is_refused(self):
        core = self.core_at(self.home / "Desktop/Work/codeintel")
        self.assert_refused(self.install_from(core), core)

    def test_a_repo_in_documents_or_icloud_is_refused(self):
        for folder in ("Documents/src/app", "Library/Mobile Documents/com~apple~CloudDocs/app", "Downloads/app"):
            with self.subTest(folder=folder):
                repo = self.home / folder
                (repo / ".git").mkdir(parents=True, exist_ok=True)
                self.registry(repo)
                self.assert_refused(self.install(HOME=str(self.home)), repo)

    def test_a_symlink_into_the_desktop_is_refused_by_its_physical_path(self):
        real = self.home / "Desktop/app"
        (real / ".git").mkdir(parents=True)
        os.symlink(real, self.home / "app")
        self.registry(self.home / "app")
        self.assert_refused(self.install(), self.home / "app")

    def test_outside_the_protected_folders_or_with_the_override_it_installs(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        core = self.core_at(self.home / "Desktop/Work/codeintel")
        r = self.install_from(core, CODEINTEL_WATCHER_ALLOW_PROTECTED="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("watcher_alive: true", r.stdout)


class StatusWatcherTest(WatcherCase):
    def setUp(self):
        super().setUp()
        (self.core / "secrets.env").write_text("CODEINTEL_PROXY_TOKEN=t-for-tests\n")
        os.chmod(self.core / "secrets.env", 0o600)
        self.exe(self.shim / "curl", '#!/bin/sh\nprintf 000\n')
        self.exe(self.shim / "launchctl", '#!/bin/sh\n[ "$1" = print ] || exit 0\n'
                 'printf "\\tstate = not running\\n\\truns = 3\\n\\tlast exit code = 126\\n"\n')
        (self.core / ".cache").mkdir(parents=True, exist_ok=True)

    def status(self):
        return subprocess.run(["bash", str(self.core / "bin/status.sh")], capture_output=True, text=True,
                              env=dict(self.env), timeout=60)

    def test_a_dead_watcher_shows_the_launchd_exit_code_the_last_log_line_and_the_tcc_hint(self):
        self.log.write_text("bash: /Users/x/Desktop/Work/codeintel/bin/reindex-if-changed.sh: Operation not permitted\n")
        r = self.status()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("watcher_alive: false", r.stdout)
        self.assertIn("launchd: last exit code = 126", r.stdout)
        self.assertIn("last log line: bash: /Users/x/Desktop/Work/codeintel/bin/reindex-if-changed.sh: Operation not permitted",
                      r.stdout)
        self.assertIn("privacy protection (TCC)", r.stdout)

    def test_a_fresh_status_is_alive(self):
        d = self.core / ".cache/graph-status/app"
        d.mkdir(parents=True)
        (d / "status.json").write_text('{\n  "branch": "dev",\n  "stale": false\n}\n')
        r = self.status()
        self.assertIn("watcher_alive: true", r.stdout)
        self.assertNotIn("last exit code", r.stdout)


if __name__ == "__main__":
    unittest.main()
