"""bin/check_updates.py: pins of the tree vs the newest releases (read only). No network: a fake fetch answers like
PyPI, npm, the Go proxy, Docker Hub, ghcr.io and GitHub; the tree is a throw-away one."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone

SPEC = importlib.util.spec_from_file_location("check_updates", "/overlay/bin/check_updates.py")
cu = importlib.util.module_from_spec(SPEC)
sys.modules["check_updates"] = cu  # dataclasses look the module up while the class is built
SPEC.loader.exec_module(cu)
NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
D = "@sha256:" + "a" * 64


def fake(answers: dict[str, object]):
    """fetch(url) -> the first answer whose key is a prefix of the url; an Exception answer is raised."""
    calls: list[str] = []

    def fetch(url, headers=None):
        calls.append(url)
        for prefix, ans in answers.items():
            if url.startswith(prefix):
                if isinstance(ans, Exception):
                    raise ans
                return (ans[0], ans[1]) if isinstance(ans, tuple) else (ans, {})
        raise urllib.error.HTTPError(url, 404, "not found", {}, None)
    fetch.calls = calls
    return fetch


class Versions(unittest.TestCase):
    def test_newest_skips_pre_releases(self):
        self.assertEqual(cu.newest(["2.3.0", "2.4.0", "3.0.0rc1", "3.0.0-rc.0", "2.5.0b2", "2.5.0.dev1", "next"]), "2.4.0")

    def test_images_compare_only_tags_of_the_same_shape(self):
        tags = ["3.14.2-slim-trixie", "3.14.2", "3.12.17-slim-trixie", "3.12.16-slim-bookworm", "3.15.0a3-slim-trixie",
                "3.14-slim-trixie", "latest"]
        self.assertEqual(cu.newest(tags, like="3.12.16-slim-trixie"), "3.14.2-slim-trixie")
        self.assertEqual(cu.newest(tags, like="3.12.16-slim-trixie", same_line=True), "3.12.17-slim-trixie")

    def test_behind_names_the_first_component_that_differs(self):
        self.assertEqual(cu.behind("1.30.0", "2.4.0"), "1 major")
        self.assertEqual(cu.behind("3.4.1", "3.6.1"), "2 minor")
        self.assertEqual(cu.behind("v0.2.9", "v0.2.12"), "3 patch")
        self.assertEqual(cu.behind("2.4.0", "2.4.0"), "current")
        self.assertEqual(cu.behind("2.15", "2.15.0"), "current")
        self.assertEqual(cu.behind("3.0", "2.9"), "newer")
        self.assertEqual(cu.behind("x", None), "?")


class Collect(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_every_kind_of_pin_is_found_with_where(self):
        self.write("services/a/server/requirements.in", "# note\nmcp==2.4.0\nhttpx==0.28.1\nPyYAML==6.0.3\n")
        self.write("services/b/server/requirements.in", "mcp==2.4.0\n")
        self.write("services/serena/requirements-lock.txt", "mcp==2.2.0 \\\n    --hash=x\nserena-agent==2.1.0 \\\nzzz==1.0\n")
        self.write("services/a/server/Dockerfile", f"FROM python:3.12.16-slim-trixie{D}\n"
                   "RUN npm install -g --before=x @sourcegraph/scip-python@0.6.8 \\\n"
                   "RUN go install github.com/scip-code/scip-go/cmd/scip-go@v0.2.9\n")
        self.write("services/a/compose.yaml", f"services:\n  x:\n    image: caddy:2.11.4-alpine{D}\n"
                   "  y:\n    image: codeintel-rules:0.2.0\n  z:\n    image: ${{RULES_IMAGE:-codeintel-rules:0.2.0}}\n")
        self.write("bin/tool.sh", 'GIT_IMAGE="alpine/git:v2.47.2"\nPY_IMG="python:3.12.16-slim-trixie' + D + '"\n')
        self.write("guards/ts/package.json", json.dumps({"dependencies": {"typescript": "5.9.3", "x": "^1.0.0"}}))
        self.write("services/a/server/tests/testdata/requirements.in", "ignored==1.0\n")
        got = {(p.kind, p.name, p.version): p.sources for p in cu.collect(self.root)}
        self.assertEqual(sorted(got), sorted([
            ("pypi", "mcp", "2.4.0"), ("pypi", "httpx", "0.28.1"), ("pypi", "PyYAML", "6.0.3"), ("pypi", "mcp", "2.2.0"),
            ("pypi", "serena-agent", "2.1.0"), ("npm", "@sourcegraph/scip-python", "0.6.8"), ("npm", "typescript", "5.9.3"),
            ("go", "github.com/scip-code/scip-go/cmd/scip-go", "v0.2.9"), ("image", "python", "3.12.16-slim-trixie"),
            ("image", "caddy", "2.11.4-alpine"), ("image", "alpine/git", "v2.47.2")]))
        self.assertEqual(got[("pypi", "mcp", "2.4.0")], ["services/a/server/requirements.in:2",
                                                         "services/b/server/requirements.in:1"])
        self.assertEqual(len(got[("image", "python", "3.12.16-slim-trixie")]), 2)  # Dockerfile and bin/tool.sh


class Registries(unittest.TestCase):
    def test_pypi_npm_go_images_and_the_spec(self):
        fetch = fake({
            "https://pypi.org/pypi/mcp/json": {"releases": {
                "1.30.0": [{"upload_time_iso_8601": "2026-09-01T00:00:00Z"}],
                "2.4.0": [{"upload_time_iso_8601": "2026-12-18T23:43:52Z"}],
                "2.5.0rc1": [{"upload_time_iso_8601": "2026-12-20T00:00:00Z"}],
                "2.6.0": [{"yanked": True}], "2.7.0": []}},
            "https://registry.npmjs.org/@sourcegraph%2Fscip-python": {
                "versions": {"0.6.8": {}, "0.6.9": {}, "0.7.0": {"deprecated": "broken"}},
                "time": {"0.6.9": "2026-11-01T00:00:00Z"}},
            "https://proxy.golang.org/github.com/scip-code/scip-go/cmd/scip-go/@latest": urllib.error.HTTPError(
                "u", 404, "nf", {}, None),
            "https://proxy.golang.org/github.com/scip-code/scip-go/cmd/@latest": urllib.error.HTTPError("u", 404, "nf", {}, None),
            "https://proxy.golang.org/github.com/scip-code/scip-go/@latest": {"Version": "v0.2.12", "Time": "2026-12-01T00:00:00Z"},
            "https://hub.docker.com/v2/repositories/library/caddy/tags": {"results": [
                {"name": "2.12.0-alpine", "tag_last_pushed": "2026-12-11T00:00:00Z"}, {"name": "2.11.5-alpine"},
                {"name": "2.13.0-beta.1-alpine"}], "next": None},
            "https://ghcr.io/token": {"token": "t"},
            # the more specific prefix first: the fake answers with the first prefix that matches
            "https://ghcr.io/v2/arabold/docs-mcp-server/tags/list?last=": {"tags": ["3.7.0", "latest", "3.8.0-rc.1"]},
            "https://ghcr.io/v2/arabold/docs-mcp-server/tags/list": (
                {"tags": ["3.4.1", "3.6.1"]}, {"link": '</v2/arabold/docs-mcp-server/tags/list?last=3.6.1&n=1000>; rel="next"'}),
            "https://api.github.com/repos/modelcontextprotocol/modelcontextprotocol/contents/schema": [
                {"name": "2025-11-25", "type": "dir"}, {"name": "2026-07-28", "type": "dir"}, {"name": "draft", "type": "dir"}],
        })
        pins = [cu.Pin("pypi", "mcp", "1.30.0", ["a:1"]), cu.Pin("npm", "@sourcegraph/scip-python", "0.6.8", ["b"]),
                cu.Pin("go", "github.com/scip-code/scip-go/cmd/scip-go", "v0.2.9", ["c"]),
                cu.Pin("image", "caddy", "2.11.4-alpine", ["d"]),
                cu.Pin("image", "ghcr.io/arabold/docs-mcp-server", "3.4.1", ["e"])]
        rows = {r.name: r for r in cu.check(pins, fetch=fetch, now=NOW, workers=1)}
        self.assertEqual((rows["mcp"].latest, rows["mcp"].behind, rows["mcp"].age_days), ("2.4.0", "1 major", 2))
        self.assertEqual((rows["@sourcegraph/scip-python"].latest, rows["@sourcegraph/scip-python"].age_days), ("0.6.9", 50))
        self.assertEqual(rows["github.com/scip-code/scip-go/cmd/scip-go"].latest, "v0.2.12")
        self.assertEqual((rows["caddy"].latest, rows["caddy"].line, rows["caddy"].behind, rows["caddy"].age_days),
                         ("2.12.0-alpine", "2.11.5-alpine", "1 minor", 10))
        self.assertEqual(rows["ghcr.io/arabold/docs-mcp-server"].latest, "3.7.0")  # both pages, no rc, no `latest`
        self.assertEqual((rows["MCP specification"].latest, rows["MCP specification"].kind), ("2026-07-28", "spec"))
        hub = next(u for u in fetch.calls if u.startswith("https://hub.docker.com"))
        self.assertIn("name=-alpine", hub)  # only tags of the pinned shape are listed

    def test_a_registry_that_fails_is_a_row_with_the_error_not_a_crash(self):
        fetch = fake({"https://pypi.org": urllib.error.URLError("down")})
        rows = cu.check([cu.Pin("pypi", "mcp", "2.4.0", ["a"]), cu.Pin("npm", "typescript", "5.9.3", ["b"])],
                        fetch=fetch, now=NOW, spec=False, workers=1)
        self.assertIn("URLError", rows[0].error)
        self.assertIsNotNone(rows[1].error)
        table = cu.render(rows)
        self.assertIn("ERROR", table)
        self.assertIn("2 not answered", table)
        self.assertIn("Read only", table)

    def test_a_registry_that_repeats_its_next_link_does_not_loop(self):
        fetch = fake({"https://ghcr.io/token": {"token": "t"}, "https://ghcr.io/v2/x/y/tags/list": (
            {"tags": ["1.0.0"]}, {"link": '</v2/x/y/tags/list?n=1000>; rel="next"'})})
        # its `next` is the page it just served: read once, then it stops (the old loop never ended here)
        self.assertEqual(cu._registry_tags("ghcr.io", "x/y", fetch), ["1.0.0"])

    def test_the_tool_never_writes(self):
        src = open("/overlay/bin/check_updates.py", encoding="utf-8").read()
        for forbidden in ('open(path, "w"', "os.remove", "shutil", "subprocess", "POST"):
            self.assertNotIn(forbidden, src)


if __name__ == "__main__":
    unittest.main()
