"""The host scripts against a real service instance (run through ``run.sh``: needs bash, git, curl, jq; no network).

* ``bin/rules-report.sh``: the meta is built with jq and sent with ``--form-string``, so a branch with ``"`` or ``;`` survives;
  the agent key is only in a header file, never in argv; the owner key never travels with a report; ``--tool-error``.
* ``bin/open-page.sh``: never prints a key; with ``--owner`` the owner key goes only in a header file (mode 600, removed afterwards) to
  ``/api/owner-ticket`` and the browser opens ``/login#ticket=`` (one-time ticket in the URL fragment): the key is in no URL, no argv, no output.
* project runners (``$CODEINTEL_PRIVATE_DIR/rules/runners/<project>.sh``) are project-specific: their tests live in the private
  overlay next to them.
The scripts are copied to a throw-away overlay with its own ``secrets.env`` holding made-up keys.
"""
import http.client
import itertools
import json
import os
import shutil
import re
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

import uvicorn
import yaml

import support
from support import OWNER_TOKEN, TESTDATA, TOKEN, Env
from world import World

OVERLAY = Path("/overlay")
PORT = 18814
URL = f"http://127.0.0.1:{PORT}"
HERE = {}


def setUpModule():
    mapping = yaml.safe_load((TESTDATA / "mappings" / "sample.yaml").read_text(encoding="utf-8"))
    w = World(mapping=mapping)
    repo = w.repo
    repo.commit({"compose.yml": "services: {}\n", "scripts/check.sh": "#!/bin/bash\ncat \"$FAKE_LOG\"\nexit \"$FAKE_RC\"\n",
                 ".claude/hooks/test-guards.sh": "#!/bin/bash\ncat \"$FAKE_LOG\"\nexit \"$FAKE_RC\"\n"}, "tree of the fake project")
    server = uvicorn.Server(uvicorn.Config(w.env.app(), host="127.0.0.1", port=PORT, log_level="warning"))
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
    HERE.update(world=w, server=server, thread=thread)


def tearDownModule():
    HERE["server"].should_exit = True
    HERE["thread"].join(10)
    HERE["world"].close()


class ScriptCase(unittest.TestCase):
    def setUp(self):
        self.w = HERE["world"]
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ov = self.tmp / "ov"
        (self.ov / "services/rules").mkdir(parents=True)
        shutil.copytree(OVERLAY / "bin", self.ov / "bin")
        self.write_secrets(owner=True)
        self.shim = self.tmp / "shim"
        self.shim.mkdir()
        self.curl_log = self.tmp / "curl.log"
        self.open_log = self.tmp / "open.log"
        self.hdr_log = self.tmp / "hdr.log"
        self.env_log = self.tmp / "env.log"
        # The shims are test doubles.  Both log argv and ``<name> <n>``: n = the number of lines of the process ENVIRONMENT that
        # contain the owner key (a460b5c: the scripts keep it a shell variable, so it must not be inherited).  The curl shim also
        # logs, for every `@file` header file, the mode, the number of `Authorization: Bearer <key>` lines and the path (never the
        # key); then it runs the real curl.  The key is baked into the shim text: the process env is exactly what is on trial.
        probe = f"env | grep -c -F -- '{OWNER_TOKEN}'"
        self.shim_script("curl", f'printf "%s\\n" "$@" >> {self.curl_log}\n'
                                 f'echo "curl $({probe})" >> {self.env_log}\n'
                                 'for a in "$@"; do case "$a" in @*) f="${a#@}"; '
                                 f'echo "$(stat -c %a "$f") $(grep -c "^Authorization: Bearer {OWNER_TOKEN}\\$" "$f") $f" >> {self.hdr_log};; esac; done\n'
                                 'exec /usr/bin/curl "$@"')
        self.shim_script("open", f'printf "%s\\n" "$@" >> {self.open_log}\n'
                                 f'echo "open $({probe})" >> {self.env_log}')
        self.repo = self.w.repo
        self.repo.checkout("dev")

    def write_secrets(self, owner):
        lines = [f"CODEINTEL_PROXY_TOKEN={TOKEN}"] + ([f"CODEINTEL_OWNER_TOKEN={OWNER_TOKEN}"] if owner else [])
        (self.ov / "secrets.env").write_text("\n".join(lines) + "\n")
        os.chmod(self.ov / "secrets.env", 0o600)

    def shim_script(self, name, body):
        p = self.shim / name
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def run_script(self, args, **env):
        e = {"PATH": f"{self.shim}:/usr/local/bin:/usr/bin:/bin", "HOME": str(self.tmp), "CODEINTEL_DIR": str(self.ov),
             "RULES_URL": URL, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}
        e.update(env)
        return subprocess.run(args, capture_output=True, text=True, env=e, cwd=str(self.repo.path), timeout=120)

    def report(self, *args, **env):
        return self.run_script(["bash", str(self.ov / "bin/rules-report.sh"), *args], **env)

    def runs(self):
        return self.w.client.get("/api/projects/sample/runs", headers=self.w.H).json()["runs"]

    def junit_file(self, name="report.xml", test="probe A"):
        p = self.tmp / name
        p.write_bytes(__import__("world").junit([("m", test, "pass"), ("m", "stable ok", "pass"), ("m", "double base", "pass"),
                                                 ("m", "outside base", "pass"), ("m", "human base", "pass")]))
        return p


