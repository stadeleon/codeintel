"""MCP tools of phase 1 (PLAN Task 11, DESIGN 5.1, 12 A7).

Exactly ten tools; ``project`` is required (no default) wherever a project is involved; there is no tool that changes
settings, overrides, the level, the catalogue version, results or attestations (Review Focus 6).

Result shapes (JSON in the first text content):
    project_list    {"projects": [{"key", "title", "branch", "profile", "approaches", "level", "confirmed",
                                   "catalogue_version", "summary": {critical, warning, note, unmapped, outside_profile}}]}
    project_show    {"key", "title", "settings": {profile, approaches, facets, dims, level, confirmed, catalogue_version},
                     "overrides": [{rule_id, action, severity, paths, reason}], "suites": [names of the mapping file],
                     "mapping_warnings": [str]}
    rules_for       {"rules": [{"id", "title", "level", "severity", "check_kinds", "doc", "checked_by", "scope",
                                "applicable"}]}
                    include="applicable" (default) | "all" (every rule of the pinned version, ``applicable`` tells);
                    kinds filters by check kind; with ``paths`` only rules whose ``applies_to`` (mapping file) meets
                    a path, plus rules without ``applies_to`` marked ``scope: "project-wide"``
    rule_get        {"id", "title", "level", "severity", "check_kinds", "statement", "doc", "version", "history":
                     [{"version", "sha", "hash"}]}
    catalogue_info  {"versions": [{"id", "sha", "rule_count", "levels", "imported_at"}], "latest": id,
                     "kinds": {kind: count}}
    run_submit      {"run_id", "status", "counts"}          (same checks as the HTTP route; trigger is "agent")
    findings        {"findings": [{"run_id", "rule_id", "severity", "path", "line", "test_id", "message",
                                   "fingerprint", "suite", "branch"}], "truncated": bool}
    run_compare     see test_compare.py
"""
import json
import unittest

from support import mcp_call, mcp_tools
from world import BASE_CASES, MAPPING, World, canonical, import_modified_catalogue, junit

EXPECTED_TOOLS = {"project_list", "project_show", "rules_for", "rule_get", "catalogue_info", "run_submit",
                  "findings", "run_compare", "discover_start", "discover_status"}
FORBIDDEN_WORDS = ("settings", "override", "level", "reset", "delete", "attest", "dismiss")
PROJECT_TOOLS = ("project_show", "rules_for", "run_submit", "findings", "run_compare", "discover_start", "discover_status")


class McpCase(unittest.TestCase):
    world_kwargs: dict = {}

    def setUp(self):
        self.w = World(**self.world_kwargs)
        self.addCleanup(self.w.close)

    def call(self, name, args=None, **kw):
        return mcp_call(self.w.client, name, args or {}, **kw)


class ToolsTest(McpCase):
    def test_tools_listed_exactly(self):
        tools = mcp_tools(self.w.client)
        self.assertEqual({t["name"] for t in tools}, EXPECTED_TOOLS)
        self.assertEqual(len(tools), 10)

    def test_no_tool_changes_settings(self):
        for t in mcp_tools(self.w.client):
            words = [t["name"].lower()] + [p.lower() for p in (t.get("inputSchema") or {}).get("properties", {})]
            for word in FORBIDDEN_WORDS:
                for w in words:
                    self.assertNotIn(word, w, f"tool {t['name']}: {w!r} suggests a setting is changeable")

    def test_project_is_a_required_parameter_of_every_project_tool(self):
        tools = {t["name"]: t for t in mcp_tools(self.w.client)}
        for name in PROJECT_TOOLS:
            schema = tools[name]["inputSchema"]
            self.assertIn("project", schema.get("required", []), name)
            self.assertNotIn("default", schema["properties"]["project"], f"{name}: project has no default")

    def test_project_required(self):
        for name in PROJECT_TOOLS:
            with self.subTest(tool=name):
                err = self.call(name, {}, expect_error=True)
                self.assertIn("project", err)

    def test_unknown_project_lists_the_registry_keys(self):
        for name, args in (("project_show", {}), ("rules_for", {}), ("findings", {}),
                           ("run_submit", {"suite": "s", "branch": "dev", "commit": "0" * 40, "dirty": False,
                                           "findings": []}),
                           ("run_compare", {"base": "a", "head": "b"})):
            with self.subTest(tool=name):
                err = self.call(name, dict(args, project="ghost"), expect_error=True)
                self.assertIn("sample", err)
                self.assertIn("demo", err)


