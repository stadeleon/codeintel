"""``codeintel.mk`` with and without ``CI_REPORTS`` (PLAN 2B, Task B3, DESIGN 15.6).

References: ``testdata/make-n/<target>.txt`` is ``make -n`` of the gate targets without reports (first taken before the change,
commit 8828802; regenerated 17.12.2026 when the guard configs and directories moved to the private overlay: the only differences
were the private paths, the directory names and the skip line of an unset CI_TS_DIRS), in the same container layout (core at
/overlay, a neutral private overlay at /priv-overlay, tree at /tree, project demo). Without ``CI_REPORTS`` the output must be
byte-identical: the gate must not change. With ``CI_REPORTS`` the guards leave machine reports in that
folder and nothing in the tree.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from guard_fakes import FAKE_DOCKER, FAKE_RSYNC
from support import TESTDATA

OVERLAY = Path("/overlay")
# the private overlay of the demo project at a fixed path (make -n prints it): the directories the guards check
PRIVATE = Path("/priv-overlay")
PRIVATE_MK = "CI_PY_DIR  := api\nCI_GO_DIR  := gateway\nCI_TS_DIRS := frontend worker\n"
REFS = TESTDATA / "make-n"
GATE_TARGETS = ("codeintel-arch-py", "codeintel-arch-go", "codeintel-arch-ts", "codeintel-semgrep",
                "codeintel-semgrep-selftest", "codeintel-guards", "codeintel-semgrep-all")
REPORTS_TARGETS = ("codeintel-arch-py", "codeintel-arch-go", "codeintel-arch-ts", "codeintel-semgrep",
                   "codeintel-semgrep-selftest")


def fake_private(root: Path) -> Path:
    """A neutral private overlay: its codeintel.mk names the directories, semgrep/ and semgrep-tests/ come from examples/private."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "codeintel.mk").write_text(PRIVATE_MK)
    for d in ("semgrep", "semgrep-tests"):
        if not (root / d).exists():
            shutil.copytree(OVERLAY / "examples/private" / d, root / d)
    return root


