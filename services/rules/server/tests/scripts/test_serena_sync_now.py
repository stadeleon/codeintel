"""bin/serena-sync-now.sh: an explicit full pass of the Serena mirrors, and waiting for it.

No docker: a shim answers `inspect`, records `exec … touch /tmp/sync-now` and answers `logs --since` from a file the test
writes (the pass line appears only after the trigger, or never)."""
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

OVERLAY = Path("/overlay")

DOCKER = r'''#!/bin/sh
S="__STATE__"
echo "docker $*" >> "$S/calls.log"
case "$1" in
  inspect) [ -f "$S/running" ] && echo true || exit 1 ;;
  exec)
    case "$*" in
      *"touch /tmp/sync-now"*) : > "$S/trigger"; [ -f "$S/answer" ] && cp "$S/answer" "$S/logs" ;;
      *"test -e /tmp/sync-now"*) [ -f "$S/trigger" ] ;;
    esac ;;
  logs) cat "$S/logs" 2>/dev/null ;;
esac
'''


class SyncNow(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = self.tmp / "state"
        self.state.mkdir()
        shim = self.tmp / "shim"
        shim.mkdir()
        d = shim / "docker"
        d.write_text(DOCKER.replace("__STATE__", str(self.state)))
        d.chmod(d.stat().st_mode | stat.S_IEXEC)
        self.script = OVERLAY / "bin/serena-sync-now.sh"
        self.env = {"PATH": f"{shim}:/usr/local/bin:/usr/bin:/bin", "CODEINTEL_SYNC_WAIT": "3"}

    def run_(self):
        return subprocess.run(["bash", str(self.script)], capture_output=True, text=True, env=self.env, timeout=60)

    def calls(self):
        p = self.state / "calls.log"
        return p.read_text().splitlines() if p.exists() else []

    def test_triggers_and_reports_the_finished_pass(self):
        (self.state / "running").write_text("")
        (self.state / "answer").write_text("sync: events trees=0/app files=3 in 0s\n"
                                           "sync: full (trigger) trees=4 files=2512 in 2s at 2026-12-20T03:00:00Z\n")
        r = self.run_()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("mirror synced in", r.stdout)
        self.assertIn("full (trigger) trees=4 files=2512", r.stdout)
        self.assertTrue([c for c in self.calls() if c.endswith("exec codeintel-serena-sync touch /tmp/sync-now")])
        self.assertTrue([c for c in self.calls() if c.startswith("docker logs --since ")], "only the log after the trigger")

    def test_a_pass_that_never_finishes_is_exit_2_and_says_so(self):
        (self.state / "running").write_text("")
        (self.state / "answer").write_text("sync: events trees=0/app files=3 in 0s\n")   # no trigger line ever
        t = time.monotonic()
        r = self.run_()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("no finished pass within 3s", r.stderr)
        self.assertIn("trigger still pending: yes", r.stderr)
        self.assertLess(time.monotonic() - t, 30)

    def test_no_running_container_is_exit_1_and_nothing_is_touched(self):
        r = self.run_()
        self.assertEqual(r.returncode, 1)
        self.assertIn("no running codeintel-serena-sync", r.stderr)
        self.assertFalse([c for c in self.calls() if "touch" in c])

    def test_the_make_target_calls_the_script(self):
        mk = (OVERLAY / "codeintel.mk").read_text()
        self.assertIn("codeintel-serena-sync:", mk)
        self.assertIn("bin/serena-sync-now.sh", mk)
        self.assertIn("codeintel-serena-sync", mk.split(".PHONY:")[1].split("\n\n")[0])


if __name__ == "__main__":
    unittest.main()
