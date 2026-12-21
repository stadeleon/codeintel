"""<core>/up.sh: the whole of codeintel as ONE compose project, and the guards between it and the old per-service projects.

No docker: a shim logs every docker call and answers `ps`, `volume inspect` from files. The service scripts called by
up.sh are stubs that log whether they ran in generate-only mode; the real graph/docs up.sh are checked separately for
the generate-only exit and the guard that refuses a second project with the same container names.
"""
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY = Path("/overlay")
FIXED = ("codeintel-docs-data", "codeintel-docs-config", "codeintel-docs-src", "codeintel-graph-db",
         "codeintel-serena-data", "codeintel-serena-gate", "codeintel-worklog-data", "codeintel-rules-data")


class RootUp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.core = self.tmp / "core"
        shutil.copytree(OVERLAY / "bin", self.core / "bin")
        for f in ("up.sh", "compose.yaml"):
            shutil.copy(OVERLAY / f, self.core / f)
        shutil.copytree(OVERLAY / "compose", self.core / "compose")
        (self.core / "services/docs").mkdir(parents=True)   # up.sh reads the docs image from it (store migration)
        shutil.copy(OVERLAY / "services/docs/compose.yaml", self.core / "services/docs/compose.yaml")
        (self.core / "services/graph/server").mkdir(parents=True)
        shutil.copy(OVERLAY / "services/graph/server/projects.py", self.core / "services/graph/server/projects.py")
        self.log = self.tmp / "ran.log"
        self.dlog = self.tmp / "docker.log"
        for s in ("graph", "worklog", "rules"):
            self.script(f"services/{s}/up.sh",
                        f'#!/usr/bin/env bash\necho "{s} gen=${{CODEINTEL_GENERATE_ONLY:-}}" >> {self.log}\n'
                        f'[ ! -f {self.tmp}/fail-{s} ] || {{ echo "{s}: cannot prepare" >&2; exit 1; }}\n')
        self.script("services/serena/seed-projects.sh", f'#!/bin/sh\necho "seed $*" >> {self.log}\n')
        self.priv = self.tmp / "priv"
        repo = self.tmp / "src" / "sample"
        (repo / ".git").mkdir(parents=True)
        self.priv.mkdir()
        (self.priv / "codeintel-projects.yaml").write_text(
            "version: 1\nprojects:\n  sample:\n    title: Sample\n"
            f"    repo_path: {repo}\n    branch: dev\n    graph:\n      services:\n        - {{name: api, indexer: scip-python}}\n")
        (self.core / "secrets.env").write_text("CONTEXT7_API_KEY=\n")
        self.legacy = self.tmp / "legacy.txt"       # compose projects that have containers
        self.volumes = self.tmp / "volumes.txt"     # volumes that exist
        shim = self.tmp / "shim"
        shim.mkdir()
        (shim / "docker").write_text(
            f'#!/bin/sh\necho "docker $*" >> {self.dlog}\n'
            f'case "$1 $2" in\n'
            f'  "ps -aq") p="${{4#label=com.docker.compose.project=}}"; '
            f'[ -f {self.legacy} ] && grep -qx "$p" {self.legacy} && echo 0123456789ab; exit 0 ;;\n'
            f'  "volume inspect") [ -f {self.volumes} ] && grep -qx "$3" {self.volumes}; exit $? ;;\n'
            f'esac\nexit 0\n')
        (shim / "docker").chmod(0o755)
        self.env = {"PATH": f"{shim}:/usr/local/bin:/usr/bin:/bin", "HOME": str(self.tmp),
                    "CODEINTEL_PRIVATE_DIR": str(self.priv), "CODEINTEL_PYRUN": "python", "PYTHONDONTWRITEBYTECODE": "1"}

    def script(self, rel, body):
        p = self.core / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def up(self, *args, env=None):
        return subprocess.run(["bash", str(self.core / "up.sh"), *args], capture_output=True, text=True,
                              env=env or self.env, timeout=120)

    def ran(self):
        return [l for l in self.log.read_text().split("\n") if l] if self.log.exists() else []

    def docker(self):
        return self.dlog.read_text().splitlines() if self.dlog.exists() else []

    def assert_never_destructive(self):
        for line in self.docker():
            self.assertNotRegex(line, r"volume (rm|prune)|\bdown\b|--volumes|-v\b|--remove-orphans|system prune", line)

    def test_refuses_next_to_the_old_per_service_projects(self):
        self.legacy.write_text("codeintel-serena\n")
        r = self.up()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("codeintel-serena", r.stderr)
        self.assertEqual(self.ran(), [])
        self.assertFalse([l for l in self.docker() if " compose " in l])

    def test_generate_only_writes_the_files_and_starts_nothing(self):
        self.legacy.write_text("codeintel-serena\n")   # allowed next to the old projects: it starts nothing
        r = self.up("--generate-only")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["graph gen=1", "worklog gen=1", "rules gen=1"])
        env = dict(l.split("=", 1) for l in (self.core / ".cache/compose.env").read_text().splitlines())
        self.assertEqual(env["CODEINTEL_PRIVATE_DIR"], str(self.priv))
        self.assertEqual(env["CODEINTEL_DIR"], str(self.core))
        self.assertEqual(env["WORKLOG_PROJECTS_FILE"], f"{self.priv}/worklog/projects.yaml")
        roots = (self.core / ".cache/serena-compose.roots.external.json").read_text()
        self.assertIn('"external": true', roots)
        self.assertFalse([l for l in self.docker() if " compose " in l or "volume create" in l])
        self.assertNotIn("CODEINTEL_PROXY_TOKEN", (self.core / ".cache/compose.env").read_text())   # paths only, no secrets

    def test_full_run_creates_only_missing_volumes_and_starts_one_project(self):
        self.volumes.write_text("\n".join(v for v in FIXED if v != "codeintel-docs-src") + "\n")
        r = self.up()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = self.docker()
        created = sorted(re.sub(r".* ", "", l) for l in d if "volume create" in l)
        mirror = re.findall(r'"name": "([^"]+)"', (self.core / ".cache/serena-compose.roots.external.json").read_text())
        self.assertEqual(created, sorted(["codeintel-docs-src", *mirror]))
        self.assertIn(f"docker compose -f {self.core}/compose.yaml up -d --build", d)
        self.assertIn(f"docker compose -f {self.core}/compose.yaml up -d --no-deps --force-recreate codeintel-rules codeintel-worklog", d)
        self.assertEqual(self.ran()[-1], "seed --force")
        self.assert_never_destructive()

    def test_docs_store_is_migrated_before_the_read_only_server_starts(self):
        # Grounded Docs 3.7.0+ in --read-only mode refuses a store with pending migrations (it never applies them):
        # up.sh stops the old server, applies them once with the image of compose (not read-only, no network), then starts
        self.volumes.write_text("\n".join(FIXED) + "\n")
        r = self.up("docs")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = [l.rstrip() for l in self.docker()]
        image = re.search(r"image: (ghcr.io/arabold/docs-mcp-server:\S+)",
                          (self.core / "services/docs/compose.yaml").read_text()).group(1)
        mig = [i for i, l in enumerate(d) if l.startswith("docker run --rm") and "source=codeintel-docs-data" in l]
        self.assertEqual(len(mig), 1, d)
        line = d[mig[0]]
        self.assertIn(image, line)
        self.assertIn("--network none", line)
        self.assertTrue(line.endswith(" list"), line)   # a read of the store that opens it writable: migrations run
        self.assertNotIn("--read-only", line)
        stop = d.index("docker stop codeintel-docs")
        up = d.index(f"docker compose -f {self.core}/compose.yaml up -d --build docs")
        self.assertLess(stop, mig[0])
        self.assertLess(mig[0], up)
        self.assert_never_destructive()

    def test_no_store_migration_when_docs_is_not_started(self):
        self.volumes.write_text("\n".join(FIXED) + "\n")
        self.assertEqual(self.up("rules").returncode, 0)
        self.assertFalse([l for l in self.docker() if "source=codeintel-docs-data" in l or "stop codeintel-docs" in l])

    def test_upgrade_creates_the_sync_gate_volume(self):
        # an install from before the sync gate: only the gate's socket volume (and the mirrors) are created
        self.volumes.write_text("\n".join(v for v in FIXED if v != "codeintel-serena-gate") + "\n")
        r = self.up("serena")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        created = sorted(re.sub(r".* ", "", l) for l in self.docker() if "volume create" in l)
        mirror = re.findall(r'"name": "([^"]+)"', (self.core / ".cache/serena-compose.roots.external.json").read_text())
        self.assertEqual(created, sorted(["codeintel-serena-gate", *mirror]))
        self.assert_never_destructive()

    def test_named_service_starts_only_that_service(self):
        self.volumes.write_text("\n".join(FIXED) + "\n")
        r = self.up("rules")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = self.docker()
        self.assertIn(f"docker compose -f {self.core}/compose.yaml up -d --build codeintel-rules", [l.rstrip() for l in d])
        self.assertIn(f"docker compose -f {self.core}/compose.yaml up -d --no-deps --force-recreate codeintel-rules", d)
        self.assertNotIn("seed --force", self.ran())
        self.assertNotEqual(self.up("nope").returncode, 0)

    def test_serena_sync_alone(self):
        # the mirror sync is rebuilt and recreated on its own: Serena and its caddy keep running, no seeding
        self.volumes.write_text("\n".join(FIXED) + "\n")
        r = self.up("serena-sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = [l.rstrip() for l in self.docker()]
        self.assertIn(f"docker compose -f {self.core}/compose.yaml up -d --build codeintel-serena-sync", d)
        self.assertFalse([l for l in d if " up " in l and ("codeintel-serena " in l + " " or "serena-caddy" in l)], d)
        self.assertFalse([l for l in d if "--force-recreate" in l], d)
        self.assertNotIn("seed --force", self.ran())
        self.assert_never_destructive()

    def test_portal_by_name_and_its_inputs(self):
        self.volumes.write_text("\n".join(FIXED) + "\n")
        r = self.up("portal")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = [l.rstrip() for l in self.docker()]
        self.assertIn(f"docker compose -f {self.core}/compose.yaml up -d --build codeintel-portal", d)
        self.assertFalse([l for l in d if "--force-recreate" in l], d)          # no other service is recreated
        env = dict(l.split("=", 1) for l in (self.core / ".cache/compose.env").read_text().splitlines() if "=" in l)
        self.assertEqual(env["CODEINTEL_PROJECTS_FILE"], f"{self.priv}/codeintel-projects.yaml")
        secrets = (self.core / "secrets.env").read_text()
        pw = re.search(r"^CODEINTEL_PORTAL_PASSWORD=([A-Za-z0-9]{24})$", secrets, re.M)
        self.assertIsNotNone(pw, "the portal password is generated before compose needs it")
        self.assertNotIn(pw.group(1), r.stdout + r.stderr)
        self.assertNotIn("CODEINTEL_PORTAL_PASSWORD", (self.core / ".cache/compose.env").read_text())
        self.assert_never_destructive()

    def test_registry_path_follows_codeintel_projects(self):
        r = self.up("--generate-only", env=dict(self.env, CODEINTEL_PROJECTS=str(self.tmp / "elsewhere.yaml")))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"CODEINTEL_PROJECTS_FILE={self.tmp}/elsewhere.yaml", (self.core / ".cache/compose.env").read_text())

    def test_rules_that_cannot_be_prepared_do_not_stop_the_others(self):
        self.volumes.write_text("\n".join(FIXED) + "\n")
        (self.tmp / "fail-rules").write_text("")
        r = self.up()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ups = [l for l in self.docker() if " compose " in l and " up " in l]
        self.assertTrue(ups and all("codeintel-rules" not in l for l in ups), ups)
        self.assertIn("codeintel-worklog", ups[0])
        self.assertIn("codeintel-portal", ups[0])       # the portal does not depend on rules
        self.assertTrue((self.core / "services/rules/compose.override.yaml").exists())
        self.assertNotEqual(self.up("rules").returncode, 0)   # asked for by name: a failure


