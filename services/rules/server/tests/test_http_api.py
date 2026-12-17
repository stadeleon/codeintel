"""JSON API of the pages (PLAN Task 12, DESIGN 5.2, 12 A3).

Every route is exercised on real data (``world.World``): a real app, real git repositories, the real catalogue, real
runs.  Shapes (what the pages read):

 GET  /api/projects                          {"projects": [{key, title, branch, profile, approaches, level, confirmed,
                                                           catalogue_version, summary}]}
 GET  /api/projects/{p}                      {key, title, branch, settings, overrides, suites, mapping_warnings}
 GET  /api/projects/{p}/settings             {profile, approaches[], facets[], dims{process[]}, level, confirmed,
                                              catalogue_version, overrides[], history[]}
 PUT  /api/projects/{p}/settings             body: {profile, approaches, facets, dims, level, catalogue_version?}
                                             -> the saved settings; 422 with the FIELD NAME for unknown values
 POST /api/projects/{p}/settings/preview     same body -> {count, added, removed, critical, critical_by_level}; writes nothing
 GET  /api/projects/{p}/settings.yaml        YAML snapshot {profile, approaches, facets, dims, level, catalogue_version,
                                                            overrides}
 POST /api/projects/{p}/overrides            {rule_id, action, severity?, paths?, reason} -> {id}; 422 names ``reason``
 DELETE /api/projects/{p}/overrides/{id}     404 for an unknown id
 POST /api/projects/{p}/catalogue-upgrade    {"version": N}
 DELETE /api/projects/{p}/results            {"confirm": "<key>"}; 400 without or with a foreign key, nothing changes
 GET  /api/projects/{p}/runs[?branch&suite]  {"runs": [{id, suite, branch, commit, status, dirty, received_at, counts}]}
                                             newest first
 GET  /api/projects/{p}/runs/{id}            {id, suite, tool, format, branch, commit, dirty, trigger, status, reason,
                                              settings_hash, mapping_hash, catalogue_version, counts, findings[]}
 GET  /api/projects/{p}/runs/{id}/raw        the report as it was sent
 GET  /api/projects/{p}/findings[?branch&severity&rule_id&new_only]   {"findings": [...incl. outside_profile / unmapped]}
 GET  /api/projects/{p}/summary[?branch]     see test_compare.py, plus {"trend": [{date, critical, warning}]} (14 days,
                                             main-branch non-dirty runs), {"recommendations": [{kind, text, ...}]}
 GET  /api/catalogue                         {"versions": [...], "rules": [{id, title, level, severity, check_kinds,
                                              area, profiles, approaches, facets, process, optional}]}  (latest version)
 GET  /api/catalogue/versions/{v}            the same for version v; 404 for an unknown one
 GET  /api/catalogue/rules/{id}              {id, title, level, severity, check_kinds, statement, doc, history,
                                              "applies_in": [{project, applicable, findings}]}
"""
import gzip
import unittest

import yaml

from world import BASE_CASES, World, canonical, junit

FULL = {"profile": "modular-monolith", "approaches": ["ddd", "hexagonal"], "facets": ["ui", "server"],
        "dims": {"process": ["spec-driven", "agent-team"]}, "level": "strict"}


