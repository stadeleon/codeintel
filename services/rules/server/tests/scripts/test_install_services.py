"""install.sh services on a fresh install: secrets.env has no tokens yet (they used to be made only by the proxy step).

The step must generate the proxy token and the owner key itself (bin/lib.sh ensure_proxy_token / ensure_owner_token) and
get past worklog and rules to the graph reindex loop; the up.sh scripts stay strict when run alone. No live service and no
docker: the core is a throw-away copy whose service scripts are stubs that log their run; the worklog and rules stubs are
the real scripts' own first lines up to and including their token check, so they are exactly as strict as the real ones.
"""
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY = Path("/overlay")   # the core under test (read only)


class InstallServicesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.core = self.tmp / "core"
        shutil.copytree(OVERLAY / "bin", self.core / "bin")
        shutil.copy(OVERLAY / "install.sh", self.core / "install.sh")
        (self.core / "services/graph/server").mkdir(parents=True)
        shutil.copy(OVERLAY / "services/graph/server/projects.py", self.core / "services/graph/server/projects.py")
        self.log = self.tmp / "ran.log"
        for s in ("docs", "serena", "graph"):
            self.script(f"services/{s}/up.sh", f'#!/usr/bin/env bash\necho "{s}" >> {self.log}\n')
        self.script("services/graph/reindex.sh", f'#!/usr/bin/env bash\necho "reindex $*" >> {self.log}\n')
        # the single compose project: its real first lines up to the token step would need docker; a logging stub that is
        # as strict as the real one about the tokens (it makes them itself through lib.sh)
        self.script("up.sh", '#!/usr/bin/env bash\nO="$(cd "$(dirname "$0")" && pwd)"; export CODEINTEL_DIR="$O"\n'
                             '. "$O/bin/lib.sh"\nensure_proxy_token\nensure_owner_token\n'
                             f'echo single >> {self.log}\n')
        for s in ("worklog", "rules"):
            real = (OVERLAY / f"services/{s}/up.sh").read_text().splitlines()
            cut = next(i for i, l in enumerate(real) if "CODEINTEL_PROXY_TOKEN:-" in l)
            self.script(f"services/{s}/up.sh", "\n".join(real[:cut + 1]) + f'\necho "{s}" >> {self.log}\n')
        self.priv = self.tmp / "priv"
        repo = self.tmp / "src" / "sample"
        (repo / ".git").mkdir(parents=True)
        self.priv.mkdir()
        (self.priv / "codeintel-projects.yaml").write_text(
            "version: 1\nprojects:\n  sample:\n    title: Sample\n"
            f"    repo_path: {repo}\n    branch: dev\n    graph:\n      services:\n        - {{name: api, indexer: scip-python}}\n")
        shim = self.tmp / "shim"
        shim.mkdir()
        # `docker ps -aq --filter label=...project=<p>` prints an id for every project listed in legacy.txt (none: a fresh install)
        self.legacy = self.tmp / "legacy.txt"
        (shim / "docker").write_text(
            f'#!/bin/sh\necho "docker $*" >> {self.tmp}/docker.log\n'
            f'if [ "$1" = ps ]; then p="${{4#label=com.docker.compose.project=}}"; '
            f'[ -f {self.legacy} ] && grep -qx "$p" {self.legacy} && echo 0123456789ab; fi\nexit 0\n')
        (shim / "docker").chmod(0o755)
        self.env = {"PATH": f"{shim}:/usr/local/bin:/usr/bin:/bin", "HOME": str(self.tmp),
                    "CODEINTEL_PRIVATE_DIR": str(self.priv), "CODEINTEL_PYRUN": "python", "PYTHONDONTWRITEBYTECODE": "1"}

    def script(self, rel, body):
        p = self.core / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def run_sh(self, *args):
        return subprocess.run(["bash", *args], capture_output=True, text=True, env=self.env, timeout=120)

    def ran(self):
        return self.log.read_text().split("\n") if self.log.exists() else []

    def secrets(self):
        return dict(re.findall(r"^([A-Z_]+)=(.*)$", (self.core / "secrets.env").read_text(), re.M))

    def test_services_on_a_fresh_install_make_the_tokens_and_reach_the_reindex_loop(self):
        # a fresh install starts the single compose project; an installation that still runs the old per-service
        # projects keeps starting them one by one until the switchover
        layouts = (("single project", None, ["single", "reindex --project sample"]),
                   ("old per-service projects", "codeintel-docs\ncodeintel-rules\n",
                    ["docs", "serena", "graph", "worklog", "rules", "reindex --project sample"]))
        for layout, legacy, expected in layouts:
            for case, body in (("secrets.env without tokens", "CONTEXT7_API_KEY=\n"), ("no secrets.env at all", None)):
                with self.subTest(layout=layout, case=case):
                    self.legacy.unlink(missing_ok=True)
                    if legacy:
                        self.legacy.write_text(legacy)
                    self._fresh_install(body, expected)

    def _fresh_install(self, body, expected):
        self.log.unlink(missing_ok=True)
        sec = self.core / "secrets.env"
        sec.unlink(missing_ok=True)
        if body is not None:
            sec.write_text(body)
        r = self.run_sh(str(self.core / "install.sh"), "services")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([l for l in self.ran() if l], expected)
        s = self.secrets()
        self.assertRegex(s.get("CODEINTEL_PROXY_TOKEN", ""), r"^[0-9a-f]{48}$")
        self.assertRegex(s.get("CODEINTEL_OWNER_TOKEN", ""), r"^[0-9a-f]{48}$")
        self.assertNotEqual(s["CODEINTEL_PROXY_TOKEN"], s["CODEINTEL_OWNER_TOKEN"])
        self.assertEqual(stat.S_IMODE(sec.stat().st_mode), 0o600)
        for v in (s["CODEINTEL_PROXY_TOKEN"], s["CODEINTEL_OWNER_TOKEN"]):
            self.assertNotIn(v, r.stdout + r.stderr)
        # a second run keeps the tokens it made
        again = self.run_sh(str(self.core / "install.sh"), "services")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(self.secrets(), s)

    def test_the_up_scripts_stay_strict_when_run_alone(self):
        (self.core / "secrets.env").write_text("CONTEXT7_API_KEY=\n")
        os.chmod(self.core / "secrets.env", 0o600)
        for s in ("worklog", "rules"):
            with self.subTest(service=s):
                r = self.run_sh(str(self.core / f"services/{s}/up.sh"))
                self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("CODEINTEL_PROXY_TOKEN", r.stderr)
        self.assertNotIn("CODEINTEL_PROXY_TOKEN=", (self.core / "secrets.env").read_text())
        self.assertEqual(self.ran(), [])


if __name__ == "__main__":
    unittest.main()