class ReportScriptTest(ScriptCase):
    def test_a_branch_with_a_quote_and_a_semicolon_survives_into_the_run(self):
        branch = 'feat/"q";x'
        self.repo.checkout_new_branch(branch)
        self.repo.commit({"x.txt": "1\n"}, "on the odd branch")
        r = self.report("sample", "web-architecture", str(self.junit_file()), "--format", "junit")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        newest = self.runs()[0]
        self.assertEqual((newest["branch"], newest["suite"]), (branch, "web-architecture"))
        self.repo.checkout("dev")

    def test_other_awkward_branch_names_survive_too(self):
        for branch in ("feat/it's-fine", "feat/a$HOME`b`", "feat/ü-ж-日本"):
            with self.subTest(branch=branch):
                made = subprocess.run(["git", "-C", str(self.repo.path), "check-ref-format", "--branch", branch], capture_output=True)
                if made.returncode != 0:
                    self.skipTest(f"git does not allow {branch!r} as a branch name")
                self.repo.checkout_new_branch(branch)
                self.repo.commit({"y.txt": branch}, "c")
                r = self.report("sample", "web-architecture", str(self.junit_file()))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.runs()[0]["branch"], branch)
                self.repo.checkout("dev")

    def test_a_tool_error_without_a_report_makes_an_error_run_with_the_code(self):
        r = self.report("sample", "web-architecture", "-", "--tool-error", "3", "--format", "junit")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        newest = self.runs()[0]
        self.assertEqual(newest["status"], "error")
        self.assertIn("3", newest["reason"])

    def test_commit_branch_and_dirty_can_be_given_explicitly(self):
        older = self.repo.head()
        self.repo.commit({"z.txt": "later\n"}, "moves HEAD on")
        r = self.report("sample", "web-architecture", str(self.junit_file()), "--commit", older, "--branch", "dev", "--dirty", "true")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        newest = self.runs()[0]
        self.assertEqual((newest["commit"], newest["branch"], newest["dirty"]), (older, "dev", True))

    def test_commit_branch_and_dirty_are_all_or_nothing(self):
        head = self.repo.head()
        full = {"--commit": head, "--branch": "dev", "--dirty": "false"}
        for n in (1, 2):
            for combo in itertools.combinations(full, n):
                with self.subTest(given=combo):
                    before, curl_before = len(self.runs()), self.curl_log.read_text() if self.curl_log.exists() else ""
                    args = [x for opt in combo for x in (opt, full[opt])]
                    r = self.report("sample", "web-architecture", str(self.junit_file()), *args)
                    self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertIn("--commit, --branch", r.stdout + r.stderr)
                    self.assertEqual(len(self.runs()), before, "nothing was reported")
                    self.assertEqual(self.curl_log.read_text() if self.curl_log.exists() else "", curl_before, "curl was not even started")

    def test_all_three_together_and_none_at_all_are_accepted(self):
        head = self.repo.head()
        self.assertEqual(self.report("sample", "web-architecture", str(self.junit_file()), "--commit", head, "--branch", "dev", "--dirty", "false").returncode, 0)
        self.assertEqual(self.report("sample", "web-architecture", str(self.junit_file())).returncode, 0)

    def test_the_tool_error_form_obeys_the_same_rule(self):
        r = self.report("sample", "web-architecture", "-", "--tool-error", "2", "--commit", self.repo.head())
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--commit, --branch", r.stdout + r.stderr)

    def test_the_agent_key_is_in_a_header_file_never_in_argv_and_the_owner_key_never_travels(self):
        r = self.report("sample", "web-architecture", str(self.junit_file()))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = self.curl_log.read_text()
        self.assertNotIn(TOKEN, log)
        self.assertNotIn(OWNER_TOKEN, log)
        self.assertIn("--form-string", log, "the meta is sent as a plain form string (no `;type=` parsing)")
        self.assertIn("X-Codeintel-Token", Path(self.ov / "bin/rules-report.sh").read_text())
        for out in (r.stdout, r.stderr):
            self.assertNotIn(TOKEN, out)
            self.assertNotIn(OWNER_TOKEN, out)

    def test_the_owner_key_in_the_environment_is_dropped_before_curl(self):
        r = self.report("sample", "web-architecture", str(self.junit_file()), CODEINTEL_OWNER_TOKEN=OWNER_TOKEN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(OWNER_TOKEN, self.curl_log.read_text())

    def test_a_missing_report_file_is_refused_before_anything_is_sent(self):
        before = len(self.runs())
        r = self.report("sample", "web-architecture", str(self.tmp / "nope.xml"))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(self.runs()), before)

    def test_a_rejected_report_is_a_failure_with_the_http_code(self):
        r = self.report("ghost-project", "web-architecture", str(self.junit_file()))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("404", r.stdout + r.stderr)


