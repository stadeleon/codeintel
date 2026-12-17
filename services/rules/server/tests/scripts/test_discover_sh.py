"""``services/rules/discover.sh`` (PLAN 2B, Task B9, DESIGN 15.10) against the REAL service (discovery and the structure step on a
tree with a planted clock call) and a ``docker`` double that plays Semgrep on the very directory the script mounts, so what the
script copies is what decides the findings. The real Semgrep image is exercised by ``semgrep-rules.sh`` (the rules and their
self-test); here the plumbing is on trial:

* it scans a copy of the COMMIT: an uncommitted change and a file under a secret pattern never reach a finding;
* the host part is sent with the ids of its runs (``PUT``) and the service shows both parts;
* a self-test that fails, or a scan of 0 files, is "not measured" (a tool error), never green;
* ``--with-guards`` on a checkout that is not at the commit runs no guard and says why;
* the working tree is the same before and after; the owner key never travels.
"""
import json
import os
import re
import shutil
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import uvicorn

import test_scripts
from guard_fakes import FAKE_RSYNC
from discovery_support import SAMPLE_FILES, DiscoEnv, commit_as
from support import OWNER_TOKEN, TOKEN, Env, TESTDATA
from test_scripts import ScriptCase

OVERLAY = Path("/overlay")
PORT = 18816
URL = f"http://127.0.0.1:{PORT}"
HERE = {}
AVA = "sample"
TREE = {"server/pyproject.toml": "[project]\nname='s'\n", "web/package.json": '{"name": "w"}\n',
        "server/contexts/live/public.py": "", "server/contexts/live/domain/a.py": "x = 1\n",
        "web/src/contexts/a/domain/clock.ts": "export const now = () => Date.now();\n",
        "web/deploy/contexts/a/domain/leak.ts": "export const leak = () => Date.now();\n"}
for _k, _v in SAMPLE_FILES.items():  # the files that make discovery propose the hexagonal approach (and so a layer table)
    TREE.setdefault(_k, _v)
for _i in range(10):
    TREE[f"server/contexts/live/domain/m{_i}.py"] = ""
    TREE[f"web/src/m{_i}.ts"] = ""

# a Semgrep that reads the directory the script mounts: it "scans" every file and reports Date.now (ARCH-006) and fetch( (ARCH-004)
# in files under a domain folder; the self-test call (--emacs) answers one finding per `ruleid:` annotation, unless FAKE_SGSELF=none
FAKE_DOCKER = r'''
printf '%s\n' "$*" >> "${FAKE_DOCKER_LOG:-/dev/null}"
[ "$1" = run ] || exit 0
case "$*" in
  *projects.py*) case "$*" in *" watch") printf 'sample\t%s\tdev\n' "$FAKE_REPO" ;; *) echo "server web" ;; esac; exit 0 ;;
esac
src=""; fixtures=""; rules=""; prev=""
for a in "$@"; do
  if [ "$prev" = "-v" ]; then case "$a" in *:/src:ro) src="${a%:/src:ro}";; *:/t:ro) fixtures="${a%:/t:ro}";; *:/rules:ro) rules="${a%:/rules:ro}";; esac; fi
  prev="$a"
done
case "$*" in
  *"--emacs"*) [ "${FAKE_SGSELF:-}" = none ] && exit 0
               for f in $(cd "$fixtures" && find . -type f | sed 's|^\./||'); do
                 awk -v F="$f" 'match($0,/(#|\/\/) *ruleid: *[a-z-]+/){s=substr($0,RSTART,RLENGTH); sub(/^(#|\/\/) *ruleid: */,"",s); print F ":" (NR+1) ":1:error(" s ")"}' "$fixtures/$f"
               done; exit 0 ;;
  *"--json"*) tmp="$(mktemp -d)"
              # the directories the rule files include (the copy the script made): the double scans only those, like Semgrep does
              dirs="$(grep -h "include:" "$rules"/*.yml | grep -Eo "\*\*/[^\"]+/\*\*" | sed "s#^[*][*]/##; s#/[*][*]\$##" | sort -u)"
              printf "INCLUDE %s\n" $dirs >> "${FAKE_DOCKER_LOG:-/dev/null}"
              (cd "$src" && find . -type f | sed "s|^\./||" | sort | while IFS= read -r f; do for d in $dirs; do case "/$f" in *"/$d/"*) echo "$f"; break ;; esac; done; done) > "$tmp/files"
              [ "${FAKE_SG_ZERO:-}" = 1 ] && : > "$tmp/files"
              : > "$tmp/hits"
              while IFS= read -r f; do
                case "$f" in *)
                  grep -n 'Date.now' "$src/$f" | while IFS=: read -r n rest; do printf '%s\t%s\tARCH-006\n' "$f" "$n"; done >> "$tmp/hits"
                  grep -n 'fetch(' "$src/$f" | while IFS=: read -r n rest; do printf '%s\t%s\tARCH-004\n' "$f" "$n"; done >> "$tmp/hits" ;;
                esac
              done < "$tmp/files"
              jq -n --rawfile files "$tmp/files" --rawfile hits "$tmp/hits" '
                {paths:{scanned:($files|split("\n")|map(select(length>0)))},
                 results:($hits|split("\n")|map(select(length>0)|split("\t")|{check_id:"rules.fake", path:.[0], start:{line:(.[1]|tonumber)},
                         extra:{message:"fake", metadata:{rule:.[2]}}}))}'
              exit 0 ;;
esac
exit 0
'''
RUNNER_STUB = "#!/bin/sh\necho \"$@\" > \"$RUNNER_MARK\"\nexit 0\n"  # the marker holds the arguments the runner got