class ProjectToolsTest(McpCase):
    def test_project_list(self):
        out = self.call("project_list")
        by_key = {p["key"]: p for p in out["projects"]}
        self.assertEqual(sorted(by_key), ["demo", "sample"])
        a = by_key["sample"]
        self.assertEqual((a["title"], a["branch"], a["profile"], a["level"]), ("Sample", "dev", "none", "standard"))
        self.assertEqual(a["catalogue_version"], self.w.version)
        self.assertEqual(set(a["summary"]), {"critical", "warning", "note", "unmapped", "outside_profile"})

    def test_project_list_shows_unconfirmed_settings(self):
        w = World(settings=False)
        try:
            out = mcp_call(w.client, "project_list", {})
            a = next(p for p in out["projects"] if p["key"] == "sample")
            self.assertIs(a["confirmed"], False)
            self.assertEqual((a["profile"], a["level"]), ("none", "standard"))
        finally:
            w.close()

    def test_project_show(self):
        self.w.override("DOC-001", "disable", reason="legacy docs")
        out = self.call("project_show", {"project": "sample"})
        self.assertEqual(out["key"], "sample")
        self.assertEqual(out["settings"]["profile"], "none")
        self.assertEqual(out["settings"]["level"], "standard")
        self.assertIs(out["settings"]["confirmed"], True)
        self.assertEqual([o["rule_id"] for o in out["overrides"]], ["DOC-001"])
        self.assertEqual(out["overrides"][0]["reason"], "legacy docs")
        self.assertEqual(set(out["suites"]), {"unit", "stale", "quiet", "semgrep", "go"})
        self.assertEqual(out["mapping_warnings"], [])

    def test_project_show_warns_about_unknown_rule_ids_without_failing(self):
        mapping = json.loads(json.dumps(MAPPING))
        mapping["suites"]["unit"]["map"]["ghost *"] = ["GHOST-123"]
        w = World(mapping=mapping)
        try:
            out = mcp_call(w.client, "project_show", {"project": "sample"})
            self.assertTrue(any("GHOST-123" in x for x in out["mapping_warnings"]), out["mapping_warnings"])
        finally:
            w.close()

    def test_project_show_of_a_project_without_a_mapping_file(self):
        out = self.call("project_show", {"project": "demo"})
        self.assertEqual(out["suites"], [])


