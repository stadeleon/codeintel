"""bin/project-export.sh and bin/project-import.sh against two real service instances (run through ``run.sh``: bash, git, curl, python).

* export: the tarball holds the project's own files, the installation-wide files it relies on, the registry entry with host paths
  replaced by ``__CODEINTEL_<NAME>__``, the rules settings and exceptions read with GET, and a manifest; never the worklog, notes,
  other projects or any key. A token shape, a value of secrets.env or a secret-named value of the project's .env in a staged
  file refuses the export and writes nothing; the output names counts and files, never the value.
* --with-catalogue: a `git bundle` of the catalogue at the commit the settings are pinned to (not its HEAD); a secret anywhere
  in the history it carries refuses the export; import --catalogue-path restores it (no remote), leaves a checkout that has the
  commit alone and refuses any other non-empty directory.
* services/rules/import-catalogue.sh reads rules.yaml from the private overlay (never the core's services/rules/), refuses a
  dirty catalogue, and imports the catalogue's HEAD.
* bin/projects.sh check fails when a registry repo_path is not a git checkout on this host.
* --drop-example removes the untouched example project of examples/private (registry entry and `default:`, its unchanged
  work log entry) and every file still byte-identical to the example (layer, mapping, Semgrep rules and fixtures,
  baselines, an unreferenced runtime-readers file), and example library lines no remaining project lists; without it the
  plan names it, --take-shared warns about example Semgrep rules; a changed example entry or file is left alone.
* import: --dry-run writes nothing and shows the diff; the registry entry is merged and validated; an existing key is refused
  without --force; a runtime-readers file of another project is not overwritten; unresolved placeholders refuse; the rules data
  goes through the owner session (the owner key only in a mode-600 header file: never argv, never output); a second run sends
  nothing; an unsafe archive member is refused.
The helper runs with the image's python (CODEINTEL_PYRUN) and git directly (CODEINTEL_GIT): no docker inside the test.
"""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

import uvicorn
import yaml

from support import OWNER_TOKEN, TOKEN, git
from world import World

OVERLAY = Path("/overlay")   # the core under test (read only)
PORT_A, PORT_B = 18821, 18822
URL_A, URL_B = f"http://127.0.0.1:{PORT_A}", f"http://127.0.0.1:{PORT_B}"
HERE: dict = {}
ENV_SECRET = "env-api-key-value-0123456789"
GH = "gh" + "p_" + "A" * 30   # a token shape, written in pieces