class OpenPageTest(ScriptCase):
    def open(self, *args, **env):
        return self.run_script(["bash", str(self.ov / "bin/open-page.sh"), *args], **env)

    def test_the_link_with_the_agent_key_is_passed_to_the_browser_and_never_printed(self):
        r = self.open("rules")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        args = self.open_log.read_text()
        self.assertIn(f"/login?token={TOKEN}", args)
        self.assertNotIn(OWNER_TOKEN, args)
        for out in (r.stdout, r.stderr):
            self.assertNotIn(TOKEN, out)
            self.assertNotIn(OWNER_TOKEN, out)

    def tickets_opened(self):
        return re.findall(r"/login#ticket=([A-Za-z0-9_-]+)", self.open_log.read_text())

    def follow(self, ticket):
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
        body = json.dumps({"ticket": ticket})
        conn.request("POST", "/api/owner-login", body=body, headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        r.read()
        out = (r.status, r.getheader("set-cookie"))
        conn.close()
        return out

    def test_owner_asks_for_a_ticket_and_opens_the_ticket_link_never_the_key(self):
        r = self.open("rules", "--owner")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        args = self.open_log.read_text()
        self.assertEqual(len(self.tickets_opened()), 1, args)
        self.assertNotIn(OWNER_TOKEN, args, "the browser is started with a link that holds a ticket, not the key")
        self.assertNotIn(TOKEN, args)
        self.assertNotIn("owner=", args)
        self.assertNotIn("token=", args)

    def test_the_owner_key_is_in_no_argv_no_url_no_output_only_in_a_header_file(self):
        r = self.open("rules", "--owner")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        curl = self.curl_log.read_text()
        for place, text in (("curl argv", curl), ("open argv", self.open_log.read_text()), ("stdout", r.stdout), ("stderr", r.stderr)):
            with self.subTest(place=place):
                self.assertNotIn(OWNER_TOKEN, text)
                self.assertNotIn(TOKEN, text)
        lines = curl.splitlines()
        self.assertIn("/api/owner-ticket", curl)
        self.assertEqual(lines[lines.index("-X") + 1], "POST")
        header_arg = lines[lines.index("-H") + 1]
        self.assertTrue(header_arg.startswith("@/"), f"the header comes from a file, not from argv: {header_arg!r}")
        self.assertNotIn("?", [x for x in lines if "owner-ticket" in x][0], "no query string on the ticket request")

    def test_the_header_file_is_private_holds_the_key_once_and_is_gone_afterwards(self):
        tmpdir = self.tmp / "t"
        tmpdir.mkdir()
        r = self.open("rules", "--owner", TMPDIR=str(tmpdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        mode, hits, path = self.hdr_log.read_text().split()
        self.assertEqual(mode, "600")
        self.assertEqual(hits, "1", "exactly one `Authorization: Bearer <key>` line (not a custom header: Caddy redacts only Authorization in its log)")
        self.assertTrue(path.startswith(str(tmpdir)), path)
        self.assertEqual(list(tmpdir.iterdir()), [], "neither the header file nor the answer file is left behind")

    def test_the_ticket_in_the_opened_link_logs_in_once_with_a_session_id_that_is_not_the_key(self):
        self.assertEqual(self.open("rules", "--owner").returncode, 0)
        (ticket,) = self.tickets_opened()
        status, cookie = self.follow(ticket)
        self.assertEqual(status, 200)
        self.assertIn(f"{support.OWNER_COOKIE}=", cookie)
        self.assertNotIn(OWNER_TOKEN, cookie)
        self.assertEqual(self.follow(ticket)[0], 403, "a ticket is single use: the browser's link cannot be replayed")

    def test_a_wrong_owner_key_in_the_overlay_secrets_fails_loudly_opens_nothing_and_leaks_nothing(self):
        wrong = "not-the-key-of-this-service"
        (self.ov / "secrets.env").write_text(f"CODEINTEL_PROXY_TOKEN={TOKEN}\nCODEINTEL_OWNER_TOKEN={wrong}\n")
        tmpdir = self.tmp / "t"
        tmpdir.mkdir()
        r = self.open("rules", "--owner", TMPDIR=str(tmpdir))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("403", r.stdout + r.stderr)
        self.assertFalse(self.open_log.exists())
        for text in (r.stdout, r.stderr, self.curl_log.read_text()):
            self.assertNotIn(wrong, text)
            self.assertNotIn(TOKEN, text)
        self.assertEqual(list(tmpdir.iterdir()), [], "the header file is removed on the failure path too")

    def test_an_unreachable_service_fails_opens_nothing_and_leaks_nothing(self):
        r = self.open("rules", "--owner", RULES_URL="http://127.0.0.1:9")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(self.open_log.exists())
        for text in (r.stdout, r.stderr, self.curl_log.read_text()):
            self.assertNotIn(OWNER_TOKEN, text)

    # ---- the owner key is not inherited by child processes (a460b5c: ``export -n`` in load_secrets) ----------------------
    def env_counts(self):
        return dict(line.split() for line in self.env_log.read_text().splitlines())

    def test_the_detector_sees_a_key_that_is_in_the_environment(self):
        """The control: with the key exported the shim reports 1, so the zeros below mean something."""
        r = self.run_script(["sh", str(self.shim / "curl"), "--version"], CODEINTEL_OWNER_TOKEN=OWNER_TOKEN)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.env_counts()["curl"], "1")
        self.assertEqual(self.run_script(["sh", str(self.shim / "open"), "x"], CODEINTEL_OWNER_TOKEN=OWNER_TOKEN).returncode, 0)
        self.assertEqual(self.env_counts()["open"], "1")

    def test_open_page_owner_starts_curl_and_open_without_the_owner_key_in_their_environment(self):
        r = self.open("rules", "--owner")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        counts = self.env_counts()
        self.assertEqual(counts, {"curl": "0", "open": "0"}, "neither child process inherited the owner key")

    def test_open_page_agent_link_also_starts_open_without_the_owner_key(self):
        r = self.open("rules")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.env_counts(), {"open": "0"})

    def test_mcp_call_curl_has_no_owner_key_in_its_environment_and_never_sends_it(self):
        r = self.run_script(["bash", str(self.ov / "bin/mcp-call.sh"), "rules", "tools/list", "{}"], RULES_URL=URL)
        self.assertNotIn(OWNER_TOKEN, r.stdout + r.stderr)
        counts = [line.split() for line in self.env_log.read_text().splitlines()]
        self.assertTrue(counts and all(name == "curl" and n == "0" for name, n in counts), counts)
        self.assertNotIn(OWNER_TOKEN, self.curl_log.read_text())

    def test_the_agent_key_is_still_available_to_the_scripts_that_need_it(self):
        """``export -n`` is for the owner key only: report and mcp-call still send the agent key (in a header file)."""
        before = len(self.runs())
        r = self.report("sample", "web-architecture", str(self.junit_file()))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.runs()), before + 1)

    def test_a_profile_is_a_chrome_flag_not_part_of_the_url(self):
        r = self.open("rules", "--profile", "Profile 1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("--profile-directory=Profile 1", self.open_log.read_text().splitlines())

    def test_without_an_owner_key_the_owner_login_is_refused_and_nothing_is_opened(self):
        self.write_secrets(owner=False)
        r = self.open("rules", "--owner")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(self.open_log.exists())
        self.assertNotIn(TOKEN, r.stdout + r.stderr)

    def test_owner_exists_only_for_rules_and_an_unknown_service_or_flag_is_refused(self):
        for args in (("worklog", "--owner"), ("nonsense",), ("rules", "--nonsense")):
            with self.subTest(args=args):
                self.assertNotEqual(self.open(*args).returncode, 0)
        self.assertFalse(self.open_log.exists())


if __name__ == "__main__":
    unittest.main()