class RulesForTest(McpCase):
    def rules(self, **kw):
        return self.call("rules_for", dict({"project": "sample"}, **kw))["rules"]

    def test_applicable_rules_with_effective_severity(self):
        rules = self.rules()
        self.assertEqual(len(rules), 55)
        by_id = {r["id"]: r for r in rules}
        self.assertEqual(by_id["TEST-004"]["severity"], "warning")
        self.assertEqual(by_id["SEC-002"]["severity"], "critical")
        self.assertEqual(by_id["TEST-004"]["check_kinds"], ["test", "build-graph"])
        self.assertEqual(by_id["DOC-001"]["doc"], "rules/01-DOC.md#DOC-001")
        self.assertTrue(all(r["applicable"] for r in rules))

    def test_rules_for_reflects_level(self):
        self.assertEqual(len(self.rules()), 55)
        self.w.set_level("strict")
        rules = self.rules()
        self.assertEqual(len(rules), 58)
        self.assertEqual({r["id"]: r for r in rules}["TEST-004"]["severity"], "critical")
        self.w.set_level("baseline")
        self.assertEqual(len(self.rules()), 36)

    def test_rules_for_reflects_overrides(self):
        self.w.override("TEST-004", "severity", severity="critical", reason="owner decision")
        self.w.override("DOC-001", "disable", reason="legacy")
        by_id = {r["id"]: r for r in self.rules()}
        self.assertEqual(by_id["TEST-004"]["severity"], "critical")
        self.assertNotIn("DOC-001", by_id)

    def test_include_all_returns_the_pinned_version_and_marks_applicability(self):
        rules = self.rules(include="all")
        self.assertEqual(len(rules), 149)
        self.assertEqual(sum(1 for r in rules if r["applicable"]), 55)
        self.assertFalse({r["id"]: r for r in rules}["ARCH-005"]["applicable"])

    def test_kinds_filter(self):
        self.assertEqual([r["id"] for r in self.rules(kinds=["arch-test"])], ["CONF-001"])
        self.assertEqual(len(self.rules(kinds=["arch-test"], include="all")), 25)
        both = self.rules(kinds=["arch-test", "build-graph"], include="all")
        self.assertEqual(len(both), 25 + 3 - 2)  # arch-test 25, build-graph 3, 2 rules carry both

    def test_rules_for_paths_uses_applies_to(self):
        rules = self.rules(paths=["web/src/a.ts"])
        by_id = {r["id"]: r for r in rules}
        self.assertNotEqual(by_id["TEST-004"]["scope"], "project-wide")  # applies_to: web/src/**
        self.assertNotEqual(by_id["TEST-018"]["scope"], "project-wide")  # applies_to: web/**
        self.assertEqual(by_id["DOC-001"]["scope"], "project-wide")      # no applies_to: general
        self.assertEqual(len(rules), 55)

    def test_rules_with_applies_to_that_miss_the_paths_are_left_out(self):
        by_id = {r["id"]: r for r in self.rules(paths=["server/x.py"])}
        self.assertIn("TEST-018", by_id)          # server/**
        self.assertNotIn("TEST-004", by_id)       # web/src/** only
        self.assertEqual(by_id["DOC-001"]["scope"], "project-wide")
        self.assertEqual(len(by_id), 54)

    def test_rules_for_paths_of_a_project_without_applies_to_gives_only_project_wide(self):
        rules = self.call("rules_for", {"project": "demo", "paths": ["api/x.py"]})["rules"]
        self.assertEqual(len(rules), 55)
        self.assertEqual({r["scope"] for r in rules}, {"project-wide"})

    def test_checked_by_names_the_suites_that_checked_the_rule(self):
        r = self.w.post_run(junit([("m", "stable one", "pass")] + BASE_CASES), suite="unit")
        self.assertEqual(r.status_code, 200)
        by_id = {x["id"]: x for x in self.rules()}
        self.assertEqual(by_id["TEST-018"]["checked_by"], ["unit"])
        self.assertEqual(by_id["TEST-012"]["checked_by"], [])

    def test_rules_of_one_project_do_not_follow_the_settings_of_another(self):
        self.w.set_level("strict", project="demo")
        self.assertEqual(len(self.rules()), 55)
        self.assertEqual(len(self.call("rules_for", {"project": "demo"})["rules"]), 58)


class RuleGetAndCatalogueInfoTest(McpCase):
    def test_rule_get(self):
        out = self.call("rule_get", {"id": "DOC-001"})
        self.assertEqual((out["id"], out["level"], out["doc"]), ("DOC-001", "baseline", "rules/01-DOC.md#DOC-001"))
        self.assertIn("таблицю джерел правди", out["statement"].lower())
        self.assertEqual(out["severity"], {"baseline": "warning", "standard": "warning", "strict": "warning"})
        self.assertEqual(out["check_kinds"], ["review"])
        self.assertEqual(out["version"], self.w.version)
        self.assertEqual([h["version"] for h in out["history"]], [self.w.version])

    def test_unknown_rule(self):
        err = self.call("rule_get", {"id": "NOPE-999"}, expect_error=True)
        self.assertIn("NOPE-999", err)

    def test_history_between_versions_and_a_requested_version(self):
        def mutate(d):
            for r in d["rules"]:
                if r["id"] == "DOC-001":
                    r["ext"]["statement"] = "A NEW STATEMENT"
        second = import_modified_catalogue(self.w, mutate)["version_id"]
        latest = self.call("rule_get", {"id": "DOC-001"})
        self.assertEqual(latest["version"], second)
        self.assertEqual(latest["statement"], "A NEW STATEMENT")
        self.assertEqual([h["version"] for h in latest["history"]], [self.w.version, second])
        self.assertNotEqual(latest["history"][0]["hash"], latest["history"][1]["hash"])
        old = self.call("rule_get", {"id": "DOC-001", "version": self.w.version})
        self.assertIn("таблицю джерел правди", old["statement"].lower())
        self.assertEqual(old["version"], self.w.version)

    def test_an_unchanged_rule_has_equal_hashes_in_its_history(self):
        import_modified_catalogue(self.w, lambda d: d["rules"][3].update(title="x"))
        out = self.call("rule_get", {"id": "DOC-001"})
        self.assertEqual(len(out["history"]), 2)
        self.assertEqual(out["history"][0]["hash"], out["history"][1]["hash"])

    def test_a_removed_rule_is_still_readable_in_the_old_version(self):
        import_modified_catalogue(self.w, lambda d: d.update(rules=[r for r in d["rules"] if r["id"] != "DOC-003"]))
        self.assertIn("DOC-003", self.call("rule_get", {"id": "DOC-003", "version": self.w.version})["id"])
        self.call("rule_get", {"id": "DOC-003"}, expect_error=True)

    def test_catalogue_info(self):
        out = self.call("catalogue_info")
        self.assertEqual(len(out["versions"]), 1)
        v = out["versions"][0]
        self.assertEqual((v["id"], v["sha"], v["rule_count"]), (self.w.version, self.w.env.catalogue_sha, 149))
        self.assertEqual(v["levels"], {"baseline": 47, "standard": 80, "strict": 22})
        self.assertEqual(out["latest"], self.w.version)
        self.assertEqual(out["kinds"], {"arch-test": 25, "build-graph": 3, "db-test": 2, "hook": 10, "lint": 5,
                                        "manual": 23, "measurement": 6, "review": 86, "script": 11, "test": 26})

    def test_catalogue_info_lists_every_version(self):
        second = import_modified_catalogue(self.w, lambda d: d["rules"][3].update(title="x"))["version_id"]
        out = self.call("catalogue_info")
        self.assertEqual([v["id"] for v in out["versions"]], [self.w.version, second])
        self.assertEqual(out["latest"], second)


