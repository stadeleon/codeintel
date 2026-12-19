"""uninstall.sh and the single compose project `codeintel`.

The services of the single project are stopped and their containers removed (like `docker compose down` WITHOUT -v):
volumes are never removed without --purge. The old per-service down.sh scripts keep running as before. No docker: a
shim logs every call and lists the containers of a project from a file; the down.sh scripts are logging stubs.
"""
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY = Path("/overlay")

DOCKER = r'''#!/usr/bin/env bash
S="__STATE__"
echo "docker $*" >> "$S/docker.log"
if [ "$1 $2" = "ps -aq" ]; then
  last="${@: -1}"; p="${last##*project=}"
  [ "$p" = codeintel ] && [ -f "$S/single" ] && printf 'aaa111\nbbb222\n'
fi
exit 0
'''


class Uninstall(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.core = self.tmp / "core"
        self.state = self.tmp / "state"
        self.state.mkdir()
        shutil.copytree(OVERLAY / "bin", self.core / "bin")
        shutil.copy(OVERLAY / "uninstall.sh", self.core / "uninstall.sh")
        (self.core / "services/graph/server").mkdir(parents=True)
        shutil.copy(OVERLAY / "services/graph/server/projects.py", self.core / "services/graph/server/projects.py")
        self.log = self.state / "ran.log"
        for s in ("docs", "graph", "serena", "worklog", "rules"):
            self.script(self.core / f"services/{s}/down.sh", f'#!/bin/sh\necho "{s}-down $* PURGE=${{PURGE:-}}" >> {self.log}\n')
        priv = self.tmp / "priv"
        priv.mkdir()
        repo = self.tmp / "src" / "sample"
        (repo / ".git").mkdir(parents=True)
        (priv / "codeintel-projects.yaml").write_text(
            "version: 1\nprojects:\n  sample:\n    repo_path: " + str(repo) +
            "\n    branch: dev\n    graph:\n      services:\n        - {name: api, indexer: scip-python}\n")
        (self.core / "secrets.env").write_text("CODEINTEL_PROXY_TOKEN=" + "a" * 48 + "\n")
        shim = self.tmp / "shim"
        shim.mkdir()
        self.script(shim / "docker", DOCKER.replace("__STATE__", str(self.state)))
        self.script(shim / "launchctl", "#!/bin/sh\nexit 0\n")
        self.env = {"PATH": f"{shim}:/usr/local/bin:/usr/bin:/bin", "HOME": str(self.tmp / "home"),
                    "CODEINTEL_PRIVATE_DIR": str(priv), "CODEINTEL_PYRUN": "python", "PYTHONDONTWRITEBYTECODE": "1",
                    "CODEINTEL_DEV_PROXY_DIR": str(self.tmp / "no-proxy")}

    def script(self, p: Path, body: str):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def run_(self, *args):
        return subprocess.run(["bash", str(self.core / "uninstall.sh"), *args], capture_output=True, text=True,
                              env=self.env, timeout=120)

    def docker(self):
        p = self.state / "docker.log"
        return p.read_text().splitlines() if p.exists() else []

    def ran(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_single_project_containers_are_stopped_and_removed_volumes_kept(self):
        (self.state / "single").write_text("")
        r = self.run_()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = self.docker()
        self.assertIn("docker stop aaa111 bbb222", d)
        self.assertIn("docker rm aaa111 bbb222", d)
        self.assertLess(d.index("docker stop aaa111 bbb222"), d.index("docker rm aaa111 bbb222"))
        self.assertFalse([l for l in d if "volume" in l or " -v" in l or "--volumes" in l or " down" in l], d)
        self.assertTrue(all("PURGE=" == l.split()[-1] and "--" not in l for l in self.ran()), self.ran())

    def test_nothing_of_the_single_project_running(self):
        r = self.run_()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse([l for l in self.docker() if l.startswith(("docker stop", "docker rm"))])
        self.assertEqual(len(self.ran()), 5)                       # the old per-service down.sh, unchanged

    def test_purge_stops_the_single_project_before_the_volumes_go(self):
        (self.state / "single").write_text("")
        r = self.run_("--purge")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("docker rm aaa111 bbb222", self.docker())
        self.assertIn("graph-down --purge PURGE=", self.ran())      # volumes go only with --purge, as before

    def test_watcher_only_touches_no_service(self):
        (self.state / "single").write_text("")
        r = self.run_("watcher")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse([l for l in self.docker() if l.startswith(("docker stop", "docker rm"))])
        self.assertEqual(self.ran(), [])


if __name__ == "__main__":
    unittest.main()