def make_n(target: str, *extra: str) -> str:
    """``make -n`` of one target at fixed paths (the output names them)."""
    r = subprocess.run(["make", "-n", "-C", "/tree", "-f", str(OVERLAY / "codeintel.mk"), "CODEINTEL_DIR=/overlay",
                        f"CODEINTEL_PRIVATE_DIR={PRIVATE}", "CODEINTEL_PROJECT=demo", *extra, target], capture_output=True, text=True, timeout=60,
                       cwd="/tmp", env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


class WithoutReportsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs("/tree", exist_ok=True)  # the tree only has to exist for `make -C`
        fake_private(PRIVATE)

    def test_every_gate_target_is_byte_identical_to_the_reference_made_before_the_change(self):
        for target in GATE_TARGETS:
            with self.subTest(target=target):
                self.assertEqual(make_n(target), (REFS / f"{target}.txt").read_text(encoding="utf-8"))

    def test_an_empty_or_blank_CI_REPORTS_is_the_same_as_none(self):
        for value in ("", " "):
            with self.subTest(value=value):
                self.assertEqual(make_n("codeintel-arch-ts", f"CI_REPORTS={value}"),
                                 (REFS / "codeintel-arch-ts.txt").read_text(encoding="utf-8"))

    def test_the_references_are_not_empty_and_keep_the_known_violations_baseline(self):
        self.assertIn("--ignore-known", (REFS / "codeintel-arch-ts.txt").read_text(encoding="utf-8"))
        for target in GATE_TARGETS:
            self.assertGreaterEqual(len((REFS / f"{target}.txt").read_text(encoding="utf-8").splitlines()), 3, target)


class WithReportsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs("/tree", exist_ok=True)
        fake_private(PRIVATE)

    def n(self, target):
        return make_n(target, "CI_REPORTS=/rep")

    def test_a_target_differs_from_the_reference_so_the_reports_are_really_requested(self):
        for target in REPORTS_TARGETS:
            with self.subTest(target=target):
                self.assertNotEqual(self.n(target), (REFS / f"{target}.txt").read_text(encoding="utf-8"))

    def test_import_linter_log_and_exit_code_go_to_the_reports_folder(self):
        out = self.n("codeintel-arch-py")
        self.assertIn("> /rep/py-architecture.log", out)
        self.assertIn("/rep/py-architecture.rc", out)

    def test_golangci_writes_a_sarif_into_the_reports_folder(self):
        out = self.n("codeintel-arch-go")
        self.assertIn("--output.sarif.path=/reports/go-architecture.sarif", out)
        self.assertIn("-v /rep:/reports", out)
        self.assertIn("/rep/go-architecture.rc", out)

    def test_depcruise_gives_json_per_package_and_the_text_gate_is_depcruise_fmt_on_the_same_json(self):
        out = self.n("codeintel-arch-ts")
        self.assertIn("--output-type json", out)
        self.assertIn("depcruise-fmt", out)
        self.assertIn("-e -T err", out)
        self.assertIn("/rep/ts-$pkg.json", out)
        self.assertNotIn("--ignore-known", out)  # baselines are applied by the service now (DESIGN 15.5)

    def test_semgrep_gets_the_reports_folder_as_its_fifth_argument(self):
        out = self.n("codeintel-semgrep")
        self.assertRegex(out, r"semgrep-gate\.sh \S+ /priv-overlay/semgrep \S+ ERROR /rep\b")

    def test_the_selftest_leaves_its_log_and_code(self):
        out = self.n("codeintel-semgrep-selftest")
        self.assertIn("/rep/semgrep-selftest.log", out)
        self.assertIn("/rep/semgrep-selftest.rc", out)

    def test_nothing_is_written_into_the_tree_and_the_tree_is_never_a_writable_mount(self):
        for target in REPORTS_TARGETS:
            out = self.n(target)
            with self.subTest(target=target):
                self.assertNotRegex(out, r"-v /tree\S*:\S+(?<!:ro)(\s|$)")  # a mount of the tree that is not read-only
                self.assertNotRegex(out, r">>?\s*/tree")  # a redirect into the tree
                self.assertNotIn("--output-file=/tree", out)

    def test_every_write_path_of_the_reports_targets_is_under_the_reports_folder_or_the_cache(self):
        for target in REPORTS_TARGETS:
            out = self.n(target)
            for m in re.finditer(r">>?\s*(\S+)", out):
                with self.subTest(target=target, path=m.group(1)):
                    dest = m.group(1)
                    self.assertTrue(dest.startswith(("/rep/", "$(", "/dev/null", "&")) or dest == "/dev/null", dest)


class GateParityTest(unittest.TestCase):
    """The REAL make with a docker double: the same terminal text and the same exit code with and without CI_REPORTS."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ov = self.tmp / "ov"
        (self.ov / "bin").mkdir(parents=True)
        for name in ("safe-copy.sh", "projects.sh", "semgrep-gate.sh", "semgrep-selftest.sh"):
            shutil.copy(OVERLAY / "bin" / name, self.ov / "bin" / name)
        shutil.copy(OVERLAY / "codeintel.mk", self.ov / "codeintel.mk")
        shutil.copy(OVERLAY / "secret-excludes.txt", self.ov / "secret-excludes.txt")
        shutil.copy(OVERLAY / "semgrep.ignore", self.ov / "semgrep.ignore")  # the gate reads the ignore list of the overlay root
        self.priv = fake_private(self.tmp / "priv")
        (self.priv / "codeintel-projects.yaml").write_text("version: 1\n")
        self.tree = self.tmp / "tree"
        for d in ("api", "gateway", "frontend", "worker"):
            (self.tree / d).mkdir(parents=True)
            (self.tree / d / "x.txt").write_text("x\n")
        shim = self.tmp / "shim"
        shim.mkdir()
        for name, body in (("docker", FAKE_DOCKER), ("rsync", FAKE_RSYNC)):
            (shim / name).write_text("#!/bin/sh\n" + body)
            (shim / name).chmod(0o755)
        self.shim = shim
        self.reports = self.tmp / "reports"
        rep = TESTDATA / "reports" / "demo"
        self.env = {"PATH": f"{shim}:/usr/bin:/bin", "HOME": str(self.tmp), "FAKE_IL_LOG": str(rep / "importlinter-broken.log"),
                    "FAKE_IL_RC": "1", "FAKE_GO_SARIF": str(rep / "golangci-depguard-violation.sarif"), "FAKE_GO_RC": "1",
                    "FAKE_DC_FRONTEND": str(rep / "depcruise-frontend-violation.json"),
                    "FAKE_DC_WORKER": str(rep / "depcruise-worker-green.json"), "FAKE_DC_RC": "1", "FAKE_FMT_RC": "1",
                    "FAKE_SG_SARIF": str(rep / "semgrep-local.sarif"), "FAKE_SG_LOG": str(rep / "semgrep-local.log"),
                    "FAKE_SG_RC": "0", "FAKE_DOCKER_LOG": str(self.tmp / "docker.log")}

    def make(self, target, reports=None, **env):
        args = ["make", "-C", str(self.tree), "-f", str(self.ov / "codeintel.mk"), f"CODEINTEL_DIR={self.ov}",
                f"CODEINTEL_PRIVATE_DIR={self.priv}", "CODEINTEL_PROJECT=demo", target]
        if reports is not None:
            args.insert(-1, f"CI_REPORTS={reports}")
        return subprocess.run(args, capture_output=True, text=True, timeout=120, env={**self.env, **env})

    def test_import_linter_exits_the_same_and_prints_the_same_text_and_leaves_a_report(self):
        plain = self.make("codeintel-arch-py")
        with_reports = self.make("codeintel-arch-py", self.reports)
        self.assertEqual(plain.returncode, with_reports.returncode)
        self.assertNotEqual(plain.returncode, 0)
        self.assertEqual(plain.stdout.replace(str(self.tmp), "T"), with_reports.stdout.replace(str(self.tmp), "T"))
        self.assertIn("services не імпортують routers BROKEN", (self.reports / "py-architecture.log").read_text("utf-8"))
        self.assertEqual((self.reports / "py-architecture.rc").read_text().strip(), "1")

    def test_golangci_exits_the_same_and_leaves_the_sarif_and_the_code(self):
        plain = self.make("codeintel-arch-go")
        with_reports = self.make("codeintel-arch-go", self.reports)
        self.assertEqual(plain.returncode, with_reports.returncode)
        self.assertNotEqual(with_reports.returncode, 0)
        self.assertTrue((self.reports / "go-architecture.sarif").is_file())
        self.assertEqual((self.reports / "go-architecture.rc").read_text().strip(), "1")

    def test_depcruise_leaves_json_per_package_and_the_text_gate_still_fails_the_target(self):
        r = self.make("codeintel-arch-ts", self.reports)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("src/lib/zz_viol.ts", (self.reports / "ts-frontend.json").read_text("utf-8"))
        self.assertTrue((self.reports / "ts-worker.json").is_file())  # the second package is still cruised after the first one failed
        self.assertEqual((self.reports / "ts-frontend.rc").read_text().strip(), "1")

    def test_a_green_guard_is_green_with_reports_too(self):
        env = {"FAKE_IL_LOG": str(TESTDATA / "reports/demo/importlinter-green.log"), "FAKE_IL_RC": "0"}
        self.assertEqual(self.make("codeintel-arch-py", self.reports, **env).returncode, 0)
        self.assertEqual((self.reports / "py-architecture.rc").read_text().strip(), "0")

    def test_semgrep_gate_without_reports_writes_no_report_and_passes_no_sarif_flag(self):
        self.make("codeintel-semgrep")
        log = (self.tmp / "docker.log").read_text()
        self.assertNotIn("--sarif-output", log)
        self.assertNotIn(":/reports", log)

    def test_semgrep_gate_with_reports_leaves_sarif_log_and_code(self):
        r = self.make("codeintel-semgrep", self.reports)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.reports / "semgrep.sarif").is_file())
        self.assertIn("rules on", (self.reports / "semgrep.log").read_text("utf-8"))
        self.assertEqual((self.reports / "semgrep.rc").read_text().strip(), "0")

    def test_semgrep_that_scanned_zero_files_exits_3_leaves_no_sarif_and_says_so_in_the_code_file(self):
        log = self.tmp / "zero.log"
        log.write_text("Ran 10 rules on 0 files: 0 findings.\n")
        r = self.make("codeintel-semgrep", self.reports, FAKE_SG_LOG=str(log))
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.reports / "semgrep.sarif").exists())
        self.assertEqual((self.reports / "semgrep.rc").read_text().strip(), "3")

    def test_the_old_semgrep_gate_with_zero_files_is_still_red(self):
        log = self.tmp / "zero.log"
        log.write_text("Ran 10 rules on 0 files: 0 findings.\n")
        self.assertNotEqual(self.make("codeintel-semgrep", FAKE_SG_LOG=str(log)).returncode, 0)


class SelftestIgnoreListTest(unittest.TestCase):
    """``semgrep-selftest.sh`` scans the fixtures with the ignore list of the rules directory (``<dir>/semgrep.ignore``) when it exists, so a
    fixture under ``tests/`` is scanned like the gate scans tests (DEMO-485), and with no list of its own when it does not."""

    DOCKER = ('#!/bin/sh\nfor a in "$@"; do case "$a" in *:/t:ro) host="${a%:/t:ro}"; esac; done\n'
              'case "$*" in *--emacs*) ls -A "$host" > "$SEEN"; [ ! -f "$host/.semgrepignore" ] || cat "$host/.semgrepignore" > "$SEEN_IGNORE";'
              ' printf "a.py:2:1:error(demo-rule)\\n" ;; esac\nexit 0\n')

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dir = self.tmp / "rules-dir"
        (self.dir / "semgrep").mkdir(parents=True)
        (self.dir / "semgrep-tests/tree").mkdir(parents=True)
        (self.dir / "semgrep-tests/tree/a.py").write_text("# ruleid: demo-rule\nbad()\n# ok: demo-rule\ngood()\n")
        shim = self.tmp / "shim"
        shim.mkdir()
        (shim / "docker").write_text(self.DOCKER)
        (shim / "docker").chmod(0o755)
        self.seen, self.seen_ignore = self.tmp / "seen.txt", self.tmp / "seen-ignore.txt"
        self.env = {"PATH": f"{shim}:/usr/bin:/bin", "HOME": str(self.tmp), "SEEN": str(self.seen), "SEEN_IGNORE": str(self.seen_ignore)}

    def selftest(self):
        return subprocess.run(["bash", str(OVERLAY / "bin/semgrep-selftest.sh"), str(self.dir), "img"], capture_output=True, text=True,
                              timeout=60, env=self.env)

    def test_the_ignore_list_of_the_rules_directory_is_copied_next_to_the_fixtures(self):
        (self.dir / "semgrep.ignore").write_text("# ours\n.git/\n")
        r = self.selftest()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(".semgrepignore", self.seen.read_text().split())
        self.assertEqual(self.seen_ignore.read_text(), "# ours\n.git/\n")
        self.assertFalse((self.dir / "semgrep-tests/tree/.semgrepignore").exists(), "the fixture tree itself is never written")

    def test_without_an_ignore_list_no_semgrepignore_is_put_next_to_the_fixtures(self):
        r = self.selftest()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(".semgrepignore", self.seen.read_text().split())
        self.assertFalse(self.seen_ignore.exists())


if __name__ == "__main__":
    unittest.main()
