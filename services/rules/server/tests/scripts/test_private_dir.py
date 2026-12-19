"""Where the core finds its private overlay when CODEINTEL_PRIVATE_DIR is not set.

Single-directory layout: ``<core>/private`` when that directory exists; otherwise the older sibling
``<core>/../codeintel-private``. An explicit CODEINTEL_PRIVATE_DIR always wins. Every script that computes the default
must follow the same order, or a moved overlay is found by some scripts and not by others.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY = Path("/overlay")
FILES = ("bin/lib.sh", "bin/projects.sh", "bin/publish-public.sh", "bin/scan-lib.sh", "codeintel.mk")


class PrivateDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.core = self.tmp / "core"
        for f in FILES:
            (self.core / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(OVERLAY / f, self.core / f)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CODEINTEL")}
        self.env["CODEINTEL_DIR"] = str(self.core)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_(self, *cmd, env=None):
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env or self.env, cwd=self.core)

    def lib(self, env=None):
        r = self.run_("bash", "-c", '. bin/lib.sh; printf "%s" "$CODEINTEL_PRIVATE_DIR"', env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def projects(self):
        r = self.run_("sh", "bin/projects.sh", "names")   # no registry anywhere: the message names the path it looked at
        self.assertEqual(r.returncode, 1)
        return r.stderr

    def publish(self):
        r = self.run_("bash", "bin/publish-public.sh", "--check", "HEAD")   # no denylist: refused naming the path
        self.assertEqual(r.returncode, 2)
        return r.stderr

    def make(self):
        r = self.run_("make", "-s", "-f", "codeintel.mk", "--eval", "print-priv: ; @printf '%s' '$(CODEINTEL_PRIVATE_DIR)'",
                      "print-priv")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_sibling_when_no_private_subdirectory(self):
        sib = str(self.tmp / "codeintel-private")
        self.assertEqual(self.lib(), sib)
        self.assertIn(sib + "/codeintel-projects.yaml", self.projects())
        self.assertIn(sib + "/publish-denylist.txt", self.publish())
        self.assertEqual(self.make(), sib)

    def test_private_subdirectory_wins_over_sibling(self):
        (self.core / "private").mkdir()
        (self.tmp / "codeintel-private").mkdir()
        sub = str(self.core / "private")
        self.assertEqual(self.lib(), sub)
        self.assertIn(sub + "/codeintel-projects.yaml", self.projects())
        self.assertIn(sub + "/publish-denylist.txt", self.publish())
        self.assertEqual(self.make(), sub)

    def test_explicit_variable_wins(self):
        (self.core / "private").mkdir()
        env = dict(self.env, CODEINTEL_PRIVATE_DIR="/elsewhere")
        self.assertEqual(self.lib(env), "/elsewhere")

    def test_every_default_checks_the_subdirectory(self):
        """Static guard: a script that defaults to the sibling must check <core>/private first (same line)."""
        bad = []
        paths = [OVERLAY / f for f in ("codeintel.mk", "install.sh", "uninstall.sh", "up.sh")]
        paths += list((OVERLAY / "bin").rglob("*")) + list((OVERLAY / "services").rglob("*.sh"))
        for p in sorted(paths):
            if not p.is_file() or p.suffix not in ("", ".sh", ".mk") or "/tests/" in str(p):
                continue
            try:
                text = p.read_text()
            except (UnicodeDecodeError, OSError):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                if re.search(r"codeintel-private\)?\}?\"?\)?\s*($|[;#])", line) or "/../codeintel-private" in line:
                    if "/private" not in line.replace("codeintel-private", ""):
                        bad.append(f"{p.relative_to(OVERLAY)}:{n}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