class RunSubmitTest(McpCase):
    world_kwargs = {"config": {"ingest": {"max_bytes": 20971520, "mcp_max_bytes": 1000}}}

    def submit(self, findings, **kw):
        args = {"project": "sample", "suite": "agent-check", "branch": "dev", "commit": self.w.main_commit,
                "dirty": False, "findings": findings}
        args.update(kw)
        return self.call("run_submit", args)

    def test_submit_creates_a_run_with_the_same_checks_as_http(self):
        out = self.submit([{"rule_id": "SEC-002", "message": "secret in log", "path": "a.py", "line": 3}])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["counts"]["critical"], 1)
        row = self.w.runs()[0]
        self.assertEqual((row["id"], row["suite"], row["branch"], row["commit"], row["trigger"]),
                         (out["run_id"], "agent-check", "dev", self.w.main_commit, "agent"))

    def test_findings_of_unknown_rules_are_unmapped(self):
        out = self.submit([{"rule_id": "NOPE-1", "message": "x"}])
        self.assertEqual(out["counts"]["unmapped"], 1)

    def test_severity_follows_the_project_level(self):
        a = self.submit([{"rule_id": "TEST-004", "message": "x"}])
        self.w.set_level("strict")
        b = self.submit([{"rule_id": "TEST-004", "message": "x"}])
        self.assertEqual((a["counts"]["warning"], b["counts"]["critical"]), (1, 1))

    def test_nothing_to_report_is_invalid_not_green(self):
        out = self.submit([])
        self.assertEqual(out["status"], "invalid")

    def test_tool_error_without_findings_is_an_error_run(self):
        out = self.submit([], tool_error=2)
        self.assertEqual(out["status"], "error")

    def test_run_submit_size_limit(self):
        many = [{"rule_id": "SEC-002", "message": "m" * 80, "path": f"f{i}.py"} for i in range(40)]
        self.assertGreater(len(json.dumps(many)), 1000)
        err = self.call("run_submit", {"project": "sample", "suite": "s", "branch": "dev",
                                       "commit": self.w.main_commit, "dirty": False, "findings": many},
                        expect_error=True)
        self.assertRegex(err.lower(), r"limit|too large|size|bytes")
        self.assertEqual(self.w.runs(), [])

    def test_run_submit_foreign_commit(self):
        err = self.call("run_submit", {"project": "demo", "suite": "s", "branch": "local",
                                       "commit": self.w.main_commit, "dirty": False,
                                       "findings": [{"rule_id": "SEC-002", "message": "x"}]}, expect_error=True)
        self.assertIn("commit", err.lower())
        self.assertEqual(self.w.runs("demo"), [])

    def test_dirty_flag_is_kept(self):
        self.submit([{"rule_id": "SEC-002", "message": "x"}], dirty=True)
        self.assertTrue(self.w.runs()[0]["dirty"])

    def test_submit_goes_to_the_project_asked_for_only(self):
        self.submit([{"rule_id": "SEC-002", "message": "x"}])
        self.assertEqual(self.w.runs("demo"), [])
        self.assertEqual(len(self.w.runs("sample")), 1)