def _serve(w: World, port: int):
    server = uvicorn.Server(uvicorn.Config(w.env.app(), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:  # a condition with a bound, not a pause
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
            return server, thread
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("the instance did not come up")


def setUpModule():
    a = World()
    a.override("DOC-001", "disable", reason="legacy docs, measured")
    a.override("TEST-018", "severity", severity="warning", paths=["server/**"], reason="suite being replaced")
    b = World(settings=False)
    HERE["a"], HERE["b"] = a, b
    HERE["servers"] = [_serve(a, PORT_A), _serve(b, PORT_B)]


def tearDownModule():
    for server, thread in HERE["servers"]:
        server.should_exit = True
        thread.join(10)
    HERE["a"].close()
    HERE["b"].close()


def tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        if p.is_file():
            h.update(p.read_bytes())
            h.update(oct(p.stat().st_mode).encode())
    return h.hexdigest()


class TransferCase(unittest.TestCase):
    def setUp(self):
        self.a, self.b = HERE["a"], HERE["b"]
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.core = self.tmp / "core"
        shutil.copytree(OVERLAY / "bin", self.core / "bin")
        (self.core / "services/graph/server").mkdir(parents=True)
        (self.core / "services/rules").mkdir(parents=True)
        shutil.copy(OVERLAY / "services/rules/import-catalogue.sh", self.core / "services/rules/import-catalogue.sh")
        shutil.copytree(OVERLAY / "examples", self.core / "examples")
        shutil.copy(OVERLAY / "services/graph/server/projects.py", self.core / "services/graph/server/projects.py")
        (self.core / "secrets.env").write_text(f"CODEINTEL_PROXY_TOKEN={TOKEN}\nCODEINTEL_OWNER_TOKEN={OWNER_TOKEN}\n")
        os.chmod(self.core / "secrets.env", 0o600)
        self.repo = Path(self.a.repo.path)
        (self.repo / ".env").write_text(f"API_KEY={ENV_SECRET}\nAPP_URL=http://localhost:8000/some/long/path\n")
        self.addCleanup(lambda: (self.repo / ".env").unlink(missing_ok=True))
        self.src = self.tmp / "src-overlay"
        self.make_overlay(self.src)
        self.out = self.tmp / "out"
        self.out.mkdir()
        self.shim = self.tmp / "shim"
        self.shim.mkdir()
        self.curl_log = self.tmp / "curl.log"
        self.hdr_log = self.tmp / "hdr.log"
        # curl shim: logs argv and, for every @file argument, its mode and whether it holds the owner key (never the key)
        (self.shim / "curl").write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$@" >> {self.curl_log}\n'
            'for a in "$@"; do case "$a" in @*) f="${a#@}"; '
            f'echo "$(stat -c %a "$f") $(grep -c -F "{OWNER_TOKEN}" "$f") $f" >> {self.hdr_log};; esac; done\n'
            'exec /usr/bin/curl "$@"\n')
        (self.shim / "curl").chmod(0o755)

    # ---- fixtures ----------------------------------------------------------------------------------------------
    def make_overlay(self, root: Path, project=True):
        files = {
            "codeintel-projects.yaml": (
                "# registry of the test installation\nversion: 1\nprojects:\n"
                + (f"  sample:\n    title: Sample\n    repo_path: {self.repo}   # the checkout\n    branch: dev\n"
                   "    graph:\n      services:\n        - {name: server, indexer: scip-python}\n"
                   "      runtime_readers: graph/runtime-readers.json   # relative to the overlay\n"
                   "    docs:\n      library: sample-docs\n      paths: [docs]\n      libraries: [libone@1.2.3]\n"
                   if project else "")
                + f"  demo:\n    title: Demo\n    repo_path: {self.tmp}/demo-checkout\n    branch: local\n"
                  "    graph:\n      services:\n        - {name: api, indexer: scip-python}\n"),
            "projects/sample/AGENTS.local.md": f"# sample layer\nThe overlay lives in `{root}`.\n" if project else None,
            "rules/mappings/sample.yaml": "project: sample\nsuites: {}\n" if project else None,
            "rules/runners/sample.sh": '#!/bin/sh\nO="${CODEINTEL_DIR:-x}"\necho run\n' if project else None,
            "graph/runtime-readers.json": '{"version": 1, "rules": []}\n' if project else None,
            "AGENTS.local.md": "# common layer\n",
            "codeintel.mk": "CI_PY_DIR := server\n",
            "guards/py/importlinter.ini": "[importlinter]\nroot_package = app\n",
            "semgrep/rules.yml": "rules: []\n",
            "rules/rules.yaml": f"catalogue:\n  path: {self.tmp}/catalogue   # host path\ndiscovery:\n  stack_file: /private-rules/stack.yaml\n",
            "rules/stack.yaml": "languages: {}\n",
            "docs/libraries.txt": "# catalogue\nlibone 1.2.3 https://example.test/libone --max-pages 10\nlibtwo 2.0.0 https://example.test/libtwo\n",
            "worklog/projects.yaml": "projects: {sample: {jira: {keys: [SMP]}}}\n",
            "notes/private.md": "owner notes\n",
            "publish-denylist.txt": "sample\n",
        }
        for rel, body in files.items():
            if body is None:
                continue
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        if project:
            (root / "rules/runners/sample.sh").chmod(0o755)

    def run_sh(self, script, *args, priv=None, url=URL_A, **env):
        e = {"PATH": f"{self.shim}:/usr/local/bin:/usr/bin:/bin", "HOME": str(self.tmp), "CODEINTEL_DIR": str(self.core),
             "CODEINTEL_PRIVATE_DIR": str(priv or self.src), "RULES_URL": url, "CODEINTEL_PYRUN": "python",
             "CODEINTEL_GIT": "git", "PYTHONDONTWRITEBYTECODE": "1"}
        e.update(env)
        return subprocess.run(["bash", str(self.core / "bin" / script), *args], capture_output=True, text=True, env=e,
                              timeout=180)

    def export(self, *args, name="sample.tgz", **kw):
        return self.run_sh("project-export.sh", "sample", "--out", str(self.out / name), *args, **kw), self.out / name

    def members(self, tgz: Path) -> dict[str, bytes]:
        with tarfile.open(tgz, "r:gz") as t:
            return {m.name.split("/", 1)[1]: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}

    def repack(self, tgz: Path, edit) -> Path:
        """A copy of the archive with ``edit(stage root)`` applied and the manifest checksums updated."""
        st = self.tmp / f"re-{time.monotonic_ns()}"
        with tarfile.open(tgz, "r:gz") as t:
            t.extractall(st, filter="data")
        root = st / "codeintel-export"
        edit(root)
        m = json.loads((root / "manifest.json").read_text())
        for f in m["files"]:
            f["sha256"] = hashlib.sha256((root / f["path"]).read_bytes()).hexdigest()
        (root / "manifest.json").write_text(json.dumps(m))
        out = self.out / f"{st.name}.tgz"
        r = subprocess.run(["python", str(self.core / "bin/project_transfer.py"), "pack", "--stage", str(st), "--out", str(out)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return out

    def fresh_overlay(self) -> Path:
        """The colleague's overlay: another project, its own common layer, a catalogue without the project's library."""
        dst = self.tmp / f"dst-{time.monotonic_ns()}"
        self.make_overlay(dst, project=False)
        (dst / "AGENTS.local.md").write_text("# their common layer\n")
        (dst / "docs/libraries.txt").write_text("libtwo 2.0.0 https://example.test/libtwo\n")
        return dst

    def assert_no_keys(self, *texts):
        for t in texts:
            self.assertNotIn(TOKEN, t)
            self.assertNotIn(OWNER_TOKEN, t)
            self.assertNotIn(ENV_SECRET, t)


class ExportTest(TransferCase):
    def test_the_archive_holds_the_project_and_its_shared_files_and_no_host_paths_or_keys(self):
        r, tgz = self.export("--with-results")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(stat.S_IMODE(tgz.stat().st_mode), 0o600)
        files = self.members(tgz)
        for want in ("manifest.json", "registry/sample.yaml", "project/projects/sample/AGENTS.local.md",
                     "project/rules/mappings/sample.yaml", "project/rules/runners/sample.sh", "project/graph/runtime-readers.json",
                     "shared/AGENTS.local.md", "shared/codeintel.mk", "shared/guards/py/importlinter.ini", "shared/semgrep/rules.yml",
                     "shared/rules/rules.yaml", "shared/rules/stack.yaml", "shared/docs/libraries.txt",
                     "rules/settings.json", "rules/overrides.json", "rules/stack-decisions.json", "rules/results.json"):
            self.assertIn(want, files)
        for path in files:
            self.assertFalse(path.startswith(("project/worklog", "shared/worklog", "shared/notes", "project/notes")), path)
            self.assertNotIn("publish-denylist", path)
            self.assertNotIn("demo", path)
        blob = b"".join(files.values()).decode("utf-8", "replace")
        self.assertNotIn(str(self.repo), blob)
        self.assertNotIn(str(self.src), blob)
        self.assertNotIn(str(self.tmp), blob)
        self.assert_no_keys(blob, r.stdout, r.stderr)
        frag = yaml.safe_load(files["registry/sample.yaml"])
        self.assertEqual(frag["sample"]["repo_path"], "__CODEINTEL_REPO_PATH__")
        self.assertIn("# the checkout", files["registry/sample.yaml"].decode())     # comments kept
        self.assertNotIn("demo", files["registry/sample.yaml"].decode())
        self.assertIn(b"__CODEINTEL_PRIVATE_DIR__", files["project/projects/sample/AGENTS.local.md"])
        self.assertIn(b"__CODEINTEL_CATALOGUE_PATH__", files["shared/rules/rules.yaml"])
        self.assertIn(b"libone 1.2.3", files["shared/docs/libraries.txt"])
        self.assertNotIn(b"libtwo", files["shared/docs/libraries.txt"])
        ov = json.loads(files["rules/overrides.json"])
        self.assertEqual(sorted(o["rule_id"] for o in ov), ["DOC-001", "TEST-018"])
        m = json.loads(files["manifest.json"])
        self.assertEqual((m["format"], m["project"]), ("codeintel-project-export/1", "sample"))
        self.assertEqual(m["rules"]["overrides"], 2)
        self.assertEqual(m["rules"]["catalogue_sha"], self.a.env.catalogue_sha)
        self.assertTrue(any("worklog" in x["what"] for x in m["excluded"]))
        with tarfile.open(tgz, "r:gz") as t:
            runner = t.getmember("codeintel-export/project/rules/runners/sample.sh")
        self.assertTrue(runner.mode & 0o100)
        # the agent key only ever travelled in a header file
        self.assertNotIn(TOKEN, self.curl_log.read_text())

    def test_a_token_shape_refuses_the_export_and_writes_nothing(self):
        (self.src / "projects/sample/AGENTS.local.md").write_text(f"pasted by mistake: {GH}\n")
        r, tgz = self.export("--no-rules")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertFalse(tgz.exists())
        self.assertIn("github token", r.stdout)
        self.assertNotIn(GH, r.stdout + r.stderr)

    def test_a_value_of_secrets_env_or_of_the_projects_env_refuses_the_export(self):
        for leak in (OWNER_TOKEN, ENV_SECRET):
            with self.subTest(leak=leak[:6]):
                (self.src / "semgrep/rules.yml").write_text(f"rules: []\n# {leak}\n")
                r, tgz = self.export("--no-rules", name=f"x-{leak[:4]}.tgz")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertFalse(tgz.exists())
                self.assertRegex(r.stdout, r"secret values \(\d+\)\s+1 hit")
                self.assert_no_keys(r.stdout, r.stderr)
        (self.src / "semgrep/rules.yml").write_text("rules: []\n# http://localhost:8000/some/long/path\n")  # an ordinary .env value
        r, _ = self.export("--no-rules", name="ordinary.tgz")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_unknown_project_or_an_existing_output_is_refused(self):
        r = self.run_sh("project-export.sh", "nosuch", "--no-rules", "--out", str(self.out / "n.tgz"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        (self.out / "busy.tgz").write_text("x")
        r, _ = self.export("--no-rules", name="busy.tgz")
        self.assertEqual(r.returncode, 2)
        self.assertEqual((self.out / "busy.tgz").read_text(), "x")


class ImportTest(TransferCase):
    def setUp(self):
        super().setUp()
        r, self.tgz = self.export()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.target_repo = self.tmp / "colleague" / "sample"
        self.target_repo.mkdir(parents=True)

    def imp(self, priv, *args, url=URL_B, tgz=None):
        return self.run_sh("project-import.sh", str(tgz or self.tgz), "--repo-path", str(self.target_repo), *args,
                           priv=priv, url=url)

    def test_dry_run_writes_nothing_and_shows_the_registry_diff(self):
        dst = self.fresh_overlay()
        before = tree_digest(dst)
        r = self.imp(dst, "--dry-run", "--no-rules")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(tree_digest(dst), before)
        self.assertIn("+++ b/codeintel-projects.yaml", r.stdout)
        self.assertIn(f"+    repo_path: {self.target_repo}", r.stdout)
        self.assertIn("add         projects/sample/AGENTS.local.md", r.stdout)
        self.assertIn("keep        AGENTS.local.md", r.stdout)       # an installation-wide file that differs stays yours
        self.assertIn("append      docs/libraries.txt", r.stdout)
        self.assertIn("dry run: nothing was written", r.stdout)

    def test_import_merges_the_entry_substitutes_paths_and_refuses_a_second_time_without_force(self):
        dst = self.fresh_overlay()
        r = self.imp(dst, "--no-rules")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        reg = yaml.safe_load((dst / "codeintel-projects.yaml").read_text())
        self.assertEqual(sorted(reg["projects"]), ["demo", "sample"])
        self.assertEqual(reg["projects"]["sample"]["repo_path"], str(self.target_repo))
        self.assertIn("# registry of the test installation", (dst / "codeintel-projects.yaml").read_text())
        layer = (dst / "projects/sample/AGENTS.local.md").read_text()
        self.assertIn(str(dst), layer)
        self.assertTrue(os.access(dst / "rules/runners/sample.sh", os.X_OK))
        self.assertIn('"${CODEINTEL_DIR:-x}"', (dst / "rules/runners/sample.sh").read_text())  # shell text untouched
        self.assertEqual((dst / "AGENTS.local.md").read_text(), "# their common layer\n")   # kept
        libs = (dst / "docs/libraries.txt").read_text()
        self.assertEqual((libs.count("libone 1.2.3"), libs.count("libtwo 2.0.0")), (1, 1))
        self.assertEqual(subprocess.run(["grep", "-rl", "__CODEINTEL_", str(dst)], capture_output=True).stdout, b"")
        self.assertFalse((dst / "worklog/projects.yaml").read_text().count("SMP") > 1)
        self.assertIn("services/graph/reindex.sh --project sample", r.stdout)
        before = tree_digest(dst)
        again = self.imp(dst, "--no-rules")
        self.assertEqual(again.returncode, 1, again.stdout + again.stderr)
        self.assertIn("already exists", again.stderr)
        self.assertEqual(tree_digest(dst), before)
        forced = self.imp(dst, "--no-rules", "--force")
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        self.assertEqual(list(yaml.safe_load((dst / "codeintel-projects.yaml").read_text())["projects"]).count("sample"), 1)

    def test_a_runtime_readers_file_of_another_project_is_not_overwritten(self):
        dst = self.fresh_overlay()
        (dst / "graph").mkdir()
        (dst / "graph/runtime-readers.json").write_text('{"version": 1, "rules": ["theirs"]}\n')
        r = self.imp(dst, "--no-rules")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("theirs", (dst / "graph/runtime-readers.json").read_text())
        self.assertTrue((dst / "graph/runtime-readers-sample.json").is_file())
        reg = yaml.safe_load((dst / "codeintel-projects.yaml").read_text())
        self.assertEqual(reg["projects"]["sample"]["graph"]["runtime_readers"], "graph/runtime-readers-sample.json")

    def test_take_shared_needs_a_catalogue_path_when_rules_yaml_is_written(self):
        dst = self.fresh_overlay()
        (dst / "rules/rules.yaml").unlink()
        (dst / "rules").mkdir(exist_ok=True)
        before = tree_digest(dst)
        r = self.imp(dst, "--no-rules", "--take-shared")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("CATALOGUE_PATH", r.stderr)
        self.assertEqual(tree_digest(dst), before)
        cat = self.tmp / "my-catalogue"
        cat.mkdir()
        r = self.imp(dst, "--no-rules", "--take-shared", "--catalogue-path", str(cat))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"path: {cat}", (dst / "rules/rules.yaml").read_text())
        self.assertIn("libone", (dst / "docs/libraries.txt").read_text())

    def test_rules_data_goes_through_the_owner_session_and_a_second_run_sends_nothing(self):
        dst = self.fresh_overlay()
        # an archive naming a catalogue commit this instance has not imported cannot pin settings
        unknown = self.repack(self.tgz, lambda root: (root / "rules/settings.json").write_text(json.dumps(
            {**json.loads((root / "rules/settings.json").read_text()), "catalogue": {"sha": "0" * 40}})))
        r = self.imp(dst, "--rules-only", "--settings", "--dry-run", tgz=unknown)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("is not imported here", r.stdout)
        sha_b = self.b.env.catalogue_sha
        tgz = self.repack(self.tgz, lambda root: (root / "rules/settings.json").write_text(json.dumps(
            {**json.loads((root / "rules/settings.json").read_text()), "level": "strict",
             "catalogue": {"sha": sha_b, "version_at_export": 1}})))
        r = self.imp(dst, "--rules-only", "--settings", tgz=tgz)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("sent: 3 ok, 0 failed", r.stdout)
        got = self.b.client.get("/api/projects/sample/settings", headers=self.b.H).json()
        self.assertEqual(got["level"], "strict")
        self.assertEqual(sorted(o["rule_id"] for o in got["overrides"]), ["DOC-001", "TEST-018"])
        # the owner key: only in mode-600 header files, never in argv or output
        self.assertNotIn(OWNER_TOKEN, self.curl_log.read_text())
        owner_files = [l.split() for l in self.hdr_log.read_text().splitlines() if l.split()[1] != "0"]
        self.assertEqual(len(owner_files), 1)
        self.assertEqual(owner_files[0][0], "600")
        self.assert_no_keys(r.stdout, r.stderr)
        again = self.imp(dst, "--rules-only", "--settings", tgz=tgz)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("nothing to change", again.stdout)
        self.assertEqual(len(self.b.client.get("/api/projects/sample/settings", headers=self.b.H).json()["overrides"]), 2)

    def test_settings_set_by_discovery_are_skipped_unless_asked(self):
        tgz = self.repack(self.tgz, lambda root: (root / "rules/settings.json").write_text(json.dumps(
            {**json.loads((root / "rules/settings.json").read_text()), "set_by": "discovery"})))
        r = self.imp(self.fresh_overlay(), "--rules-only", "--dry-run", tgz=tgz)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("set by discovery", r.stdout)

    def test_an_unreachable_service_defers_and_a_wrong_key_is_refused(self):
        tgz = self.repack(self.tgz, lambda root: None)
        r = self.run_sh("project-import.sh", str(tgz), "--rules-only", url="http://127.0.0.1:1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("DEFERRED", r.stdout)
        (self.core / "secrets.env").write_text("CODEINTEL_PROXY_TOKEN=not-the-key-of-this-service\n")
        r = self.run_sh("project-import.sh", str(tgz), "--rules-only", url=URL_B)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("refused the agent key", r.stderr)

    def test_a_fresh_install_without_a_proxy_token_imports_the_overlay_and_defers_the_rules(self):
        # the normal order on a new machine: import first, ./install.sh proxy later; --rules-only stays strict
        for case, secrets in (("no secrets.env", None), ("no token in it", "CONTEXT7_API_KEY=\n")):
            with self.subTest(case=case):
                if secrets is None:
                    (self.core / "secrets.env").unlink(missing_ok=True)
                else:
                    (self.core / "secrets.env").write_text(secrets)
                dst = self.fresh_overlay()
                r = self.imp(dst)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("sample", yaml.safe_load((dst / "codeintel-projects.yaml").read_text())["projects"])
                self.assertIn("DEFERRED: no proxy token yet (./install.sh proxy), then --rules-only", r.stdout)
                self.assertIn("services/graph/reindex.sh --project sample", r.stdout)
                strict = self.run_sh("project-import.sh", str(self.tgz), "--rules-only", priv=dst, url=URL_B)
                self.assertNotEqual(strict.returncode, 0, strict.stdout + strict.stderr)
                self.assertIn("CODEINTEL_PROXY_TOKEN", strict.stderr)

    def test_an_unsafe_archive_member_is_refused(self):
        bad = self.out / "bad.tgz"
        with tarfile.open(bad, "w:gz") as t:
            data = b"x"
            info = tarfile.TarInfo("codeintel-export/../../escape.txt")
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        dst = self.fresh_overlay()
        before = tree_digest(dst)
        r = self.imp(dst, "--no-rules", tgz=bad)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("unsafe", r.stderr)
        self.assertEqual(tree_digest(dst), before)
        self.assertFalse((self.tmp / "escape.txt").exists())


class CatalogueTest(TransferCase):
    def setUp(self):
        super().setUp()
        self.cat = self.tmp / "dev-rules"
        shutil.copytree(self.a.env.catalogue_dir, self.cat, symlinks=True)
        self.pinned = self.a.env.catalogue_sha
        self.ahead = self.commit({"later.md": "a later commit the settings are not pinned to\n"}, "later")
        (self.src / "rules/rules.yaml").write_text(f"catalogue:\n  path: {self.cat}   # host path\n")

    def commit(self, files, message):
        for rel, body in files.items():
            if body is None:
                (self.cat / rel).unlink()
            else:
                (self.cat / rel).write_text(body)
        git(self.cat, "add", "-A")
        git(self.cat, "commit", "-q", "-m", message)
        return git(self.cat, "rev-parse", "HEAD")

    def test_the_bundle_is_pinned_to_the_settings_commit_and_restores_without_a_remote(self):
        r, tgz = self.export("--with-catalogue")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        files = self.members(tgz)
        m = json.loads(files["manifest.json"])
        self.assertEqual(m["catalogue"]["sha"], self.pinned)
        self.assertNotEqual(self.pinned, self.ahead)
        self.assertIn("catalogue/catalogue.bundle", files)
        self.assertIn("scanning the catalogue bundle", r.stdout)
        dst = self.fresh_overlay()
        target = self.tmp / "colleague" / "dev-rules"
        target.parent.mkdir(parents=True, exist_ok=True)
        imp = lambda *a: self.run_sh("project-import.sh", str(tgz), "--repo-path", str(self.repo), "--no-rules",
                                     "--catalogue-path", str(target), *a, priv=dst)
        dry = imp("--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("would restore", dry.stdout)
        self.assertFalse(target.exists())
        done = imp()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(git(target, "rev-parse", "HEAD"), self.pinned)
        self.assertEqual(git(target, "remote"), "")
        self.assertEqual(git(target, "status", "--porcelain"), "")
        self.assertFalse((target / "later.md").exists())
        again = imp("--force")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("already has", again.stdout)

    def test_a_non_empty_foreign_directory_is_refused(self):
        r, tgz = self.export("--with-catalogue", "--no-rules")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(self.members(tgz)["manifest.json"])["catalogue"]["sha"], self.ahead)  # no settings: HEAD
        target = self.tmp / "busy"
        target.mkdir()
        (target / "mine.txt").write_text("keep\n")
        dst = self.fresh_overlay()
        r = self.run_sh("project-import.sh", str(tgz), "--repo-path", str(self.repo), "--no-rules", "--catalogue-path",
                        str(target), priv=dst)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["mine.txt"])

    def test_a_secret_anywhere_in_the_catalogue_history_refuses_the_export(self):
        self.commit({"leak.md": f"token {GH}\n"}, "oops")
        self.commit({"leak.md": None}, "remove the token")   # gone from the tree, still in the history
        r, tgz = self.export("--with-catalogue", "--no-rules")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertFalse(tgz.exists())
        self.assertNotIn(GH, r.stdout + r.stderr)
        self.commit({"note.md": f"{OWNER_TOKEN}\n"}, "value of secrets.env")
        r, tgz = self.export("--with-catalogue", "--no-rules", name="v.tgz")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assert_no_keys(r.stdout, r.stderr)


class ImportCatalogueScriptTest(TransferCase):
    """services/rules/import-catalogue.sh against instance B: rules.yaml comes from the private overlay."""

    def setUp(self):
        super().setUp()
        self.cat = Path(self.b.env.catalogue_dir)   # the instance reads this very checkout (its /catalogue)
        (self.src / "rules/rules.yaml").write_text(f"catalogue:\n  path: {self.cat}\n")
        # a decoy where the script used to look: it must not be read
        (self.core / "services/rules/rules.yaml").write_text("catalogue:\n  path: /nonexistent/decoy\n")

    def run_ic(self, **env):
        return self.run_sh("../services/rules/import-catalogue.sh", url=URL_B, **env)

    def versions(self):
        return [v["sha"] for v in self.b.client.get("/api/catalogue", headers=self.b.H).json()["versions"]]

    def test_it_reads_rules_yaml_from_the_overlay_and_imports_head(self):
        (self.cat / "extra.md").write_text("a new commit of the catalogue\n")
        git(self.cat, "add", "-A")
        git(self.cat, "commit", "-q", "-m", "extra")
        head = git(self.cat, "rev-parse", "HEAD")
        self.assertNotIn(head, self.versions())
        r = self.run_ic()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(head, self.versions())
        self.assertNotIn("decoy", r.stdout + r.stderr)
        self.assert_no_keys(r.stdout, r.stderr)

    def test_a_dirty_catalogue_or_a_missing_rules_yaml_is_refused(self):
        (self.cat / "uncommitted.md").write_text("x\n")
        self.addCleanup(lambda: (self.cat / "uncommitted.md").unlink(missing_ok=True))
        before = self.versions()
        r = self.run_ic()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("uncommitted.md", r.stderr)
        self.assertEqual(self.versions(), before)
        (self.src / "rules/rules.yaml").unlink()
        r = self.run_ic()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(str(self.src / "rules/rules.yaml"), r.stderr)


class ExampleOverlayTest(TransferCase):
    """A colleague's overlay copied from examples/private still holds the example project `demo`."""

    def setUp(self):
        super().setUp()
        r, self.tgz = self.export("--no-rules")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.target_repo = self.tmp / "colleague" / "sample"
        self.target_repo.mkdir(parents=True)
        git(self.target_repo, "init", "-q")
        self.dst = self.tmp / "examples-copy"
        shutil.copytree(self.core / "examples/private", self.dst)

    def imp(self, *args):
        return self.run_sh("project-import.sh", str(self.tgz), "--repo-path", str(self.target_repo), "--no-rules", *args,
                           priv=self.dst)

    def check(self):
        return self.run_sh("projects.sh", "check", priv=self.dst)

    def test_projects_check_fails_on_a_repo_path_that_is_not_a_checkout(self):
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("projects.demo.repo_path: /home/dev/src/demo-app does not exist on this host", r.stderr)
        self.assertIn("--drop-example", r.stderr)
        reg = self.dst / "codeintel-projects.yaml"
        plain = self.tmp / "no-git"
        plain.mkdir()
        reg.write_text(reg.read_text().replace("/home/dev/src/demo-app", str(plain)))
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is not a git checkout (no .git)", r.stderr)
        git(plain, "init", "-q")
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("demo:", r.stdout)

    def test_without_the_flag_the_example_is_named_and_kept(self):
        r = self.imp()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("example project demo (repo /home/dev/src/demo-app) is still in the registry", r.stdout)
        self.assertIn("demo", yaml.safe_load((self.dst / "codeintel-projects.yaml").read_text())["projects"])
        self.assertTrue((self.dst / "projects/demo/AGENTS.local.md").is_file())

    def test_drop_example_dry_run_shows_the_removal_and_writes_nothing(self):
        before = tree_digest(self.dst)
        r = self.imp("--drop-example", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(tree_digest(self.dst), before)
        self.assertIn("delete      projects/demo/AGENTS.local.md", r.stdout)
        self.assertIn("delete      rules/mappings/demo.yaml", r.stdout)
        self.assertIn("-  demo:", r.stdout)                           # the registry diff removes the entry
        self.assertIn("+++ b/worklog/projects.yaml", r.stdout)
        self.assertIn("-default: demo", r.stdout)

    def test_drop_example_removes_the_untouched_example_and_check_passes(self):
        r = self.imp("--drop-example")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        reg = yaml.safe_load((self.dst / "codeintel-projects.yaml").read_text())
        self.assertEqual(list(reg["projects"]), ["sample"])
        self.assertFalse((self.dst / "projects/demo").exists())
        self.assertFalse((self.dst / "rules/mappings/demo.yaml").exists())
        wl = yaml.safe_load((self.dst / "worklog/projects.yaml").read_text())
        self.assertNotIn("demo", wl["projects"])
        self.assertIn("notes", wl["projects"])                      # the other example work log stays
        self.assertNotIn("default", wl)
        self.assertIn("# worklog projects", (self.dst / "worklog/projects.yaml").read_text())   # comments kept
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_drop_example_removes_every_unchanged_example_file(self):
        ex = self.core / "examples/private"
        r = self.imp("--drop-example", "--take-shared")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for gone in ("semgrep/demo.yml", "semgrep-tests/tree/api/app/example.py", "guards/ts/known-violations-web.json",
                     "projects/demo/AGENTS.local.md", "rules/mappings/demo.yaml"):
            self.assertFalse((self.dst / gone).exists(), gone)
        # the example runtime-readers file no longer referenced: the project's own file takes its place, no rename
        self.assertFalse((self.dst / "graph/runtime-readers-sample.json").exists())
        self.assertEqual((self.dst / "graph/runtime-readers.json").read_text(), '{"version": 1, "rules": []}\n')
        reg = yaml.safe_load((self.dst / "codeintel-projects.yaml").read_text())
        self.assertEqual(reg["projects"]["sample"]["graph"]["runtime_readers"], "graph/runtime-readers.json")
        # example library lines that no remaining project lists are gone; the project's line is there
        libs = (self.dst / "docs/libraries.txt").read_text()
        self.assertNotIn("fastapi", libs)
        self.assertNotIn("pydantic", libs)
        self.assertIn("libone 1.2.3", libs)
        # nothing byte-identical to the example is left but the installation's own configuration
        keep = {"codeintel-projects.yaml", "rules/rules.yaml", "rules/runners/README.md", "docs/libraries.txt"}
        left = sorted(str(f.relative_to(ex)) for f in ex.rglob("*") if f.is_file()
                      and not str(f.relative_to(ex)).startswith("worklog/") and str(f.relative_to(ex)) not in keep
                      and (self.dst / f.relative_to(ex)).is_file()
                      and (self.dst / f.relative_to(ex)).read_bytes() == f.read_bytes())
        self.assertEqual(left, [])
        self.assertTrue((self.dst / "rules/runners/README.md").is_file())
        self.assertEqual(self.check().returncode, 0)

    def test_an_example_file_listed_by_a_remaining_project_stays(self):
        # the project itself lists the example library: its line stays
        reg = self.src / "codeintel-projects.yaml"
        reg.write_text(reg.read_text().replace("libraries: [libone@1.2.3]", "libraries: [libone@1.2.3, fastapi@0.162.0]"))
        libs = self.src / "docs/libraries.txt"
        libs.write_text(libs.read_text() + (self.core / "examples/private/docs/libraries.txt").read_text())
        r, tgz = self.export("--no-rules", name="with-fastapi.tgz")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.run_sh("project-import.sh", str(tgz), "--repo-path", str(self.target_repo), "--no-rules", "--drop-example",
                        priv=self.dst)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        text = (self.dst / "docs/libraries.txt").read_text()
        self.assertIn("fastapi", text)
        self.assertNotIn("pydantic", text)

    def test_take_shared_without_drop_example_warns_about_example_semgrep_rules(self):
        r = self.imp("--take-shared")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("WARNING: semgrep/demo.yml is an example Semgrep rule file", r.stdout)
        self.assertTrue((self.dst / "semgrep/demo.yml").is_file())
        quiet = self.imp("--drop-example", "--take-shared", "--force")
        self.assertNotIn("WARNING: semgrep/demo.yml", quiet.stdout)

    def test_a_changed_example_file_or_entry_is_left_alone(self):
        (self.dst / "projects/demo/AGENTS.local.md").write_text("my own notes\n")
        r = self.imp("--drop-example")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.dst / "projects/demo/AGENTS.local.md").read_text(), "my own notes\n")
        self.assertFalse((self.dst / "rules/mappings/demo.yaml").exists())
        self.assertNotIn("demo", yaml.safe_load((self.dst / "codeintel-projects.yaml").read_text())["projects"])
        # an example entry somebody edited is not an untouched example
        dst2 = self.tmp / "edited"
        shutil.copytree(self.core / "examples/private", dst2)
        reg = dst2 / "codeintel-projects.yaml"
        reg.write_text(reg.read_text().replace("branch: main", "branch: dev"))
        r = self.run_sh("project-import.sh", str(self.tgz), "--repo-path", str(self.target_repo), "--no-rules",
                        "--drop-example", priv=dst2)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("demo", yaml.safe_load(reg.read_text())["projects"])
        self.assertIn("was changed: left alone", r.stdout)


if __name__ == "__main__":
    unittest.main()