class ServiceScriptsNextToTheSingleProject(unittest.TestCase):
    """The real graph and docs up.sh: generate-only stops before `compose up`; the guard refuses a second project."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.core = self.tmp / "core"
        shutil.copytree(OVERLAY / "bin", self.core / "bin")
        for s in ("graph", "docs"):
            (self.core / f"services/{s}").mkdir(parents=True)
            shutil.copy(OVERLAY / f"services/{s}/up.sh", self.core / f"services/{s}/up.sh")
            shutil.copy(OVERLAY / f"services/{s}/compose.yaml", self.core / f"services/{s}/compose.yaml")
        (self.core / "services/graph/server").mkdir()
        shutil.copy(OVERLAY / "services/graph/server/projects.py", self.core / "services/graph/server/projects.py")
        priv = self.tmp / "priv"
        repo = self.tmp / "src" / "sample"
        (repo / ".git").mkdir(parents=True)
        priv.mkdir()
        (priv / "codeintel-projects.yaml").write_text(
            "version: 1\nprojects:\n  sample:\n    title: Sample\n"
            f"    repo_path: {repo}\n    branch: dev\n    graph:\n      services:\n        - {{name: api, indexer: scip-python}}\n")
        self.single = self.tmp / "single"   # exists: the single project `codeintel` has containers
        self.dlog = self.tmp / "docker.log"
        shim = self.tmp / "shim"
        shim.mkdir()
        (shim / "docker").write_text(
            f'#!/bin/sh\necho "docker $*" >> {self.dlog}\n'
            f'if [ "$1 $2" = "ps -aq" ] && [ "$4" = label=com.docker.compose.project=codeintel ] && [ -f {self.single} ]; '
            f'then echo 0123456789ab; fi\nexit 0\n')
        (shim / "docker").chmod(0o755)
        self.env = {"PATH": f"{shim}:/usr/local/bin:/usr/bin:/bin", "HOME": str(self.tmp),
                    "CODEINTEL_PRIVATE_DIR": str(priv), "CODEINTEL_PYRUN": "python", "PYTHONDONTWRITEBYTECODE": "1"}

    def run_(self, rel, **extra):
        return subprocess.run(["sh", str(self.core / rel)], capture_output=True, text=True,
                              env=dict(self.env, **extra), timeout=120)

    def ups(self):
        return [l for l in (self.dlog.read_text().splitlines() if self.dlog.exists() else []) if " up -d" in l]

    def test_graph_generate_only_writes_the_override_and_does_not_start(self):
        r = self.run_("services/graph/up.sh", CODEINTEL_GENERATE_ONLY="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.core / ".cache/graph-compose.projects.json").exists())
        self.assertEqual(self.ups(), [])
        r = self.run_("services/graph/up.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.ups()), 1)

    def test_guard_refuses_a_second_project_but_not_generation(self):
        self.single.write_text("")
        for rel in ("services/graph/up.sh", "services/docs/up.sh"):
            with self.subTest(script=rel):
                r = self.run_(rel)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("single compose project codeintel is active", r.stderr)
        self.assertEqual(self.ups(), [])
        r = self.run_("services/graph/up.sh", CODEINTEL_GENERATE_ONLY="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