class FindingsToolTest(McpCase):
    def setUp(self):
        super().setUp()
        self.run1 = self.w.post_run(junit([("m", "probe A", "fail"), ("m", "double B", "fail")] + BASE_CASES),
                                    suite="unit").json()

    def findings(self, **kw):
        return self.call("findings", dict({"project": "sample"}, **kw))

    def test_default_is_the_state_of_the_registry_branch(self):
        out = self.findings()
        self.assertEqual({(f["rule_id"], f["test_id"]) for f in out["findings"]},
                         {("TEST-004", "probe A"), ("TEST-018", "double B"), ("SEC-002", "double B")})
        self.assertIs(out["truncated"], False)
        for f in out["findings"]:
            self.assertEqual((f["suite"], f["branch"], f["run_id"]), ("unit", "dev", self.run1["run_id"]))

    def test_filters(self):
        self.assertEqual({f["rule_id"] for f in self.findings(severity="critical")["findings"]}, {"SEC-002"})
        self.assertEqual({f["rule_id"] for f in self.findings(severity="warning")["findings"]},
                         {"TEST-004", "TEST-018"})
        self.assertEqual([f["rule_id"] for f in self.findings(rule_id="TEST-004")["findings"]], ["TEST-004"])
        self.assertEqual(self.findings(rule_id="NOPE-1")["findings"], [])

    def test_path_prefix_filter(self):
        self.w.post_run(canonical([{"rule_id": "SEC-002", "message": "x", "path": "web/src/a.ts", "line": 1},
                                   {"rule_id": "SEC-002", "message": "y", "path": "server/b.py", "line": 2}]),
                        format="canonical-json", suite="repo", tool="t")
        got = self.findings(path_prefix="web/")["findings"]
        self.assertEqual([f["path"] for f in got], ["web/src/a.ts"])

    def test_limit_truncates_and_says_so(self):
        out = self.findings(limit=2)
        self.assertEqual(len(out["findings"]), 2)
        self.assertIs(out["truncated"], True)
        self.assertEqual(len(self.findings(limit=3)["findings"]), 3)
        self.assertIs(self.findings(limit=3)["truncated"], False)

    def test_a_run_id_selects_that_runs_findings(self):
        self.w.post_run(junit([("m", "probe Z", "fail")] + BASE_CASES), suite="unit")
        old = self.findings(run_id=self.run1["run_id"])["findings"]
        self.assertEqual({f["test_id"] for f in old}, {"probe A", "double B"})
        now = self.findings()["findings"]
        self.assertEqual({f["test_id"] for f in now}, {"probe Z"})

    def test_new_only_is_relative_to_the_previous_run_of_the_branch(self):
        self.w.post_run(junit([("m", "probe A", "fail"), ("m", "probe NEW", "fail")] + BASE_CASES), suite="unit")
        out = self.findings(new_only=True)["findings"]
        self.assertEqual([f["test_id"] for f in out], ["probe NEW"])

    def test_outside_profile_findings_are_not_part_of_the_state(self):
        self.w.post_run(junit([("m", "outside Q", "fail")] + BASE_CASES), suite="unit")
        self.assertEqual([f for f in self.findings()["findings"] if f["rule_id"] == "ARCH-005"], [])

    def test_findings_of_another_project_do_not_appear(self):
        self.assertEqual(self.call("findings", {"project": "demo"})["findings"], [])


class McpReadsDoNotWriteTest(McpCase):
    def test_reading_tools_never_change_the_databases(self):
        self.w.store.close()
        before = {k: self.w.env.sha256_of(self.w.env.project_db(k)) for k in ("sample", "demo")}
        cat_before = self.w.env.sha256_of(self.w.env.data_dir / "catalogue.db")
        for name, args in (("project_list", {}), ("project_show", {"project": "sample"}),
                           ("rules_for", {"project": "sample"}), ("rule_get", {"id": "DOC-001"}),
                           ("catalogue_info", {}), ("findings", {"project": "sample"})):
            self.call(name, args)
        self.assertEqual({k: self.w.env.sha256_of(self.w.env.project_db(k)) for k in before}, before)
        self.assertEqual(self.w.env.sha256_of(self.w.env.data_dir / "catalogue.db"), cat_before)


if __name__ == "__main__":
    unittest.main()