PROXY_PORT = 18817
PROXY_URL = f"http://127.0.0.1:{PROXY_PORT}"
DISCOVERY_PATH = re.compile(r"^/api/projects/[^/]+/discoveries/\d+$")
PROXY_MODE = {}  # what the in-front proxy does to GET /discoveries/{id}: see ``Proxy.rewrite``


class Proxy(BaseHTTPRequestHandler):
    """A thin proxy in front of the REAL service. It forwards everything; only the answer of ``GET /discoveries/{id}`` is bent, to put
    the script in the situations a layered project, an old service or a slow structure step produce:

    * ``scopes``: ``None`` passes the real ones, ``"absent"`` removes them (a service older than the script), a dict replaces them;
    * ``structure_after``: the first N reads of the record answer ``structure: null`` (the step has not finished), then the real one;
    * ``polls``: how many reads of the record the proxy saw.
    """

    def log_message(self, *args):
        pass

    def rewrite(self, doc):
        PROXY_MODE["polls"] = PROXY_MODE.get("polls", 0) + 1
        if PROXY_MODE["polls"] <= PROXY_MODE.get("structure_after", 0):
            doc["structure"] = None
            return doc
        scopes = PROXY_MODE.get("scopes")
        detail = ((doc.get("structure") or {}).get("detail"))
        if detail is not None and scopes == "absent":
            detail.pop("scopes", None)
        elif detail is not None and isinstance(scopes, dict):
            detail["scopes"] = scopes
        return doc

    def forward(self):
        length = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() in ("x-codeintel-token", "content-type")}
        try:
            with urllib.request.urlopen(urllib.request.Request(URL + self.path, data=data, method=self.command, headers=headers), timeout=60) as r:
                status, body = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read()
        if self.command == "GET" and status == 200 and DISCOVERY_PATH.match(self.path):
            body = json.dumps(self.rewrite(json.loads(body))).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = forward