class ApiCase(unittest.TestCase):
    world_kwargs: dict = {}

    def setUp(self):
        self.w = World(**self.world_kwargs)
        self.addCleanup(self.w.close)

    def get(self, path, **kw):
        return self.w.client.get(path, headers=self.w.H, **kw)

    def ok(self, method, path, **kw):
        r = self.w.client.request(method, path, headers=self.w.HO, **kw)
        self.assertEqual(r.status_code, 200, f"{method} {path}: {r.status_code} {r.text}")
        return r

    def run_unit(self, cases, **kw):
        r = self.w.post_run(junit(list(cases) + BASE_CASES), **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class EveryRouteTest(ApiCase):
    """200 on real data for every GET route; the unknown project is a 404 listing the keys on every project route."""

    def setUp(self):
        super().setUp()
        self.run1 = self.run_unit([("m", "probe A", "fail")])
        self.rid = self.run1["run_id"]

    def routes(self, p="sample"):
        return [f"/api/projects/{p}", f"/api/projects/{p}/settings", f"/api/projects/{p}/settings.yaml",
                f"/api/projects/{p}/runs", f"/api/projects/{p}/runs?branch=dev&suite=unit",
                f"/api/projects/{p}/runs/{self.rid}", f"/api/projects/{p}/runs/{self.rid}/raw",
                f"/api/projects/{p}/findings", f"/api/projects/{p}/summary?branch=dev",
                f"/api/projects/{p}/summary"]

    def test_every_get_route_is_200_on_real_data(self):
        for path in ["/api/projects", "/api/catalogue", f"/api/catalogue/versions/{self.w.version}",
                     "/api/catalogue/rules/TEST-004", *self.routes()]:
            with self.subTest(path=path):
                self.assertEqual(self.get(path).status_code, 200, path)

    def test_unknown_project_is_404_with_the_registry_keys(self):
        for path in ["/api/projects/ghost", "/api/projects/ghost/settings", "/api/projects/ghost/settings.yaml",
                     "/api/projects/ghost/runs", "/api/projects/ghost/findings", "/api/projects/ghost/summary"]:
            with self.subTest(path=path):
                r = self.get(path)
                self.assertEqual(r.status_code, 404)
                self.assertIn("sample", r.text)
                self.assertIn("demo", r.text)

    def test_unknown_project_404_on_mutating_routes_too(self):
        for method, path, body in (("PUT", "/api/projects/ghost/settings", FULL),
                                   ("POST", "/api/projects/ghost/overrides", {"rule_id": "X", "action": "disable",
                                                                              "reason": "r"}),
                                   ("DELETE", "/api/projects/ghost/results", {"confirm": "ghost"})):
            with self.subTest(path=path):
                r = self.w.client.request(method, path, headers=self.w.HO, json=body)
                self.assertEqual(r.status_code, 404)

    def test_unknown_run_is_404(self):
        self.assertEqual(self.get("/api/projects/sample/runs/99999").status_code, 404)
        self.assertEqual(self.get("/api/projects/sample/runs/99999/raw").status_code, 404)

    def test_a_run_of_one_project_is_not_visible_under_another(self):
        self.assertEqual(self.get(f"/api/projects/demo/runs/{self.rid}").status_code, 404)


class ProjectsTest(ApiCase):
    def test_projects_list_and_detail(self):
        out = self.get("/api/projects").json()
        self.assertEqual([p["key"] for p in out["projects"]], ["demo", "sample"])
        d = self.get("/api/projects/sample").json()
        self.assertEqual((d["key"], d["title"], d["branch"]), ("sample", "Sample", "dev"))
        self.assertEqual(d["settings"]["level"], "standard")
        self.assertEqual(sorted(d["suites"]), ["go", "quiet", "semgrep", "stale", "unit"])


class SettingsTest(ApiCase):
    def test_get_defaults_are_unconfirmed_until_saved(self):
        w = World(settings=False)
        try:
            s = w.client.get("/api/projects/sample/settings", headers=w.H).json()
            self.assertIs(s["confirmed"], False)
            self.assertEqual((s["profile"], s["level"], s["approaches"], s["facets"]), ("none", "standard", [], []))
            self.assertEqual(s["history"], [])
        finally:
            w.close()

    def test_put_saves_and_get_returns_it(self):
        saved = self.ok("PUT", "/api/projects/sample/settings", json=FULL).json()
        self.assertEqual(saved["profile"], "modular-monolith")
        got = self.get("/api/projects/sample/settings").json()
        self.assertIs(got["confirmed"], True)
        self.assertEqual((got["profile"], got["level"]), ("modular-monolith", "strict"))
        self.assertEqual(sorted(got["approaches"]), ["ddd", "hexagonal"])
        self.assertEqual(sorted(got["facets"]), ["server", "ui"])
        self.assertEqual(sorted(got["dims"]["process"]), ["agent-team", "spec-driven"])
        self.assertEqual(got["catalogue_version"], self.w.version)

    def test_put_records_history_before_and_after(self):
        self.ok("PUT", "/api/projects/sample/settings", json=FULL)
        hist = self.get("/api/projects/sample/settings").json()["history"]
        self.assertEqual(hist[-1]["kind"], "settings")
        self.assertEqual(hist[-1]["before"]["level"], "standard")
        self.assertEqual(hist[-1]["after"]["level"], "strict")
        self.assertEqual(hist[-1]["by"], "owner")

    def test_put_does_not_touch_the_other_project(self):
        self.ok("PUT", "/api/projects/sample/settings", json=FULL)
        self.assertEqual(self.get("/api/projects/demo/settings").json()["level"], "standard")

    def test_put_with_unknown_values_is_422_naming_the_field(self):
        for field, value in (("profile", "no-such-profile"), ("level", "paranoid"), ("approaches", ["no-such"]),
                             ("facets", ["no-such-facet"]), ("dims", {"process": ["no-such-process"]}),
                             ("dims", {"no-such-dimension": ["x"]})):
            with self.subTest(field=field, value=value):
                r = self.w.client.put("/api/projects/sample/settings", headers=self.w.HO,
                                      json=dict(FULL, **{field: value}))
                self.assertEqual(r.status_code, 422, r.text)
                self.assertIn(field, r.text)
        self.assertEqual(self.get("/api/projects/sample/settings").json()["level"], "standard")

    def test_put_with_a_missing_field_is_422(self):
        body = {k: v for k, v in FULL.items() if k != "level"}
        r = self.w.client.put("/api/projects/sample/settings", headers=self.w.HO, json=body)
        self.assertEqual(r.status_code, 422)
        self.assertIn("level", r.text)

    def test_put_with_a_non_object_body_is_422(self):
        r = self.w.client.put("/api/projects/sample/settings", headers=self.w.HO, json=[1])
        self.assertEqual(r.status_code, 422)

    def test_settings_yaml_snapshot(self):
        self.ok("PUT", "/api/projects/sample/settings", json=FULL)
        self.w.override("DOC-001", "disable", reason="legacy")
        r = self.get("/api/projects/sample/settings.yaml")
        data = yaml.safe_load(r.text)
        self.assertEqual((data["profile"], data["level"]), ("modular-monolith", "strict"))
        self.assertEqual(sorted(data["approaches"]), ["ddd", "hexagonal"])
        self.assertEqual([o["rule_id"] for o in data["overrides"]], ["DOC-001"])
        self.assertEqual(data["overrides"][0]["reason"], "legacy")

    def test_preview_counts_and_writes_nothing(self):
        self.w.store.close()
        before = self.w.env.sha256_of(self.w.env.project_db("sample"))
        out = self.ok("POST", "/api/projects/sample/settings/preview",
                      json=dict(FULL, profile="modular-monolith", approaches=[], facets=[], dims={},
                                level="strict")).json()
        self.assertEqual(out["count"], 67)       # none/strict = 58, + 9 rules of modular-monolith
        self.assertEqual(len(out["added"]), 12)  # 67 - 55 (default selection) = 12
        self.assertEqual(out["removed"], [])
        self.assertEqual(set(out["critical_by_level"]), {"baseline", "standard", "strict"})
        self.assertEqual(self.w.env.sha256_of(self.w.env.project_db("sample")), before)
        self.assertIs(self.get("/api/projects/sample/settings").json()["confirmed"], True)  # World saved it earlier

    def test_preview_with_unknown_values_is_422(self):
        r = self.w.client.post("/api/projects/sample/settings/preview", headers=self.w.HO,
                               json=dict(FULL, profile="nope"))
        self.assertEqual(r.status_code, 422)
        self.assertIn("profile", r.text)

    def test_preview_critical_counts_failing_rules_of_the_last_state(self):
        self.run_unit([("m", "probe A", "fail")])  # TEST-004: warning on standard, critical on strict
        out = self.ok("POST", "/api/projects/sample/settings/preview",
                      json={"profile": "none", "approaches": [], "facets": [], "dims": {}, "level": "strict"}).json()
        self.assertEqual(out["critical"], 1)
        self.assertEqual(out["critical_by_level"]["standard"], 0)
        self.assertEqual(out["critical_by_level"]["strict"], 1)


class OverridesTest(ApiCase):
    def test_add_and_delete(self):
        r = self.ok("POST", "/api/projects/sample/overrides",
                    json={"rule_id": "TEST-004", "action": "severity", "severity": "critical", "paths": ["web/**"],
                          "reason": "owner decision"})
        oid = r.json()["id"]
        rows = self.get("/api/projects/sample/settings").json()["overrides"]
        self.assertEqual([(o["id"], o["rule_id"], o["action"], o["severity"], o["reason"]) for o in rows],
                         [(oid, "TEST-004", "severity", "critical", "owner decision")])
        self.ok("DELETE", f"/api/projects/sample/overrides/{oid}")
        self.assertEqual(self.get("/api/projects/sample/settings").json()["overrides"], [])

    def test_override_without_reason_is_422_naming_the_field(self):
        for reason in ("", "  ", None):
            with self.subTest(reason=reason):
                body = {"rule_id": "DOC-001", "action": "disable"}
                if reason is not None:
                    body["reason"] = reason
                r = self.w.client.post("/api/projects/sample/overrides", headers=self.w.HO, json=body)
                self.assertEqual(r.status_code, 422, r.text)
                self.assertIn("reason", r.text)
        self.assertEqual(self.get("/api/projects/sample/settings").json()["overrides"], [])

    def test_enable_an_optional_rule_needs_a_reason(self):
        r = self.w.client.post("/api/projects/sample/overrides", headers=self.w.HO,
                               json={"rule_id": "SEC-008", "action": "enable", "reason": ""})
        self.assertEqual(r.status_code, 422)
        self.ok("POST", "/api/projects/sample/overrides",
                json={"rule_id": "SEC-008", "action": "enable", "reason": "we ship ML models"})

    def test_unknown_rule_or_action_is_422(self):
        for body in ({"rule_id": "NOPE-1", "action": "disable", "reason": "r"},
                     {"rule_id": "DOC-001", "action": "silence", "reason": "r"},
                     {"rule_id": "DOC-001", "action": "severity", "reason": "r"}):
            with self.subTest(body=body):
                r = self.w.client.post("/api/projects/sample/overrides", headers=self.w.HO, json=body)
                self.assertEqual(r.status_code, 422, r.text)

    def test_delete_unknown_override_is_404(self):
        r = self.w.client.delete("/api/projects/sample/overrides/999", headers=self.w.HO)
        self.assertEqual(r.status_code, 404)

    def test_an_override_of_one_project_cannot_be_deleted_through_another(self):
        oid = self.w.override("DOC-001", "disable", reason="legacy")
        r = self.w.client.delete(f"/api/projects/demo/overrides/{oid}", headers=self.w.HO)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(len(self.get("/api/projects/sample/settings").json()["overrides"]), 1)

    def test_an_override_changes_what_ingest_does_next(self):
        self.ok("POST", "/api/projects/sample/overrides",
                json={"rule_id": "TEST-004", "action": "severity", "severity": "critical", "reason": "r"})
        out = self.run_unit([("m", "probe A", "fail")])
        self.assertEqual(out["counts"]["critical"], 1)


class CatalogueUpgradeTest(ApiCase):
    def test_upgrade_pins_the_requested_version_and_is_recorded(self):
        from world import import_modified_catalogue

        second = import_modified_catalogue(self.w, lambda d: d["rules"][3].update(title="x"))["version_id"]
        self.assertEqual(self.get("/api/projects/sample/settings").json()["catalogue_version"], self.w.version)
        self.ok("POST", "/api/projects/sample/catalogue-upgrade", json={"version": second})
        got = self.get("/api/projects/sample/settings").json()
        self.assertEqual(got["catalogue_version"], second)
        self.assertEqual(got["history"][-1]["kind"], "catalogue_upgrade")
        self.assertEqual(self.get("/api/projects/demo/settings").json()["catalogue_version"], self.w.version)

    def test_an_import_alone_never_changes_the_pinned_version(self):
        from world import import_modified_catalogue

        import_modified_catalogue(self.w, lambda d: d["rules"][3].update(title="x"))
        self.assertEqual(self.get("/api/projects/sample/settings").json()["catalogue_version"], self.w.version)

    def test_unknown_version_is_refused(self):
        r = self.w.client.post("/api/projects/sample/catalogue-upgrade", headers=self.w.HO, json={"version": 9999})
        self.assertIn(r.status_code, (404, 422))
        self.assertEqual(self.get("/api/projects/sample/settings").json()["catalogue_version"], self.w.version)

    def test_missing_version_is_422(self):
        r = self.w.client.post("/api/projects/sample/catalogue-upgrade", headers=self.w.HO, json={})
        self.assertEqual(r.status_code, 422)


class DeleteResultsTest(ApiCase):
    """A5: results go (runs, findings, coverage, recommendations, raw reports); settings, overrides, history stay."""

    def setUp(self):
        super().setUp()
        self.w.override("DOC-001", "disable", reason="legacy")
        self.ok("PUT", "/api/projects/sample/settings", json=FULL)
        self.run1 = self.run_unit([("m", "probe A", "fail"), ("m", "mystery", "fail")])
        self.run_other = self.w.post_run(junit([("m", "stable one", "pass")] + BASE_CASES), project="demo",
                                         branch="local", commit=self.w.other_commit)

    def delete(self, body):
        return self.w.client.request("DELETE", "/api/projects/sample/results", headers=self.w.HO, json=body)

    def test_without_or_with_a_foreign_confirm_is_400_and_nothing_changes(self):
        for body in ({}, {"confirm": ""}, {"confirm": "demo"}, {"confirm": "SAMPLE"}, {"confirm": 5}):
            with self.subTest(body=body):
                r = self.delete(body)
                self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(len(self.w.runs()), 1)
        self.assertTrue(self.w.findings())
        self.assertEqual(len(self.w.runs("demo")), 1)

    def test_with_the_project_key_results_go_and_settings_stay(self):
        r = self.delete({"confirm": "sample"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.w.runs(), [])
        self.assertEqual(self.w.findings(), [])
        self.assertEqual(self.w.q("sample", "SELECT id FROM recommendation"), [])
        self.assertEqual(list((self.w.env.data_dir / "raw" / "sample").glob("*.gz")), [])
        s = self.get("/api/projects/sample/settings").json()
        self.assertEqual((s["profile"], s["level"]), ("modular-monolith", "strict"))
        self.assertEqual([o["rule_id"] for o in s["overrides"]], ["DOC-001"])
        self.assertEqual(s["history"][-1]["kind"], "reset_results")
        self.assertEqual(s["history"][-1]["by"], "owner")
        self.assertEqual(self.get("/api/projects/sample/runs").json()["runs"], [])

    def test_a_copy_of_the_database_is_taken_first(self):
        before = {p.name for p in self.w.env.project_db("sample").parent.iterdir()}
        self.delete({"confirm": "sample"})
        new = {p.name for p in self.w.env.project_db("sample").parent.iterdir()} - before
        self.assertTrue(any(n.startswith("sample.db.bak") for n in new), new)

    def test_the_other_project_is_untouched(self):
        self.delete({"confirm": "sample"})
        self.assertEqual(len(self.w.runs("demo")), 1)
        self.assertEqual(len(list((self.w.env.data_dir / "raw" / "demo").glob("*.gz"))), 1)

    def test_deleting_twice_is_harmless(self):
        self.assertEqual(self.delete({"confirm": "sample"}).status_code, 200)
        self.assertEqual(self.delete({"confirm": "sample"}).status_code, 200)


class RunsTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.a = self.run_unit([("m", "probe A", "fail")], branch="dev")
        c2 = self.w.commit_on("feature/x", message="feat")
        self.b = self.run_unit([("m", "stable one", "pass")], branch="feature/x", commit=c2)
        self.c = self.w.post_run(junit([("m", "stable one", "pass")] + BASE_CASES), suite="quiet", tool="pytest",
                                 branch="feature/x", commit=c2, dirty=True).json()

    def runs(self, query=""):
        return self.get(f"/api/projects/sample/runs{query}").json()["runs"]

    def test_list_is_newest_first_with_counts(self):
        runs = self.runs()
        self.assertEqual([r["id"] for r in runs], [self.c["run_id"], self.b["run_id"], self.a["run_id"]])
        first_dev = runs[-1]
        self.assertEqual((first_dev["suite"], first_dev["branch"], first_dev["status"], first_dev["dirty"]),
                         ("unit", "dev", "ok", False))
        self.assertEqual(first_dev["counts"]["warning"], 1)
        self.assertTrue(runs[0]["dirty"])

    def test_filters(self):
        self.assertEqual([r["id"] for r in self.runs("?branch=dev")], [self.a["run_id"]])
        self.assertEqual([r["id"] for r in self.runs("?suite=quiet")], [self.c["run_id"]])
        self.assertEqual([r["id"] for r in self.runs("?branch=feature/x&suite=unit")], [self.b["run_id"]])
        self.assertEqual(self.runs("?branch=nope"), [])

    def test_run_detail(self):
        d = self.get(f"/api/projects/sample/runs/{self.a['run_id']}").json()
        self.assertEqual((d["id"], d["suite"], d["tool"], d["format"], d["branch"], d["commit"], d["trigger"],
                          d["status"], d["dirty"]),
                         (self.a["run_id"], "unit", "vitest", "junit", "dev", self.w.main_commit, "agent", "ok", False))
        self.assertEqual(d["catalogue_version"], self.w.version)
        self.assertTrue(d["settings_hash"] and d["mapping_hash"])
        self.assertEqual([(f["rule_id"], f["test_id"]) for f in d["findings"]], [("TEST-004", "probe A")])

    def test_invalid_and_error_runs_say_why(self):
        inv = self.w.post_run(b"<testsuites/>", suite="unit").json()
        err = self.w.post_run(with_report=False, tool_error=137, suite="unit").json()
        d = self.get(f"/api/projects/sample/runs/{inv['run_id']}").json()
        self.assertEqual(d["status"], "invalid")
        self.assertTrue(d["reason"])
        e = self.get(f"/api/projects/sample/runs/{err['run_id']}").json()
        self.assertEqual(e["status"], "error")
        self.assertIn("137", e["reason"])

    def test_raw_report_is_returned_as_sent(self):
        body = junit([("m", "stable one", "pass")] + BASE_CASES)
        out = self.w.post_run(body, suite="quiet", tool="pytest").json()
        r = self.get(f"/api/projects/sample/runs/{out['run_id']}/raw")
        self.assertEqual(r.content, body)

    def test_raw_of_a_run_without_a_report_is_404(self):
        err = self.w.post_run(with_report=False, tool_error=1).json()
        self.assertEqual(self.get(f"/api/projects/sample/runs/{err['run_id']}/raw").status_code, 404)


class FindingsRouteTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.run_unit([("m", "probe A", "fail"), ("m", "double B", "fail"), ("m", "outside Q", "fail"),
                       ("m", "mystery", "fail")])

    def findings(self, q=""):
        return self.get(f"/api/projects/sample/findings{q}").json()["findings"]

    def test_all_buckets_are_returned_flagged_so_the_page_can_split_them(self):
        got = self.findings("?branch=dev")
        by = {(f["rule_id"], f["test_id"]): f for f in got}
        self.assertEqual(by[("TEST-004", "probe A")]["severity"], "warning")
        self.assertEqual(by[("SEC-002", "double B")]["severity"], "critical")
        self.assertTrue(by[("ARCH-005", "outside Q")]["outside_profile"])
        self.assertFalse(by[("TEST-004", "probe A")]["outside_profile"])
        self.assertIsNone(by[(None, "mystery")]["rule_id"])

    def test_filters(self):
        self.assertEqual({f["rule_id"] for f in self.findings("?severity=critical")}, {"SEC-002"})
        self.assertEqual([f["rule_id"] for f in self.findings("?rule_id=TEST-004")], ["TEST-004"])

    def test_default_branch_is_the_registry_branch(self):
        self.assertEqual(len(self.findings()), len(self.findings("?branch=dev")))

    def test_new_only(self):
        self.run_unit([("m", "probe A", "fail"), ("m", "probe NEW", "fail")])
        self.assertEqual([f["test_id"] for f in self.findings("?new_only=true")], ["probe NEW"])

    def test_another_project_has_none(self):
        self.assertEqual(self.get("/api/projects/demo/findings").json()["findings"], [])


class SummaryTest(ApiCase):
    def summary(self, q="?branch=dev"):
        return self.get(f"/api/projects/sample/summary{q}").json()

    def test_summary_of_a_project_without_runs(self):
        s = self.summary()
        self.assertEqual(s["counts"], {"critical": 0, "warning": 0, "note": 0, "unmapped": 0, "outside_profile": 0})
        self.assertEqual(s["suites"], [])
        self.assertEqual(s["trend"], [])
        self.assertEqual(s["recommendations"], [])
        self.assertEqual(s["coverage"]["totals"]["not_checked"], 20)

    def test_mapping_recommendations_are_the_top_of_the_list(self):
        self.run_unit([("m", "mystery one", "fail"), ("m", "mystery two", "fail")])
        recs = self.summary()["recommendations"]
        self.assertTrue(recs)
        self.assertEqual({r["kind"] for r in recs}, {"mapping"})
        self.assertTrue(all(r["text"] for r in recs))

    def test_trend_covers_14_days_of_main_branch_non_dirty_runs(self):
        clock = self.w.env.clock
        self.run_unit([("m", "probe A", "fail")])                                   # day 0: 1 warning
        self.run_unit([("m", "probe A", "fail")], dirty=True)                       # dirty: not in the trend
        c2 = self.w.commit_on("feature/x", message="f")
        self.run_unit([("m", "probe A", "fail"), ("m", "probe B", "fail")], branch="feature/x", commit=c2)  # other branch
        clock.advance(days=1)
        self.run_unit([("m", "double A", "fail")], commit=self.w.commit_on("dev", message="d1"))  # day 1: crit + warn
        trend = self.summary()["trend"]
        self.assertEqual([t["date"] for t in trend], ["2026-11-29", "2026-11-30"])
        self.assertEqual((trend[0]["critical"], trend[0]["warning"]), (0, 1))
        self.assertEqual((trend[1]["critical"], trend[1]["warning"]), (1, 1))

    def test_trend_forgets_runs_older_than_14_days(self):
        clock = self.w.env.clock
        self.run_unit([("m", "probe A", "fail")])
        clock.advance(days=20)
        self.run_unit([("m", "probe A", "fail")], commit=self.w.commit_on("dev", message="late"))
        trend = self.summary()["trend"]
        self.assertEqual([t["date"] for t in trend], ["2026-12-19"])

    def test_trend_is_per_project(self):
        self.run_unit([("m", "probe A", "fail")])
        self.assertEqual(self.get("/api/projects/demo/summary").json()["trend"], [])


class CatalogueRoutesTest(ApiCase):
    def test_catalogue_listing(self):
        out = self.get("/api/catalogue").json()
        self.assertEqual([v["id"] for v in out["versions"]], [self.w.version])
        self.assertEqual(len(out["rules"]), 149)
        r = next(x for x in out["rules"] if x["id"] == "ARCH-005")
        self.assertEqual((r["level"], r["area"], r["approaches"], r["check_kinds"]),
                         ("baseline", "ARCH", ["hexagonal"], ["review", "arch-test"]))
        self.assertEqual(r["severity"], {"baseline": "warning", "standard": "critical", "strict": "critical"})
        s = next(x for x in out["rules"] if x["id"] == "SEC-008")
        self.assertIs(s["optional"], True)
        self.assertEqual(s["facets"], ["ml-models"])

    def test_a_version_and_an_unknown_version(self):
        out = self.get(f"/api/catalogue/versions/{self.w.version}").json()
        self.assertEqual(len(out["rules"]), 149)
        self.assertEqual(self.get("/api/catalogue/versions/9999").status_code, 404)

    def test_rule_card(self):
        self.run_unit([("m", "probe A", "fail")])
        card = self.get("/api/catalogue/rules/TEST-004").json()
        self.assertEqual((card["id"], card["level"]), ("TEST-004", "standard"))
        self.assertEqual(card["severity"], {"standard": "warning", "strict": "critical"})
        self.assertTrue(card["statement"])
        self.assertTrue(card["doc"].startswith("rules/06-TEST.md"))
        by_project = {x["project"]: x for x in card["applies_in"]}
        self.assertEqual(by_project["sample"], {"project": "sample", "applicable": True, "findings": 1})
        self.assertEqual(by_project["demo"], {"project": "demo", "applicable": True, "findings": 0})
        self.assertEqual([h["version"] for h in card["history"]], [self.w.version])

    def test_rule_card_for_a_rule_outside_every_profile(self):
        card = self.get("/api/catalogue/rules/ARCH-005").json()
        self.assertEqual({x["project"]: x["applicable"] for x in card["applies_in"]},
                         {"sample": False, "demo": False})

    def test_rule_card_counts_each_project_from_its_own_database(self):
        self.run_unit([("m", "probe A", "fail"), ("m", "probe B", "fail")])
        self.w.post_run(junit([("m", "probe C", "fail")] + BASE_CASES), project="demo", branch="local",
                        commit=self.w.other_commit)
        yaml_map = {"sample": 2, "demo": 0}  # demo has no mapping file: its failing test is unmapped
        card = self.get("/api/catalogue/rules/TEST-004").json()
        self.assertEqual({x["project"]: x["findings"] for x in card["applies_in"]}, yaml_map)

    def test_unknown_rule_is_404(self):
        self.assertEqual(self.get("/api/catalogue/rules/NOPE-999").status_code, 404)

    def test_catalogue_import_route_is_the_same_as_in_task_5(self):
        r = self.w.client.post("/api/catalogue/import", headers=self.w.HO,
                               json={"sha": self.w.env.catalogue_sha, "dirty": False})
        self.assertEqual((r.status_code, r.json()["created"]), (200, False))


if __name__ == "__main__":
    unittest.main()
