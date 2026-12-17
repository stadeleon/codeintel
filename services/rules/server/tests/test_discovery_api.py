"""MCP and HTTP of discovery (PLAN Task D8, DESIGN 13.9) on the real service, no stand-ins.

* ``discover_start`` / ``discover_status`` and the routes ``GET|POST /discoveries``, ``GET /discoveries/{id}``;
* ``apply-discovery`` and ``reset-to-discovery``: the owner session only;
* the owner's edit is never overwritten by anything an agent can reach: proved with the digest of every table an agent may not
  change, taken from the database file before and after a sweep of EVERY route and EVERY MCP tool with the agent key.

Nothing sleeps; background runs are awaited with ``discovery.join()``.
"""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from discovery_support import DiscoEnv, sample_shaped, demo_shaped, commit_as, sha256_file
from support import Env, mcp_call, mcp_initialize, mcp_tools

AVA = "sample"
OWNER_BODY = {"profile": "monolith", "approaches": ["layered"], "facets": ["containers"], "dims": {"process": ["human-team"]},
              "level": "baseline"}
JUNIT = b'<testsuites><testsuite name="s" tests="0"/></testsuites>'
# what an agent may write: discovery records, reports and what is derived from them
AGENT_TABLES = {"discovery", "run", "finding", "coverage", "recommendation", "suite", "sqlite_sequence",
                "structure"}  # the structure step and the host part (PUT) write it; the owner's decisions on the stack (stack_decision) stay guarded