def setUpModule():
    os.environ["RULES_DISCOVERY_DIR"] = str(OVERLAY / "services/rules/discovery")  # the scripts image has no /discovery mount
    d = DiscoEnv(discovery={"structure": {"enabled": True, "bindings_file": str(OVERLAY / "services/rules/discovery/bindings.yaml"),
                                          "graph_url": "http://127.0.0.1:1/mcp", "graph_limit": 2000}})
    os.environ["RULES_GRAPH_URL"] = "http://127.0.0.1:1/mcp"  # no graph: the structure is counted from the imports alone
    first = commit_as(d.sample, TREE, "a@x.test", "tree")
    server = uvicorn.Server(uvicorn.Config(d.env.app(), host="127.0.0.1", port=PORT, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:  # a condition with a bound, not a pause
        try:
            urllib.request.urlopen(f"{URL}/healthz", timeout=1)
            break
        except OSError:
            time.sleep(0.05)
    else:
        raise RuntimeError("the instance did not come up")
    # the catalogue is imported on the instance that serves; the first discovery (commit `first`) is counted by the service itself
    req = urllib.request.Request(f"{URL}/api/catalogue/import", method="POST", headers={"X-Codeintel-Token": TOKEN, "Content-Type": "application/json"},
                                 data=json.dumps({"sha": d.env.catalogue_repo.head(), "dirty": False}).encode())
    urllib.request.urlopen(req, timeout=30).read()
    proxy = ThreadingHTTPServer(("127.0.0.1", PROXY_PORT), Proxy)
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    HERE.update(proxy=proxy)
    HERE.update(disco=d, server=server, thread=thread, first=first)
    req = urllib.request.Request(f"{URL}/api/projects/{AVA}/discoveries", method="POST", headers={"X-Codeintel-Token": TOKEN},
                                 data=b"{}")
    urllib.request.urlopen(req, timeout=60).read()


def tearDownModule():
    HERE["proxy"].shutdown()
    HERE["proxy"].server_close()
    HERE["server"].should_exit = True
    HERE["thread"].join(10)
    HERE["disco"].close()
    os.environ.pop("RULES_GRAPH_URL", None)
    os.environ.pop("RULES_DISCOVERY_DIR", None)


def api(path, method="GET", body=None):
    req = urllib.request.Request(URL + path, method=method, headers={"X-Codeintel-Token": TOKEN, "Content-Type": "application/json"},
                                 data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


class DiscoverShCase(ScriptCase):
    def setUp(self):
        d = HERE["disco"]
        fake = SimpleNamespace(repo=d.sample, client=None, H=Env.H, env=d.env)
        saved = dict(test_scripts.HERE)
        test_scripts.HERE.update(world=fake)
        self.addCleanup(lambda: (test_scripts.HERE.clear(), test_scripts.HERE.update(saved)))
        super().setUp()
        self.repo = d.sample
        self.repo.checkout("dev")
        for name in ("codeintel.mk", "secret-excludes.txt"):
            shutil.copy(OVERLAY / name, self.ov / name)
        # the private overlay of the test: the registry (answered by the docker double) and the project runner
        self.priv = self.tmp / "priv"
        (self.priv / "rules/runners").mkdir(parents=True)
        (self.priv / "codeintel-projects.yaml").write_text("version: 1\n")
        shutil.copytree(OVERLAY / "services/rules/discovery", self.ov / "services/rules/discovery", dirs_exist_ok=True)
        self.docker_log = self.tmp / "docker.log"
        self.marker = self.tmp / "runner-ran"
        self.shim_script("docker", FAKE_DOCKER)
        self.shim_script("rsync", FAKE_RSYNC)
        shutil.copy(OVERLAY / "services/rules/discover.sh", self.ov / "services/rules/discover.sh")
        runner = self.priv / "rules/runners" / f"{AVA}.sh"
        runner.write_text(RUNNER_STUB)
        runner.chmod(0o755)

    def discover(self, *args, **env):
        base = {"RULES_URL": URL, "FAKE_REPO": str(self.repo.path), "FAKE_DOCKER_LOG": str(self.docker_log), "RUNNER_MARK": str(self.marker),
                "CODEINTEL_PRIVATE_DIR": str(self.priv)}
        base.update(env)
        return self.run_script(["bash", str(self.ov / "services/rules/discover.sh"), "--project", AVA, *args], **base)

    def latest(self, suite=None):
        runs = api(f"/api/projects/{AVA}/runs")["runs"]
        return [r for r in runs if suite is None or r["suite"] == suite]

    def run_findings(self, run):
        return api(f"/api/projects/{AVA}/runs/{run['id']}")["findings"]

    def ok(self, r):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class ScansTheCommitTest(DiscoverShCase):
    def test_a_clean_run_finds_the_clock_call_of_the_commit_and_sends_the_host_part(self):
        before = len(self.latest("discovery-semgrep"))
        r = self.discover()
        self.ok(r)
        run = self.latest("discovery-semgrep")[0]
        self.assertEqual(len(self.latest("discovery-semgrep")), before + 1)
        self.assertEqual((run["status"], run["format"], run["commit"]), ("ok", "canonical-json", self.repo.head()))
        found = [(f["rule_id"], f["path"], f["line"]) for f in self.run_findings(run)]
        self.assertEqual(found, [("ARCH-006", "web/src/contexts/a/domain/clock.ts", 1)])
        discovery = api(f"/api/projects/{AVA}/discoveries")["discoveries"][0]
        host = api(f"/api/projects/{AVA}/discoveries/{discovery['id']}")["structure"]["host"]
        self.assertEqual((host["status"], host["runs"], host["tools"]), ("ok", [run["id"]], {"semgrep": "1.183.0"}))

    def test_every_rule_file_counts_as_a_check_even_when_it_found_nothing(self):
        self.discover()
        run = self.latest("discovery-semgrep")[0]
        self.assertEqual(run["tests_total"], 2)  # ARCH-004 and ARCH-006: the ids of the rule files

    def test_an_uncommitted_change_and_an_untracked_file_do_not_reach_a_finding(self):
        clock = self.repo.path / "web/src/contexts/a/domain/clock.ts"
        original = clock.read_text()
        clock.write_text(original + "export const call = () => fetch('/x');\n")  # tracked, modified, not committed
        (self.repo.path / "web/src/contexts/a/domain/wt.ts").write_text("export const t = Date.now();\n")  # untracked
        self.addCleanup(lambda: (clock.write_text(original), (self.repo.path / "web/src/contexts/a/domain/wt.ts").unlink()))
        self.ok(self.discover())
        found = [(f["rule_id"], f["path"]) for f in self.run_findings(self.latest("discovery-semgrep")[0])]
        self.assertEqual(found, [("ARCH-006", "web/src/contexts/a/domain/clock.ts")])

    def test_a_file_under_a_secret_pattern_is_not_in_the_copy_and_so_not_in_the_findings(self):
        self.ok(self.discover())
        paths = {f["path"] for f in self.run_findings(self.latest("discovery-semgrep")[0])}
        self.assertNotIn("web/deploy/contexts/a/domain/leak.ts", paths)
        copies = list((self.ov / ".cache/copies").glob("discovery-*"))
        self.assertTrue(copies)
        for copy in copies:
            self.assertFalse(list(copy.rglob("leak.ts")), "a file of deploy/ is never copied")

    def test_the_working_tree_is_the_same_before_and_after(self):
        marker = self.repo.path / "scratch.txt"
        marker.write_text("untracked\n")
        self.addCleanup(marker.unlink)
        before = test_scripts.support.git(self.repo.path, "status", "--porcelain")
        r = self.discover()
        self.ok(r)
        self.assertEqual(test_scripts.support.git(self.repo.path, "status", "--porcelain"), before)
        self.assertNotIn("УВАГА", r.stderr)

    def test_the_owner_key_never_travels_and_the_agent_key_is_in_no_argv(self):
        self.ok(self.discover())
        for line in self.env_log.read_text().splitlines():
            self.assertTrue(line.endswith(" 0"), line)  # curl: no process had the owner key in its environment
        for line in self.hdr_log.read_text().splitlines():
            self.assertEqual(line.split()[1], "0", line)  # no header file carried `Authorization: Bearer <owner key>`
        self.assertNotIn(OWNER_TOKEN, self.curl_log.read_text())
        self.assertNotIn(TOKEN, self.curl_log.read_text())

    def test_the_run_is_for_the_commit_of_the_discovery_and_not_dirty(self):
        self.ok(self.discover())
        run = self.latest("discovery-semgrep")[0]
        self.assertFalse(run["dirty"])
        self.assertEqual(run["branch"], "dev")


class NotMeasuredTest(DiscoverShCase):
    def test_a_scan_of_zero_files_is_a_tool_error_and_the_host_part_says_error(self):
        r = self.discover(FAKE_SG_ZERO="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не зміряно", r.stdout + r.stderr)
        run = self.latest("discovery-semgrep")[0]
        self.assertEqual(run["status"], "error")
        discovery = api(f"/api/projects/{AVA}/discoveries")["discoveries"][0]
        self.assertEqual(api(f"/api/projects/{AVA}/discoveries/{discovery['id']}")["structure"]["host"]["status"], "error")

    def test_a_selftest_that_fails_means_the_rules_are_not_measured_and_nothing_is_scanned(self):
        r = self.discover(FAKE_SGSELF="none")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("самоперевірка", r.stdout + r.stderr)
        self.assertEqual(self.latest("discovery-semgrep")[0]["status"], "error")
        self.assertNotIn("--json", self.docker_log.read_text(), "the real scan must not run after a failed self-test")


class ScopeOfTheRulesTest(DiscoverShCase):
    """The Semgrep evaluators scan the directories of the project's DOMAIN layer (``scope_layer`` of the binding, names from the approach and
    ``layer_aliases``), which the service gives as ``structure.detail.scopes``. The proxy bends only that answer; the tree, the scan and the PUT
    are real. ``models`` is Demo's name of the layer (alias of ``domain`` in the layered approach)."""

    def setUp(self):
        super().setUp()
        PROXY_MODE.clear()
        self.addCleanup(PROXY_MODE.clear)

    def scoped(self, *args, scopes="pass", **env):
        PROXY_MODE["scopes"] = None if scopes == "pass" else scopes
        env.setdefault("RULES_STRUCTURE_WAIT_S", "0")  # the structure step of a recorded discovery is ready; the wait has its own tests
        return self.discover(*args, RULES_URL=PROXY_URL, **env)

    def models_commit(self, name):
        commit_as(self.repo, {f"web/src/models/{name}.ts": "export const t = Date.now();\n"}, "a@x.test", f"a models directory ({name})")

    def host(self):
        did = api(f"/api/projects/{AVA}/discoveries")["discoveries"][0]["id"]
        return api(f"/api/projects/{AVA}/discoveries/{did}")["structure"]["host"]

    def semgrep_runs(self):
        return len(self.latest("discovery-semgrep"))

    def test_the_service_gives_the_domain_directories_of_the_approach(self):
        self.ok(self.discover())
        did = api(f"/api/projects/{AVA}/discoveries")["discoveries"][0]["id"]
        scopes = api(f"/api/projects/{AVA}/discoveries/{did}")["structure"]["detail"]["scopes"]
        self.assertEqual(scopes, {"ARCH-004": ["domain"], "ARCH-006": ["domain"]})

    def test_a_layered_project_scans_only_its_models_directory_and_the_copy_of_the_rules_includes_it(self):
        self.models_commit("one")
        r = self.scoped(scopes={"ARCH-004": ["models"], "ARCH-006": ["models"]})
        self.ok(r)
        self.assertIn("INCLUDE models\n", self.docker_log.read_text(), "the rules copy of the script includes **/models/** and nothing else")
        found = {(f["rule_id"], f["path"]) for f in self.run_findings(self.latest("discovery-semgrep")[0])}
        self.assertIn(("ARCH-006", "web/src/models/one.ts"), found)
        self.assertTrue(all("/models/" in path for _, path in found), found)  # the domain/ clock call is out of the scope

    def test_the_default_scope_of_the_files_is_not_touched_when_the_service_names_domain(self):
        self.ok(self.discover())
        self.assertIn("INCLUDE domain\n", self.docker_log.read_text())

    def test_directories_of_the_scope_that_the_commit_does_not_have_are_not_applicable_and_not_an_error(self):
        before = self.semgrep_runs()
        r = self.scoped(scopes={"ARCH-004": ["nowhere"], "ARCH-006": ["nowhere"]})
        self.ok(r)
        self.assertIn("не застосовно", r.stdout + r.stderr)
        self.assertEqual(self.semgrep_runs(), before, "no run: there is nothing to measure")
        self.assertNotIn("--json", self.docker_log.read_text(), "no scan of a tree with no directory in scope")
        host = self.host()
        self.assertEqual((host["status"], host["runs"]), ("ok", []))

    def test_a_directory_in_scope_with_no_file_scanned_is_not_measured_and_red(self):
        self.models_commit("two")
        r = self.scoped(scopes={"ARCH-004": ["models"], "ARCH-006": ["models"]}, FAKE_SG_ZERO="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не зміряно", r.stdout + r.stderr)
        self.assertEqual(self.latest("discovery-semgrep")[0]["status"], "error")
        self.assertEqual(self.host()["status"], "error")

    def test_a_service_that_gives_no_scopes_is_not_measured_not_scanned_by_the_default(self):
        before = self.semgrep_runs()
        r = self.scoped(scopes="absent", RULES_STRUCTURE_WAIT_S="0")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не зміряно", r.stdout + r.stderr)
        self.assertEqual(self.semgrep_runs(), before + 1)
        self.assertEqual(self.latest("discovery-semgrep")[0]["status"], "error")
        self.assertNotIn("--json", self.docker_log.read_text())
        self.assertEqual(self.host()["status"], "error")

    # ---- the status of the host part: what the steps say together ---------------------------------------------------
    def failing_runner(self):
        runner = self.priv / "rules/runners" / f"{AVA}.sh"
        runner.write_text("#!/bin/sh\necho \"$@\" > \"$RUNNER_MARK\"\nexit 1\n")

    def test_guards_ok_and_semgrep_not_measured_is_partial(self):
        r = self.scoped("--with-guards", FAKE_SG_ZERO="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.host()["status"], "partial")

    def test_guards_failed_and_semgrep_measured_is_partial(self):
        self.failing_runner()
        r = self.scoped("--with-guards")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.host()["status"], "partial")

    def test_guards_failed_and_semgrep_not_measured_is_error(self):
        self.failing_runner()
        self.scoped("--with-guards", FAKE_SG_ZERO="1")
        self.assertEqual(self.host()["status"], "error")

    def test_guards_failed_and_semgrep_not_applicable_is_error_nothing_was_measured(self):
        self.failing_runner()
        self.scoped("--with-guards", scopes={"ARCH-004": ["nowhere"], "ARCH-006": ["nowhere"]})
        self.assertEqual(self.host()["status"], "error")

    def test_guards_ok_and_semgrep_not_applicable_is_ok(self):
        r = self.scoped("--with-guards", scopes={"ARCH-004": ["nowhere"], "ARCH-006": ["nowhere"]})
        self.ok(r)
        self.assertEqual(self.host()["status"], "ok")

    # ---- the bounded wait for the structure step (it runs after the discovery is recorded) ---------------------------------
    # The script polls every 2 s (its own pause, bounded by RULES_STRUCTURE_WAIT_S), so these cost one or two real polls.
    def test_the_script_waits_for_the_structure_step_and_goes_on_when_it_appears(self):
        PROXY_MODE["structure_after"] = 1
        r = self.scoped(RULES_STRUCTURE_WAIT_S="20")
        self.ok(r)
        self.assertIn("очікую", r.stdout + r.stderr)
        self.assertEqual(PROXY_MODE["polls"], 2, "one read with no structure, one with it")
        self.assertEqual(self.latest("discovery-semgrep")[0]["status"], "ok")
        self.assertEqual(self.host()["status"], "ok")

    def test_a_structure_step_that_never_appears_is_not_measured_with_a_reason_and_the_wait_ends(self):
        PROXY_MODE["structure_after"] = 10 ** 6
        started = time.monotonic()
        r = self.scoped(RULES_STRUCTURE_WAIT_S="2")
        elapsed = time.monotonic() - started
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не завершився", r.stdout + r.stderr)
        self.assertIn("RULES_STRUCTURE_WAIT_S", r.stdout + r.stderr)
        self.assertEqual(PROXY_MODE["polls"], 2, "the bound is two seconds: a read at 0 s and one at 2 s")
        self.assertLess(elapsed, 60, "the wait is bounded")
        self.assertNotIn("--json", self.docker_log.read_text())
        self.assertEqual(self.latest("discovery-semgrep")[0]["status"], "error")
        self.assertEqual(self.host()["status"], "error")

    def test_a_wait_of_zero_reads_the_record_once(self):
        PROXY_MODE["structure_after"] = 10 ** 6
        r = self.scoped(RULES_STRUCTURE_WAIT_S="0")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(PROXY_MODE["polls"], 1)
        self.assertNotIn("очікую", r.stdout + r.stderr)

    def test_the_rules_that_apply_are_scanned_and_the_ones_that_do_not_are_said_not_applicable(self):
        self.models_commit("three")
        r = self.scoped(scopes={"ARCH-004": ["nowhere"], "ARCH-006": ["models"]})
        self.ok(r)
        self.assertIn("ARCH-004", r.stdout + r.stderr)
        self.assertIn("не застосовно", r.stdout + r.stderr)
        run = self.latest("discovery-semgrep")[0]
        self.assertEqual(run["tests_total"], 1, "only the rule that has a directory in scope is a check that ran")


class TreeOptionTest(DiscoverShCase):
    """``--tree <dir>``: the guards measure a work tree of the SAME repository (checked by the common git dir), never another one."""

    def worktree(self, name, at=None):
        path = self.tmp / name
        test_scripts.support.git(self.repo.path, "worktree", "add", "-q", "-b", f"wt-{name}", str(path), at or "HEAD")
        self.addCleanup(lambda: test_scripts.support.git(self.repo.path, "worktree", "remove", "--force", str(path)))
        return path

    def test_a_work_tree_of_the_same_repository_is_accepted_and_the_runner_gets_it(self):
        wt = self.worktree("same")
        before = test_scripts.support.git(wt, "status", "--porcelain")
        r = self.discover("--with-guards", "--tree", str(wt))
        self.ok(r)
        self.assertEqual(self.marker.read_text().split(), ["--tree", str(wt), "--commit", self.repo.head(), "--branch", "dev", "--dirty", "false"])
        self.assertEqual(test_scripts.support.git(wt, "status", "--porcelain"), before)
        self.assertNotIn("УВАГА", r.stderr)

    def test_a_work_tree_on_its_own_branch_files_the_runs_under_the_registry_branch_and_the_commit(self):
        wt = self.worktree("own")  # branch wt-own, not the branch of the registry
        self.ok(self.discover("--with-guards", "--tree", str(wt)))
        args = self.marker.read_text().split()
        self.assertEqual(args[args.index("--branch") + 1], "dev")
        self.assertEqual(args[args.index("--commit") + 1], self.repo.head())

    def test_a_detached_work_tree_at_the_head_runs_the_guards_under_the_registry_branch_and_the_commit(self):
        path = self.tmp / "detached"
        test_scripts.support.git(self.repo.path, "worktree", "add", "-q", "--detach", str(path), "HEAD")
        self.addCleanup(lambda: test_scripts.support.git(self.repo.path, "worktree", "remove", "--force", str(path)))
        self.ok(self.discover("--with-guards", "--tree", str(path)))
        args = self.marker.read_text().split()
        self.assertEqual((args[args.index("--branch") + 1], args[args.index("--commit") + 1]), ("dev", self.repo.head()))

    def test_a_dirty_tree_is_refused_with_the_files_before_any_request(self):
        wt = self.worktree("dirty")
        (wt / "web/src/contexts/a/domain/clock.ts").write_text("export const edited = 1;\n")
        before, discoveries = len(self.latest()), len(api(f"/api/projects/{AVA}/discoveries")["discoveries"])
        r = self.discover("--with-guards", "--tree", str(wt))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("clock.ts", r.stdout + r.stderr)
        self.assertFalse(self.marker.exists(), "uncommitted code must not be measured as the commit")
        self.assertEqual((len(self.latest()), len(api(f"/api/projects/{AVA}/discoveries")["discoveries"])), (before, discoveries))

    def test_the_scan_still_reads_the_commit_of_the_branch_of_the_registry_not_the_tree(self):
        wt = self.worktree("same2")
        (wt / "web/src/contexts/a/domain/wt_only.ts").write_text("export const t = Date.now();\n")  # untracked in the work tree
        self.ok(self.discover("--tree", str(wt)))
        paths = {f["path"] for f in self.run_findings(self.latest("discovery-semgrep")[0])}
        self.assertNotIn("web/src/contexts/a/domain/wt_only.ts", paths)

    def test_a_work_tree_whose_head_is_not_the_commit_runs_no_guard_and_names_the_tree(self):
        old = HERE["first"]
        wt = self.worktree("old", at=old)
        commit_as(self.repo, {"server/contexts/live/domain/z.py": "z = 1\n"}, "a.test", "newer head")
        r = self.discover("--with-guards", "--tree", str(wt))
        self.assertFalse(self.marker.exists())
        self.assertIn("пропущено", r.stdout + r.stderr)
        self.assertIn(str(wt), r.stdout + r.stderr)

    def test_a_tree_of_another_repository_is_refused_before_anything_is_sent(self):
        other = self.tmp / "foreign"
        test_scripts.support.git(self.tmp, "init", "-q", str(other))
        before = len(self.latest("discovery-semgrep"))
        r = self.discover("--with-guards", "--tree", str(other))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не з того сховища", r.stdout + r.stderr)
        self.assertFalse(self.marker.exists())
        self.assertEqual(len(self.latest("discovery-semgrep")), before)

    def test_a_directory_that_is_not_a_git_tree_and_a_missing_value_are_refused(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        r = self.discover("--tree", str(plain))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не є деревом git", r.stdout + r.stderr)
        self.assertNotEqual(self.discover("--tree").returncode, 0)


class GuardsTest(DiscoverShCase):
    def test_with_guards_on_a_checkout_that_is_not_at_the_commit_runs_no_guard_and_says_why(self):
        old = HERE["first"]
        new = commit_as(self.repo, {"server/contexts/live/domain/n.py": "y = 2\n"}, "a@x.test", "second")
        self.assertNotEqual(old, new)
        r = self.discover("--commit", old, "--with-guards")
        self.assertFalse(self.marker.exists(), "the runner of the project must not run")
        self.assertIn("пропущено", r.stdout + r.stderr)
        self.assertIn(self.repo.head()[:7], r.stdout + r.stderr)

    def test_with_guards_at_the_commit_runs_the_runner_of_the_project(self):
        self.repo.checkout("dev")
        self.discover("--with-guards")
        self.assertTrue(self.marker.exists(), "HEAD is the commit: the runner is called")
        self.assertEqual(self.marker.read_text().split(), ["--tree", str(self.repo.path), "--commit", self.repo.head(), "--branch", "dev", "--dirty", "false"])

    def test_a_commit_that_was_never_a_head_and_has_no_discovery_is_refused_with_an_explanation(self):
        old = commit_as(self.repo, {"server/contexts/live/domain/p.py": "z = 3\n"}, "a@x.test", "skipped")
        commit_as(self.repo, {"server/contexts/live/domain/q.py": "z = 4\n"}, "a@x.test", "head")
        before = len(self.latest("discovery-semgrep"))
        r = self.discover("--commit", old)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не було discovery", r.stdout + r.stderr)
        self.assertEqual(len(self.latest("discovery-semgrep")), before)

    def test_an_unknown_project_and_a_missing_project_flag_are_refused(self):
        r = self.run_script(["bash", str(self.ov / "services/rules/discover.sh")], RULES_URL=URL)
        self.assertNotEqual(r.returncode, 0)
        r = self.run_script(["bash", str(self.ov / "services/rules/discover.sh"), "--project", "ghost"], RULES_URL=URL, FAKE_REPO=str(self.repo.path),
                            FAKE_DOCKER_LOG=str(self.docker_log))
        self.assertNotEqual(r.returncode, 0)
        r = self.run_script(["bash", str(self.ov / "services/rules/discover.sh"), "--nonsense"], RULES_URL=URL)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
