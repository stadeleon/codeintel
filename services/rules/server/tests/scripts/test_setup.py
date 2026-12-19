"""<core>/setup.sh: one command from a fresh clone to a working installation.

No docker and no network: shims stand in for docker (answers from files, logs every call), curl (200 with the token
header, 403 without) and bin/mcp-call.sh (answers from files). install.sh, up.sh and the seed scripts are logging stubs;
down.sh and uninstall.sh are stubs that must never run. The real bin/lib.sh and bin/projects.sh are used.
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

DOCKER = r'''#!/usr/bin/env bash
S="__STATE__"
echo "docker $*" >> "$S/docker.log"
case "$1" in
  info) exit 0 ;;
  compose)
    if [ "$2" = version ]; then cat "$S/compose-version" 2>/dev/null || echo 5.5.0; exit 0; fi
    exit 0 ;;
  network)
    if [ "$2" = inspect ]; then grep -qx "$3" "$S/networks" 2>/dev/null; exit $?; fi
    exit 0 ;;
  ps)
    case "$*" in
      *"name=^dev-proxy\$"*) [ -f "$S/proxy-running" ] && echo cafe0000 ; exit 0 ;;
      *label=com.docker.compose.project=*) last="${@: -1}"; p="${last##*project=}"; grep -qx "$p" "$S/legacy" 2>/dev/null && echo 0123 ; exit 0 ;;
    esac; exit 0 ;;
  inspect)
    case "$*" in *Health*) echo healthy ;; *Running*) echo true ;; esac; exit 0 ;;
  run)
    case "$*" in *"git clone"*) dst="${@: -1}"; mkdir -p "$dst"; cp -R "$S/overlay-src/." "$dst/" ;; esac; exit 0 ;;
esac
exit 0
'''

CURL = r'''#!/usr/bin/env bash
# MCP probes: 200 with the token header file, 403 without. Portal probes (no header file): its /healthz 200, a browser
# (Accept: text/html) 302 to the login; with $S/portal-down both answer 502 (the portal is not running).
S="__STATE__"
hdr=""; prev=""; html=""; url=""
for a in "$@"; do
  [ "$prev" = -H ] && case "$a" in @*) hdr="${a#@}" ;; "Accept: text/html"*) html=1 ;; esac
  case "$a" in http*) url="$a" ;; esac
  prev="$a"
done
echo "curl ${url}${html:+ html}" >> "$S/curl.log"
if [ -z "$hdr" ] && { [ -n "$html" ] || [ "${url%/healthz}" != "$url" ]; }; then
  if [ -f "$S/portal-down" ]; then printf 502; elif [ -n "$html" ]; then printf 302; else printf 200; fi; exit 0
fi
if [ -n "$hdr" ] && grep -q '^X-Codeintel-Token: .' "$hdr"; then printf 200; else printf 403; fi
'''

MCP_CALL = r'''#!/usr/bin/env bash
S="__STATE__"
echo "mcp $1 $3" >> "$S/mcp.log"
case "$1" in
  graph) p="$(printf '%s' "$3" | sed -n 's/.*"project":"\([^"]*\)".*/\1/p')"
         if grep -qx "$p" "$S/graph-absent" 2>/dev/null; then echo '{"error":"no graph built yet for project"}'
         else echo '{"result":{"content":[{"text":"{\"sha\": \"abc\"}"}]}}'; fi ;;
  docs) cat "$S/docs-libs" 2>/dev/null || echo '{"result":{"content":[{"text":"No libraries indexed yet"}]}}' ;;
  rules) cat "$S/rules-cat" 2>/dev/null || echo '{"result":{"content":[{"text":"{\"versions\": [], \"latest\": null}"}]}}' ;;
esac
'''


class Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.core = self.tmp / "core"
        self.state = self.tmp / "state"
        self.state.mkdir()
        shutil.copytree(OVERLAY / "bin", self.core / "bin")
        shutil.copy(OVERLAY / "setup.sh", self.core / "setup.sh")
        shutil.copytree(OVERLAY / "examples/dev-proxy", self.core / "examples/dev-proxy")
        (self.core / "services/graph/server").mkdir(parents=True)
        shutil.copy(OVERLAY / "services/graph/server/projects.py", self.core / "services/graph/server/projects.py")
        self.log = self.state / "ran.log"
        for rel, name in (("install.sh", "install"), ("up.sh", "up"), ("services/graph/reindex.sh", "reindex"),
                          ("services/docs/index.sh", "docs-index"), ("services/rules/import-catalogue.sh", "catalogue"),
                          ("uninstall.sh", "DANGER-uninstall"), ("services/docs/down.sh", "DANGER-down"),
                          ("services/graph/down.sh", "DANGER-down"), ("services/rules/down.sh", "DANGER-down")):
            self.script(self.core / rel, f'#!/usr/bin/env bash\necho "{name} $*" >> {self.log}\n')
        # the private overlay (also the source of a clone)
        self.repo = self.tmp / "src" / "alpha"
        (self.repo / ".git").mkdir(parents=True)
        (self.tmp / "src" / "beta" / ".git").mkdir(parents=True)
        self.catalogue = self.tmp / "dev-rules"
        self.catalogue.mkdir()
        src = self.state / "overlay-src"
        self.make_overlay(src)
        self.priv = self.core / "private"
        # dev-proxy directory of the installation
        self.proxy_dir = self.tmp / "dev-proxy"
        (self.proxy_dir / "sites").mkdir(parents=True)
        (self.proxy_dir / "compose.yaml").write_text("services: {}\n")
        shim = self.tmp / "shim"
        shim.mkdir()
        for name, body in (("docker", DOCKER), ("curl", CURL)):
            self.script(shim / name, body.replace("__STATE__", str(self.state)))
        self.mcp = self.tmp / "mcp-call.sh"
        self.script(self.mcp, MCP_CALL.replace("__STATE__", str(self.state)))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {"PATH": f"{shim}:/usr/local/bin:/usr/bin:/bin", "HOME": str(self.home), "SHELL": "/bin/zsh",
                    "CODEINTEL_PYRUN": "python", "PYTHONDONTWRITEBYTECODE": "1",
                    "CODEINTEL_MCP_CALL": str(self.mcp), "CODEINTEL_DEV_PROXY_DIR": str(self.proxy_dir),
                    "CODEINTEL_HEALTH_WAIT": "2"}

    def make_overlay(self, d: Path):
        (d / "rules").mkdir(parents=True)
        (d / "worklog").mkdir()
        (d / "codeintel-projects.yaml").write_text(
            "version: 1\nprojects:\n"
            f"  alpha:\n    repo_path: {self.repo}\n    branch: dev\n    graph:\n      services:\n        - {{name: api, indexer: scip-python}}\n"
            f"  beta:\n    repo_path: {self.tmp}/src/beta\n    branch: main\n    graph:\n      services:\n        - {{name: app, indexer: scip-go}}\n")
        (d / "rules/rules.yaml").write_text(f"catalogue:\n  path: {self.catalogue}\n")
        (d / "worklog/projects.yaml").write_text("projects:\n  alpha:\n    jira:\n      secrets: jira.env\n")

    def script(self, p: Path, body: str):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def fresh_overlay(self):
        shutil.copytree(self.state / "overlay-src", self.priv)

    def setup(self, *args, env=None):
        return subprocess.run(["bash", str(self.core / "setup.sh"), *args], capture_output=True, text=True,
                              env=dict(self.env, **(env or {})), timeout=180)

    def ran(self):
        return [l.strip() for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def docker(self):
        p = self.state / "docker.log"
        return p.read_text().splitlines() if p.exists() else []

    def secrets(self):
        p = self.core / "secrets.env"
        return dict(re.findall(r"^([A-Z_0-9]+)=(.*)$", p.read_text(), re.M)) if p.exists() else {}

    def assert_safe(self, r):
        self.assertFalse([l for l in self.ran() if l.startswith("DANGER")], self.ran())
        for line in self.docker():
            self.assertNotRegex(line, r"\b(rm|down|prune|stop|kill|restart)\b|volume (rm|create)", line)
        for v in self.secrets().values():
            if len(v) >= 8:
                self.assertNotIn(v, r.stdout + r.stderr)

    # ------------------------------------------------------------------------------------------------------------
    def test_dry_run_changes_nothing(self):
        self.fresh_overlay()
        r = self.setup("--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("would: network codeintel-net", r.stdout)
        self.assertIn("would: services: one compose project codeintel", r.stdout)
        self.assertIn("dry run: nothing was changed", r.stdout)
        self.assertEqual(self.ran(), [])
        self.assertFalse((self.core / "secrets.env").exists())
        self.assertFalse([l for l in self.docker() if "network create" in l or l.startswith("docker compose --project")])
        self.assertFalse((self.home / ".zshenv").exists())

    def test_public_only_without_an_overlay(self):
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PUBLIC-ONLY", r.stdout)
        self.assertIn("cp -R", r.stdout)
        s = self.secrets()
        self.assertRegex(s.get("CODEINTEL_PROXY_TOKEN", ""), r"^[0-9a-f]{48}$")
        self.assertRegex(s.get("CODEINTEL_OWNER_TOKEN", ""), r"^[0-9a-f]{48}$")
        self.assertEqual(stat.S_IMODE((self.core / "secrets.env").stat().st_mode), 0o600)
        self.assertIn("docker network create --label codeintel=1 codeintel-net", self.docker())
        self.assertIn(f"docker compose --project-directory {self.proxy_dir} up -d", self.docker())
        self.assertEqual(self.ran(), [])          # no services, no seeds, no links
        self.assert_safe(r)

    def test_fresh_install_seeds_only_what_is_absent(self):
        self.fresh_overlay()
        (self.state / "graph-absent").write_text("alpha\n")
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["install images", "up", "install proxy", "reindex --project alpha", "docs-index",
                                      "catalogue"])
        self.assertIn("graph of beta exists", r.stdout)
        self.assertIn("200 with the token, 403 without", r.stdout)
        self.assertIn("jira.env", r.stdout)                       # where the Jira credentials go, no value asked for
        self.assertIn("export CODEINTEL_DIR=", r.stdout)           # the line is offered, the file is not touched
        self.assertFalse((self.home / ".zshenv").exists())
        self.assert_safe(r)

    def test_second_run_keeps_tokens_and_seeds_nothing(self):
        self.fresh_overlay()
        (self.state / "networks").write_text("codeintel-net\n")
        (self.state / "proxy-running").write_text("")
        # a long answer, as the real one is: `grep -q` stops reading early and the writer gets SIGPIPE — under pipefail a
        # piped check would then read "absent" (found on the live installation 18.12.2026: it planned a docs reindex)
        (self.state / "docs-libs").write_text('{"result":{"content":[{"text":"Indexed libraries:\\n\\n- fastapi\\n"}]}}\n'
                                              + "filler line of a long answer\n" * 50000)
        (self.state / "rules-cat").write_text('{"result":{"content":[{"text":"{\\"latest\\": 2}"}]}}\n')
        first = self.setup()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        tokens = self.secrets()
        self.log.unlink()
        again = self.setup()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(self.secrets(), tokens)
        self.assertEqual(self.ran(), ["install images", "up", "install proxy"])   # idempotent steps only, no seed
        self.assertFalse([l for l in self.docker() if "network create" in l or "--project-directory" in l])
        self.assert_safe(again)

    def test_a_silent_service_is_not_seeded(self):
        self.fresh_overlay()
        (self.state / "docs-libs").write_text("")          # no JSON-RPC answer: the state is unknown
        r = self.setup()
        self.assertEqual(r.returncode, 1)
        self.assertIn("docs did not answer", r.stderr)
        self.assertNotIn("docs-index", self.ran())
        self.assertIn("catalogue", self.ran())              # the other services are still checked

    def test_opt_in_steps(self):
        self.fresh_overlay()
        r = self.setup("--links", "--watcher", "--mcp")
        self.assertEqual(r.returncode, 1)                          # --mcp without MCP_PROJECTS is refused
        self.assertIn("MCP_PROJECTS", r.stderr)
        self.assertIn("install links", self.ran())
        self.assertNotIn("install mcp", self.ran())
        self.log.unlink()
        r = self.setup("--mcp", env={"MCP_PROJECTS": str(self.repo)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("install mcp", self.ran())
        self.assertNotIn("install links", self.ran())
        self.assertNotIn("install watcher", self.ran())

    def test_shell_env_is_written_only_when_asked_and_once(self):
        self.fresh_overlay()
        for _ in range(2):
            r = self.setup("--write-shell-env")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        text = (self.home / ".zshenv").read_text()
        self.assertEqual(text.count(f"export CODEINTEL_DIR={self.core}"), 1)

    def test_no_dev_proxy_directory(self):
        self.fresh_overlay()
        shutil.rmtree(self.proxy_dir)
        r = self.setup()
        self.assertEqual(r.returncode, 1)
        self.assertIn("--create-dev-proxy", r.stderr)
        self.assertEqual(self.ran(), [])                           # stops before the services
        r = self.setup("--create-dev-proxy")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.proxy_dir / "compose.yaml").exists())
        self.assertIn(f"docker compose --project-directory {self.proxy_dir} up -d", self.docker())

    def test_old_per_service_projects_are_left_alone(self):
        self.fresh_overlay()
        (self.state / "legacy").write_text("codeintel-graph\n")
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("up", self.ran())
        self.assertIn("old per-service projects", r.stdout)
        self.assert_safe(r)

    def test_private_overlay_from_a_repository(self):
        r = self.setup("--private-repo", str(self.state / "overlay-src"), "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self.priv.exists())
        r = self.setup("--private-repo", str(self.state / "overlay-src"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.priv / "codeintel-projects.yaml").exists())
        self.assertIn("up", self.ran())

    def test_portal_password_is_generated_once_and_only_its_place_is_named(self):
        self.fresh_overlay()
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        pw = self.secrets().get("CODEINTEL_PORTAL_PASSWORD", "")
        self.assertRegex(pw, r"^[A-Za-z0-9]{24}$")
        self.assertEqual(stat.S_IMODE((self.core / "secrets.env").stat().st_mode), 0o600)
        self.assertNotIn(pw, r.stdout + r.stderr)
        self.assertIn("CODEINTEL_PORTAL_PASSWORD", r.stdout)
        self.assertIn(str(self.core / "secrets.env"), r.stdout)              # WHERE it is
        self.assertIn("portal answers; a browser without login is sent to the login", r.stdout)
        again = self.setup()
        self.assertEqual(self.secrets().get("CODEINTEL_PORTAL_PASSWORD"), pw)   # kept, not regenerated
        self.assertIn("secrets.env has the portal password", again.stdout)
        self.assert_safe(again)

    def test_a_password_the_owner_chose_is_kept(self):
        self.fresh_overlay()
        (self.core / "secrets.env").write_text("CODEINTEL_PORTAL_PASSWORD=Mine-Chosen_1234\n")
        (self.core / "secrets.env").chmod(0o600)
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.secrets()["CODEINTEL_PORTAL_PASSWORD"], "Mine-Chosen_1234")
        self.assertNotIn("Mine-Chosen_1234", r.stdout + r.stderr)

    def test_portal_down_fails_the_self_check(self):
        self.fresh_overlay()
        (self.state / "portal-down").write_text("")
        r = self.setup()
        self.assertEqual(r.returncode, 1)
        self.assertIn("codeintel.localhost: /healthz 502", r.stderr)
        self.assertIn("200 with the token, 403 without", r.stdout)        # the MCP endpoints are still checked

    def test_dry_run_generates_no_password(self):
        self.fresh_overlay()
        r = self.setup("--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("would: portal password generated into", r.stdout)
        self.assertFalse((self.core / "secrets.env").exists())

    FILTERED = ("{\n\tlog default {\n\t\toutput stderr\n\t\tformat filter {\n\t\t\twrap json\n"
                "\t\t\trequest>headers>X-Codeintel-Token delete\n\t\t}\n\t}\n}\nimport /etc/caddy/sites/*.caddy\n")

    def test_proxy_with_the_log_filter_gets_no_warning(self):
        self.fresh_overlay()
        (self.proxy_dir / "Caddyfile").write_text(self.FILTERED)
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("dev-proxy log filter: present", r.stdout)
        self.assertNotIn("WARNING: dev-proxy", r.stdout + r.stderr)

    def test_proxy_without_the_log_filter_is_warned_and_left_alone(self):
        self.fresh_overlay()
        plain = "import /etc/caddy/sites/*.caddy\n"
        commented = "{\n\t# request>headers>X-Codeintel-Token delete\n}\nimport /etc/caddy/sites/*.caddy\n"
        for body in (plain, commented):
            with self.subTest(caddyfile=body[:12]):
                (self.proxy_dir / "Caddyfile").write_text(body)
                r = self.setup()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)      # a warning, never a failure
                out = r.stdout + r.stderr
                self.assertIn("WARNING: dev-proxy", out)
                self.assertIn(str(self.proxy_dir / "Caddyfile"), out)
                self.assertIn("request>headers>X-Codeintel-Token delete", out)   # the exact block to add
                self.assertIn("log default {", out)
                self.assertIn("in place", out)                                # single-file bind mount note
                self.assertIn("warning  dev-proxy", r.stdout)                 # listed in the summary
                self.assertEqual((self.proxy_dir / "Caddyfile").read_text(), body)   # never edited
                self.assertFalse([l for l in self.docker() if "reload" in l or "caddy" in l and "exec" in l])

    def test_proxy_caddyfile_absent_is_said_not_guessed(self):
        self.fresh_overlay()
        r = self.setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("dev-proxy log filter: not checked", r.stdout)
        self.assertNotIn("WARNING: dev-proxy", r.stdout + r.stderr)

    def test_old_compose_is_refused(self):
        (self.state / "compose-version").write_text("2.17.3\n")
        r = self.setup()
        self.assertEqual(r.returncode, 1)
        self.assertIn("2.20", r.stderr)


if __name__ == "__main__":
    unittest.main()