def guarded_digest(path: Path) -> str:
    """SHA-256 of the content of every table an agent is NOT allowed to change (settings, history, exceptions, attestations,
    stack components), plus the schema, read from a consistent copy of the database file."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        h = hashlib.sha256()
        for name, ddl in con.execute("SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall():
            h.update(f"{name}|{ddl}".encode())
            if name in AGENT_TABLES:
                continue
            for row in con.execute(f'SELECT * FROM "{name}" ORDER BY 1').fetchall():
                h.update(json.dumps(row, ensure_ascii=False, default=str).encode())
        return h.hexdigest()
    finally:
        con.close()


class Base(unittest.TestCase):
    def setUp(self, *, discovery=None):
        self.d = DiscoEnv(discovery=discovery)
        self.addCleanup(self.d.close)
        self.ava_head = sample_shaped(self.d.sample)
        demo_shaped(self.d.demo)
        self.c = self.d.start()
        self.d.discovery.join()
        self.version = self.d.import_catalogue()["version_id"]
        self.d.discovery.join()
        self.agent = Env.H

    def get(self, path, **kw):
        return self.c.get(path, headers=self.agent, **kw)

    def post(self, path, json_body=None, headers=None, **kw):
        return self.c.post(path, headers=headers or self.agent, json=json_body if json_body is not None else {}, **kw)

    def owner_saves(self):
        r = self.c.put(f"/api/projects/{AVA}/settings", headers=self.d.HO, json={**OWNER_BODY, "catalogue_version": self.version})
        self.assertEqual(r.status_code, 200, r.text)

    def new_commit(self, name="x"):
        return commit_as(self.d.sample, {f"web/src/locales/en/{name}.json": "{}", f"web/src/locales/uk/{name}.json": "{}"}, "a@x.test")

    def tool(self, name, args=None, **kw):
        return mcp_call(self.c, name, args or {}, **kw)


class McpToolsTest(Base):
    def test_ten_tools_and_none_of_them_changes_settings(self):
        tools = {t["name"] for t in mcp_tools(self.c)}
        self.assertEqual(len(tools), 10)
        self.assertLessEqual({"discover_start", "discover_status"}, tools)
        for name in tools:
            self.assertNotRegex(name, r"apply|reset|save|override|upgrade|delete")

    def test_discover_start_returns_the_documented_shape(self):
        out = self.tool("discover_start", {"project": AVA})
        self.assertEqual(set(out), {"discovery_id", "status", "commit", "deduped", "settings_effect"})
        self.assertEqual((out["status"], out["commit"], out["deduped"]), ("ok", self.ava_head, True))
        self.assertEqual(out["settings_effect"], "none")

    def test_discover_start_on_a_new_commit_reports_the_effect_on_the_settings(self):
        self.new_commit()
        out = self.tool("discover_start", {"project": AVA})
        self.assertEqual((out["deduped"], out["settings_effect"]), (False, "auto"))

    def test_discover_start_without_a_project_is_refused_with_the_list_of_projects(self):
        text = self.tool("discover_start", {}, expect_error=True)
        self.assertIn("project", text)
        text = self.tool("discover_start", {"project": "nope"}, expect_error=True)
        self.assertIn(AVA, text)
        self.assertIn("demo", text)

    def test_discover_status_gives_the_proposal_the_short_evidence_and_set_by(self):
        out = self.tool("discover_status", {"project": AVA})
        self.assertEqual(out["set_by"], "discovery")
        self.assertIsNone(out["pending"])
        found = out["discovery"]
        self.assertEqual(found["status"], "ok")
        self.assertEqual(found["proposal"]["profile"], "modular-monolith")
        self.assertNotIn("evidence", found, "the full evidence is for the page, the agent gets counts")
        summary = found["evidence_summary"]
        self.assertEqual(summary["dimensions"]["profiles"]["total"], 5)
        self.assertIn("level_reason", summary)

    def test_discover_status_of_an_id_and_of_another_projects_id(self):
        first = self.tool("discover_status", {"project": AVA})["discovery"]["id"]
        self.assertEqual(self.tool("discover_status", {"project": AVA, "discovery_id": first})["discovery"]["id"], first)
        other = self.tool("discover_status", {"project": "demo"})["discovery"]["id"]
        self.assertIsNotNone(other)
        got = self.tool("discover_status", {"project": "demo", "discovery_id": 9999})
        self.assertIsNone(got["discovery"])

    def test_project_list_and_show_carry_set_by_discovery_and_pending(self):
        listed = {p["key"] if "key" in p else p.get("id"): p for p in self.tool("project_list")["projects"]}
        row = listed[AVA]
        self.assertEqual(row["set_by"], "discovery")
        self.assertEqual(row["discovery"]["commit"], self.ava_head)
        self.assertIn("pending", row)
        shown = self.tool("project_show", {"project": AVA})["settings"]
        self.assertEqual((shown["set_by"], shown["discovery"]["commit"]), ("discovery", self.ava_head))
        self.assertIn("pending", shown)


class HttpRoutesTest(Base):
    def test_the_history_is_newest_first_without_evidence_and_with_the_effect(self):
        self.new_commit()
        self.d.discovery.run(AVA, "mcp")
        r = self.get(f"/api/projects/{AVA}/discoveries")
        self.assertEqual(r.status_code, 200, r.text)
        rows = r.json()["discoveries"]
        self.assertEqual([x["commit"] for x in rows][0], self.d.sample.head())
        self.assertEqual(len(rows), 2)
        self.assertTrue(all("evidence" not in x and "stack" not in x for x in rows))
        self.assertEqual(rows[0]["effect"], "applied")
        self.assertEqual(rows[1]["effect"], "written")

    def test_the_limit_is_honoured_and_a_bad_one_is_refused(self):
        self.new_commit()
        self.d.discovery.run(AVA, "mcp")
        self.assertEqual(len(self.get(f"/api/projects/{AVA}/discoveries", params={"limit": 1}).json()["discoveries"]), 1)
        for bad in ("abc", "-1", "1.5"):
            self.assertEqual(self.get(f"/api/projects/{AVA}/discoveries", params={"limit": bad}).status_code, 422, bad)

    def test_one_record_has_the_full_evidence_and_the_stack(self):
        first = self.get(f"/api/projects/{AVA}/discoveries").json()["discoveries"][0]["id"]
        r = self.get(f"/api/projects/{AVA}/discoveries/{first}")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertIn("entries", body["evidence"])
        self.assertIn("roots", body["stack"])
        self.assertEqual(body["proposal"]["level"], "strict")

    def test_a_record_of_another_project_is_404(self):
        demo_id = self.get("/api/projects/demo/discoveries").json()["discoveries"][0]["id"]
        other = self.get(f"/api/projects/{AVA}/discoveries/{demo_id}")
        # ids are per project: the same number may exist here, so check by content
        if other.status_code == 200:
            self.assertEqual(other.json()["commit"], self.ava_head)
        self.assertEqual(self.get(f"/api/projects/{AVA}/discoveries/99999").status_code, 404)
        self.assertEqual(self.get("/api/projects/nope/discoveries").status_code, 404)

    def test_post_discoveries_recounts_and_a_repeat_is_deduped(self):
        self.new_commit()
        first = self.post(f"/api/projects/{AVA}/discoveries")
        self.assertEqual(first.status_code, 202, first.text)
        self.assertFalse(first.json()["deduped"])
        again = self.post(f"/api/projects/{AVA}/discoveries")
        self.assertEqual(again.status_code, 200, again.text)
        self.assertTrue(again.json()["deduped"])
        self.assertEqual(again.json()["discovery_id"], first.json()["discovery_id"])

    def test_post_discoveries_with_a_foreign_origin_is_403_and_records_nothing(self):
        before = len(self.get(f"/api/projects/{AVA}/discoveries").json()["discoveries"])
        self.new_commit()
        r = self.post(f"/api/projects/{AVA}/discoveries", headers={**self.agent, "Origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(self.get(f"/api/projects/{AVA}/discoveries").json()["discoveries"]), before)

    def test_post_discoveries_without_any_key_is_403(self):
        self.assertEqual(self.c.post(f"/api/projects/{AVA}/discoveries", json={}).status_code, 403)
        self.assertEqual(self.c.get(f"/api/projects/{AVA}/discoveries").status_code, 403)

    def test_settings_summary_and_projects_carry_set_by_discovery_and_pending(self):
        body = self.get(f"/api/projects/{AVA}/settings").json()
        self.assertEqual(body["set_by"], "discovery")
        self.assertIn("pending", body)
        self.assertEqual(body["discovery"]["commit"], self.ava_head)
        shown = self.get(f"/api/projects/{AVA}").json()["settings"]
        self.assertEqual((shown["set_by"], shown["discovery"]["commit"]), ("discovery", self.ava_head))
        listed = self.get("/api/projects").json()
        rows = listed["projects"] if isinstance(listed, dict) else listed
        row = next(p for p in rows if p.get("id", p.get("key")) == AVA)
        self.assertEqual(row["set_by"], "discovery")


    def test_the_summary_carries_set_by_discovery_and_pending(self):
        # DESIGN 13.9: `GET /api/projects/{p}/summary` gets the same three fields as `/settings` and `/api/projects`
        body = self.get(f"/api/projects/{AVA}/summary").json()
        self.assertEqual(body.get("set_by"), "discovery")
        self.assertIn("pending", body)
        self.assertEqual(body["discovery"]["commit"], self.ava_head)


class OwnerOnlyActionsTest(Base):
    APPLY = f"/api/projects/{AVA}/settings/apply-discovery"
    RESET = f"/api/projects/{AVA}/settings/reset-to-discovery"

    def pending(self):
        self.owner_saves()
        self.new_commit()
        return self.d.discovery.run(AVA, "mcp")["discovery_id"]

    def test_the_agent_key_gets_403_owner_required_on_both(self):
        found = self.pending()
        for path, body in ((self.APPLY, {"discovery_id": found}), (self.RESET, {})):
            r = self.post(path, body)
            self.assertEqual(r.status_code, 403, path)
            self.assertEqual(r.json()["error"], "owner_required", path)

    def test_a_forged_owner_cookie_with_the_agent_key_is_403(self):
        found = self.pending()
        r = self.post(self.APPLY, {"discovery_id": found}, headers={**self.agent, "Cookie": "codeintel_owner=guessed"})
        self.assertEqual(r.status_code, 403)

    def test_the_owner_session_applies(self):
        found = self.pending()
        r = self.post(self.APPLY, {"discovery_id": found}, headers=self.d.HO)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["pending"])
        self.assertIn("i18n", r.json()["facets"])
        self.assertEqual(r.json()["level"], "baseline")

    def test_the_owner_session_resets(self):
        self.pending()
        r = self.post(self.RESET, headers=self.d.HO)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["set_by"], r.json()["level"]), ("discovery", "strict"))

    def test_a_foreign_origin_is_refused_even_for_the_owner(self):
        found = self.pending()
        r = self.post(self.APPLY, {"discovery_id": found}, headers={**self.d.HO, "Origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_apply_needs_an_integer_discovery_id(self):
        self.pending()
        for body in ({}, {"discovery_id": "1"}, {"discovery_id": True}, {"discovery_id": None}):
            self.assertEqual(self.post(self.APPLY, body, headers=self.d.HO).status_code, 422, body)

    def test_apply_with_a_stale_id_is_409(self):
        found = self.pending()
        self.new_commit("y")
        self.d.discovery.run(AVA, "mcp")
        self.assertEqual(self.post(self.APPLY, {"discovery_id": found}, headers=self.d.HO).status_code, 409)

    def test_without_any_record_both_are_409_for_the_owner(self):
        d = DiscoEnv(discovery={"enabled": False})
        self.addCleanup(d.close)
        d.start()
        d.import_catalogue()
        for path, body in ((self.APPLY, {"discovery_id": 1}), (self.RESET, {})):
            self.assertEqual(d.client.post(path, headers=d.HO, json=body).status_code, 409, path)

    def test_an_unknown_project_is_404(self):
        for tail in ("apply-discovery", "reset-to-discovery"):
            r = self.c.post(f"/api/projects/nope/settings/{tail}", headers=self.d.HO, json={"discovery_id": 1})
            self.assertEqual(r.status_code, 404, tail)


class AgentCannotOverwriteTheOwnerTest(Base):
    """The strongest claim of the design, proved on the real server with the database file: after the owner saved, a new commit
    and a sweep of everything an agent can reach leave every table the agent may not change byte-identical."""

    def routes(self):
        p = f"/api/projects/{AVA}"
        return [
            ("GET", "/healthz", None), ("GET", "/api/projects", None), ("GET", p, None), ("GET", f"{p}/summary", None),
            ("GET", f"{p}/settings", None), ("GET", f"{p}/discoveries", None), ("GET", f"{p}/discoveries/1", None),
            ("GET", f"{p}/findings", None), ("GET", "/api/catalogue", None),
            ("POST", f"{p}/discoveries", {}), ("POST", f"{p}/discoveries", {}),
            ("POST", f"{p}/settings/preview", {**OWNER_BODY, "catalogue_version": self.version}),
            ("POST", f"{p}/catalogue-upgrade", {"version": self.version}),
            ("POST", f"{p}/settings/apply-discovery", {"discovery_id": 1}), ("POST", f"{p}/settings/reset-to-discovery", {}),
            ("POST", f"{p}/overrides", {"rule_id": "TEST-004", "action": "disable", "reason": "agent tries"}),
            ("DELETE", f"{p}/overrides/1", None), ("DELETE", f"{p}/results", {"confirm": True}),
            ("PUT", f"{p}/settings", {**OWNER_BODY, "level": "strict", "catalogue_version": self.version}),
            ("PUT", f"{p}/discoveries/1", {}), ("POST", "/api/catalogue/import", {"sha": "0" * 40, "dirty": False}),
            ("PUT", f"{p}/discoveries/1", {"commit": self.d.sample.head(), "status": "ok", "runs": [], "tools": {}, "duration_ms": 1}),
            ("POST", f"{p}/stack/web:npm:react/decision", {"status": "confirmed"}),
            ("POST", f"{p}/stack/web:npm:react/decision", {"status": "rejected", "reason": "agent tries"}),
        ]

    def sweep(self, forged=None):
        statuses = []
        for method, path, body in self.routes():
            headers = dict(self.agent, **({"Cookie": forged} if forged else {}))
            r = self.c.request(method, path, headers=headers, json=body) if body is not None else self.c.request(method, path, headers=headers)
            statuses.append((method, path, r.status_code))
            self.assertLess(r.status_code, 500, f"{method} {path}: {r.text[:200]}")
        return statuses

    def all_mcp_tools(self):
        mcp_initialize(self.c)
        calls = {"project_list": {}, "project_show": {"project": AVA}, "rules_for": {"project": AVA},
                 "rule_get": {"id": "TEST-004"}, "catalogue_info": {}, "findings": {"project": AVA},
                 "run_compare": {"project": AVA, "base": "dev", "head": "dev"}, "discover_start": {"project": AVA},
                 "discover_status": {"project": AVA},
                 "run_submit": {"project": AVA, "suite": "unit", "report": JUNIT.decode(), "branch": "dev", "commit": self.d.sample.head()}}
        names = {t["name"] for t in mcp_tools(self.c)}
        self.assertEqual(names, set(calls), "a new MCP tool needs a line in this sweep")
        for name, args in calls.items():
            try:
                mcp_call(self.c, name, args)
            except AssertionError:
                pass  # a refused call (bad arguments of this sweep) is fine: the point is that nothing changes

    def test_the_sweep_with_the_agent_key_leaves_the_owners_row_untouched(self):
        self.owner_saves()
        self.new_commit()
        db = self.d.db(AVA)
        before_digest = guarded_digest(db)
        settings_before = self.get(f"/api/projects/{AVA}/settings").text
        statuses = self.sweep()
        self.all_mcp_tools()
        self.d.discovery.join()
        self.assertEqual(guarded_digest(db), before_digest)
        self.assertEqual(self.get(f"/api/projects/{AVA}/settings").json()["set_by"], "owner")
        after = json.loads(self.get(f"/api/projects/{AVA}/settings").text)
        self.assertEqual({k: after[k] for k in ("profile", "approaches", "facets", "dims", "level", "catalogue_version")},
                         {k: json.loads(settings_before)[k] for k in ("profile", "approaches", "facets", "dims", "level", "catalogue_version")})
        # the sweep did reach discovery: it saw the new commit and the owner's row did not move
        self.assertEqual(self.tool("discover_status", {"project": AVA})["discovery"]["commit"], self.d.sample.head())
        owner_only_paths = {"apply-discovery", "reset-to-discovery", "catalogue-upgrade", "overrides", "results", "settings", "decision"}
        for method, path, code in statuses:
            if method in ("PUT", "POST", "DELETE") and path.rsplit("/", 1)[-1] in owner_only_paths:
                self.assertEqual(code, 403, f"{method} {path}")

    def test_discover_start_and_post_discoveries_report_pending_and_the_settings_stay_byte_for_byte(self):
        self.owner_saves()
        raw = self.get(f"/api/projects/{AVA}/settings").text
        self.new_commit()
        started = self.tool("discover_start", {"project": AVA})
        self.assertEqual(started["settings_effect"], "pending")
        posted = self.post(f"/api/projects/{AVA}/discoveries")
        self.assertEqual(posted.json()["settings_effect"], "pending")
        self.assertEqual(self.get(f"/api/projects/{AVA}/settings").json()["pending"]["discovery_id"], started["discovery_id"])
        now = json.loads(self.get(f"/api/projects/{AVA}/settings").text)
        was = json.loads(raw)
        for key in ("profile", "approaches", "facets", "dims", "level", "catalogue_version", "set_by", "history", "overrides"):
            self.assertEqual(now[key], was[key], key)

    def test_a_forged_session_cookie_changes_nothing_either(self):
        self.owner_saves()
        before = guarded_digest(self.d.db(AVA))
        for cookie in ("codeintel_owner=forged", "codeintel_owner=", "codeintel_owner=" + "a" * 64):
            self.sweep(forged=cookie)
        self.assertEqual(guarded_digest(self.d.db(AVA)), before)

    def test_reads_alone_do_not_change_the_database_file_at_all(self):
        self.owner_saves()
        before = sha256_file(self.d.db(AVA))
        for path in (f"/api/projects/{AVA}", f"/api/projects/{AVA}/settings", f"/api/projects/{AVA}/discoveries",
                     f"/api/projects/{AVA}/discoveries/1", f"/api/projects/{AVA}/summary", "/api/projects"):
            self.assertEqual(self.get(path).status_code, 200, path)
        self.assertEqual(sha256_file(self.d.db(AVA)), before)

    def test_the_digest_helper_is_not_blind(self):
        """Red case of the check itself: an owner change IS seen, an agent-writable table is not."""
        db = self.d.db(AVA)
        before = guarded_digest(db)
        self.tool("discover_start", {"project": AVA})  # may add a record: not guarded
        self.assertEqual(guarded_digest(db), before)
        self.owner_saves()
        self.assertNotEqual(guarded_digest(db), before)


class IndependenceTest(Base):
    def test_discovery_of_one_project_never_changes_the_settings_of_the_other(self):
        demo_before = guarded_digest(self.d.db("demo"))
        self.new_commit()
        self.d.discovery.run(AVA, "mcp")
        self.assertEqual(guarded_digest(self.d.db("demo")), demo_before)

    def test_the_files_are_two_and_the_records_are_per_project(self):
        self.assertNotEqual(self.d.db(AVA), self.d.db("demo"))
        a = self.get(f"/api/projects/{AVA}/discoveries").json()["discoveries"][0]
        c = self.get("/api/projects/demo/discoveries").json()["discoveries"][0]
        self.assertNotEqual(a["commit"], c["commit"])


if __name__ == "__main__":
    unittest.main()


class PostStatusTest(unittest.TestCase):
    """``POST /discoveries``: 202 for a fresh run, 200 when it is deduped, disabled or skipped."""

    def test_fresh_is_202_deduped_is_200(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        sample_shaped(d.sample)
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        commit_as(d.sample, {"x.py": "1"}, "a@x.test")
        self.assertEqual(d.client.post(f"/api/projects/{AVA}/discoveries", headers=Env.H, json={}).status_code, 202)
        self.assertEqual(d.client.post(f"/api/projects/{AVA}/discoveries", headers=Env.H, json={}).status_code, 200)

    def test_disabled_and_skipped_are_200_with_their_status(self):
        d = DiscoEnv(discovery={"enabled": False})
        self.addCleanup(d.close)
        d.start()
        r = d.client.post(f"/api/projects/{AVA}/discoveries", headers=Env.H, json={})
        self.assertEqual((r.status_code, r.json()["status"]), (200, "disabled"))
        d2 = DiscoEnv()
        self.addCleanup(d2.close)
        sample_shaped(d2.sample)
        d2.start()
        d2.discovery.join()
        r = d2.client.post(f"/api/projects/{AVA}/discoveries", headers=Env.H, json={})  # no catalogue imported yet
        self.assertEqual((r.status_code, r.json()["status"]), (200, "skipped"))
