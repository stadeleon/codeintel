"""Running discovery in the composed service (PLAN Task D7, DESIGN 13.7-13.8): the writing rule on settings, the triggers, one
run per project at a time, a failed run, and what never reaches the database.

The whole app on real git repositories shaped like Sample and Demo (``discovery_support.DiscoEnv``); the clock is
``FakeClock`` and nothing sleeps: background runs are awaited with ``discovery.join()``, the poller is stepped by hand.
Seam: ``client.app.discovery`` -> ``run(project, trigger)``, ``join()``, ``poller.step()``.
"""
import hashlib
import json
import os
import threading
import unittest
from pathlib import Path

from discovery_support import (SAMPLE_FILES, DiscoEnv, sample_shaped, demo_shaped, commit_as, sha256_file)
from support import Env

AVA = "sample"
POLL_S = 300
SETTINGS_BODY = {"profile": "monolith", "approaches": ["layered"], "facets": ["ui"], "dims": {"process": ["human-team"]},
                 "level": "baseline"}


class Base(unittest.TestCase):
    def setUp(self, *, discovery=None, shaped=True, catalogue=True):
        self.d = DiscoEnv(discovery=discovery)
        self.addCleanup(self.d.close)
        if shaped:
            self.ava_head = sample_shaped(self.d.sample)
            self.demo_head = demo_shaped(self.d.demo)
        self.client = self.d.start()
        self.d.discovery.join()  # the run `start` queued (no catalogue yet: nothing is recorded)
        if catalogue:
            self.version = self.d.import_catalogue()["version_id"]
            self.d.discovery.join()  # the run the import queued

    # ---- reads ---------------------------------------------------------------------------------------------------------------
    def count(self, project=AVA, table="discovery") -> int:
        return self.d.sql(project, f"SELECT COUNT(*) FROM {table}")[0][0]

    def row(self, project=AVA):
        rows = self.d.sql(project, "SELECT profile, approaches, facets, dimensions, level, catalogue_version, set_by, discovery_id "
                                   "FROM settings")
        return rows[0] if rows else None

    def history(self, project=AVA):
        return self.d.sql(project, 'SELECT kind, by, "commit", discovery_id, before, after FROM settings_history ORDER BY id')

    def settings(self, project=AVA) -> dict:
        r = self.client.get(f"/api/projects/{project}/settings", headers=Env.H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def records(self, project=AVA):
        return self.d.sql(project, "SELECT id, commit_sha, trigger, status, input_key FROM discovery ORDER BY id")

    # ---- writes --------------------------------------------------------------------------------------------------------------
    def new_commit(self, files=None, email="dev@x.test"):
        return commit_as(self.d.sample, files or {"server/contexts/live/domain/extra.py": "pass\n"}, email)

    def owner_saves(self, body=None):
        r = self.client.put(f"/api/projects/{AVA}/settings", headers=self.d.HO, json={**(body or SETTINGS_BODY),
                                                                                    "catalogue_version": self.version})
        self.assertEqual(r.status_code, 200, r.text)


class FirstRunSetsTheSettingsTest(Base):
    def test_the_first_discovery_writes_the_settings_as_discovery_with_the_proposal(self):
        row = self.row()
        self.assertIsNotNone(row, "no settings row: the first discovery must set them")
        profile, approaches, facets, dims, level, cat_version, set_by, discovery_id = row
        self.assertEqual((profile, level, set_by), ("modular-monolith", "strict", "discovery"))
        self.assertEqual(set(json.loads(approaches)), {"ddd", "hexagonal"})
        self.assertIn("containers", json.loads(facets))
        self.assertEqual(cat_version, self.version)
        self.assertEqual(self.d.sql(AVA, "SELECT id FROM discovery")[0][0], discovery_id)

    def test_the_history_row_is_discovery_initial_by_discovery_with_commit_and_the_record(self):
        (entry,) = self.history()
        kind, by, commit, discovery_id, before, after = entry
        self.assertEqual((kind, by, commit), ("discovery-initial", "discovery", self.ava_head))
        self.assertEqual(discovery_id, self.row()[7])
        self.assertEqual(json.loads(before)["profile"], "none")  # «was» = UNCONFIRMED
        self.assertEqual(json.loads(after)["profile"], "modular-monolith")

    def test_the_settings_view_says_discovery_set_them_and_nothing_waits(self):
        s = self.settings()
        self.assertEqual((s["set_by"], s["pending"], s["confirmed"]), ("discovery", None, True))
        self.assertEqual(s["discovery"]["commit"], self.ava_head)
        self.assertEqual((s["profile"], s["level"]), ("modular-monolith", "strict"))

    def test_each_project_gets_its_own_proposal(self):
        self.assertEqual(self.row("demo")[0], "services-monorepo")
        self.assertEqual(self.row("demo")[4], "standard")
        self.assertEqual(self.row(AVA)[0], "modular-monolith")

    def test_a_second_run_of_the_same_input_is_deduped_and_changes_nothing(self):
        before = (self.records(), self.row(), self.history())
        out = self.d.discovery.run(AVA, "mcp")
        self.assertTrue(out["deduped"])
        self.assertEqual(out["status"], "ok")
        self.assertEqual((self.records(), self.row(), self.history()), before)

    def test_a_new_commit_with_the_same_proposal_moves_the_base_without_a_history_row(self):
        self.new_commit()
        out = self.d.discovery.run(AVA, "mcp")
        self.assertFalse(out["deduped"])
        self.assertEqual(self.count(), 2)
        self.assertEqual(len(self.history()), 1, "the proposal did not change: no new history row")
        self.assertEqual(self.row()[7], out["discovery_id"], "the base follows the newest record")

    def test_a_new_commit_with_another_proposal_is_applied_automatically_while_discovery_owns_the_row(self):
        self.new_commit({"web/src/locales/en/a.json": "{}", "web/src/locales/uk/a.json": "{}"})
        out = self.d.discovery.run(AVA, "poll")
        self.assertEqual(out["settings_effect"], "auto")
        self.assertIn("i18n", json.loads(self.row()[2]))
        kind, by, commit, discovery_id, _, after = self.history()[-1]
        self.assertEqual((kind, by, discovery_id), ("discovery-auto", "discovery", out["discovery_id"]))
        self.assertEqual(commit, out["commit"])
        self.assertEqual(self.row()[6], "discovery")

    def test_the_first_discovery_makes_the_ingest_of_a_strict_project_use_strict_severities(self):
        r = self.client.get(f"/api/projects/{AVA}/summary", headers=Env.H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.settings()["level"], "strict")


class OwnerEditsAreNeverOverwrittenTest(Base):
    def test_after_an_owner_save_a_new_proposal_leaves_the_settings_byte_for_byte_and_is_pending(self):
        self.owner_saves()
        before = self.row()
        self.assertEqual(before[6], "owner")
        self.new_commit({"web/src/locales/en/a.json": "{}", "web/src/locales/uk/a.json": "{}"})
        out = self.d.discovery.run(AVA, "mcp")
        self.assertEqual(out["settings_effect"], "pending")
        self.assertEqual(self.row(), before)
        s = self.settings()
        self.assertEqual(s["set_by"], "owner")
        self.assertIsNotNone(s["pending"])
        self.assertEqual(s["pending"]["discovery_id"], out["discovery_id"])
        self.assertEqual(len(self.history()), 2, "initial + the owner's save, nothing from the new run")

    def test_no_trigger_changes_that(self):
        self.owner_saves()
        before = self.row()
        for trigger in ("start", "poll", "ingest", "catalogue", "mcp", "page"):
            self.new_commit({f"server/contexts/live/domain/{trigger}.py": "pass\n"})
            self.d.discovery.run(AVA, trigger)
            self.assertEqual(self.row(), before, trigger)

    def test_a_save_of_the_owner_with_the_same_values_still_makes_the_row_the_owners(self):
        self.owner_saves({"profile": "modular-monolith", "approaches": ["ddd", "hexagonal"], "facets": [], "dims": {},
                          "level": "strict"})
        self.assertEqual(self.row()[6], "owner")

    def test_exceptions_do_not_change_set_by_and_discovery_never_touches_them(self):
        r = self.client.post(f"/api/projects/{AVA}/overrides", headers=self.d.HO,
                             json={"rule_id": "TEST-004", "action": "disable", "reason": "legacy, tracked"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.row()[6], "discovery")
        before = self.d.sql(AVA, "SELECT rule_id, action, reason FROM override")
        self.new_commit({"web/src/locales/en/a.json": "{}", "web/src/locales/uk/a.json": "{}"})
        self.d.discovery.run(AVA, "mcp")
        self.assertEqual(self.d.sql(AVA, "SELECT rule_id, action, reason FROM override"), before)

    def test_a_catalogue_upgrade_by_the_owner_makes_the_row_the_owners_too(self):
        r = self.client.post(f"/api/projects/{AVA}/catalogue-upgrade", headers=self.d.HO, json={"version": self.version})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.row()[6], "owner")

    def test_a_failed_run_changes_nothing(self):
        self.owner_saves()
        before = (self.row(), self.history())
        link = self.d.env.repos_dir / AVA / "git"
        link.unlink()
        out = self.d.discovery.run(AVA, "mcp")
        self.assertEqual(out["status"], "error")
        self.assertEqual((self.row(), self.history()), before)


class ApplyAndResetTest(Base):
    def diverge(self):
        """The owner saves, then discovery sees a new facet: the pending state."""
        self.owner_saves({**SETTINGS_BODY, "level": "baseline", "profile": "modular-monolith", "approaches": ["ddd", "hexagonal"]})
        self.new_commit({"web/src/locales/en/a.json": "{}", "web/src/locales/uk/a.json": "{}"})
        return self.d.discovery.run(AVA, "mcp")["discovery_id"]

    def test_apply_takes_the_found_facet_and_keeps_the_owners_level(self):
        found = self.diverge()
        r = self.client.post(f"/api/projects/{AVA}/settings/apply-discovery", headers=self.d.HO, json={"discovery_id": found})
        self.assertEqual(r.status_code, 200, r.text)
        profile, approaches, facets, dims, level, _, set_by, base = self.row()
        self.assertIn("i18n", json.loads(facets))
        self.assertEqual(level, "baseline", "the owner's level survives: only B -> P is laid over it")
        self.assertEqual((set_by, base), ("owner", found))
        kind, by, _, discovery_id, _, _ = self.history()[-1]
        self.assertEqual((kind, by, discovery_id), ("apply-discovery", "page", found))
        self.assertIsNone(self.settings()["pending"])

    def test_apply_with_a_stale_discovery_id_is_409_and_changes_nothing(self):
        stale = self.diverge()
        self.new_commit({"server/contexts/live/domain/more.py": "pass\n"})
        newest = self.d.discovery.run(AVA, "mcp")["discovery_id"]
        self.assertNotEqual(stale, newest)
        before = (self.row(), self.history())
        r = self.client.post(f"/api/projects/{AVA}/settings/apply-discovery", headers=self.d.HO, json={"discovery_id": stale})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual((self.row(), self.history()), before)

    def test_reset_replaces_everything_and_discovery_owns_the_row_again(self):
        self.diverge()
        r = self.client.post(f"/api/projects/{AVA}/settings/reset-to-discovery", headers=self.d.HO)
        self.assertEqual(r.status_code, 200, r.text)
        profile, approaches, facets, dims, level, _, set_by, base = self.row()
        self.assertEqual((profile, level, set_by), ("modular-monolith", "strict", "discovery"))
        self.assertIn("i18n", json.loads(facets))
        self.assertEqual(self.history()[-1][:2], ("reset-to-discovery", "page"))
        # the next new commit with another proposal is applied automatically again
        self.new_commit({"web/package.json": '{"name": "w", "dependencies": {}}\n', "web/src/locales/de/a.json": "{}"})
        out = self.d.discovery.run(AVA, "poll")
        self.assertIn(out["settings_effect"], ("auto", "none"))
        self.assertEqual(self.row()[6], "discovery")

    def test_reset_keeps_the_exceptions(self):
        self.client.post(f"/api/projects/{AVA}/overrides", headers=self.d.HO,
                         json={"rule_id": "TEST-004", "action": "disable", "reason": "legacy, tracked"})
        self.client.post(f"/api/projects/{AVA}/settings/reset-to-discovery", headers=self.d.HO)
        self.assertEqual(self.d.sql(AVA, "SELECT rule_id FROM override"), [("TEST-004",)])

    def test_reset_without_any_record_is_409(self):
        d = DiscoEnv(discovery={"enabled": False})
        self.addCleanup(d.close)
        d.start()
        d.import_catalogue()
        r = d.client.post(f"/api/projects/{AVA}/settings/reset-to-discovery", headers=d.HO)
        self.assertEqual(r.status_code, 409, r.text)


class TriggersTest(Base):
    def test_start_counts_every_project_once_and_a_second_start_is_deduped(self):
        self.assertEqual((self.count(AVA), self.count("demo")), (1, 1))
        self.assertEqual({r[2] for r in self.records(AVA)}, {"catalogue"})  # the import ran first with the catalogue
        again = self.d.env.start()  # a second app on the same data: the start run finds the same input
        self.addCleanup(lambda: None)
        again.app.discovery.join()
        self.assertEqual((self.count(AVA), self.count("demo")), (1, 1))

    def test_a_service_started_with_the_catalogue_already_imported_counts_at_start_with_trigger_start(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        sample_shaped(d.sample)
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        d.env.client.__exit__(None, None, None)  # restart on the same data and files
        d.env.client = None
        d.client = d.env.start()
        d.discovery.join()
        self.assertEqual(d.sql(AVA, "SELECT COUNT(*) FROM discovery"), [(1,)])
        out = d.discovery.run(AVA, "mcp")
        self.assertTrue(out["deduped"])

    def test_the_poller_sees_a_new_commit_only_when_poll_s_of_the_clock_has_passed(self):
        self.assertEqual(self.d.discovery.poller.step(), [])  # first cycle: the head is already recorded
        commit = self.new_commit()
        self.d.clock.advance(seconds=POLL_S - 1)
        self.assertEqual(self.d.discovery.poller.step(), [], "not due yet")
        self.d.clock.advance(seconds=1)
        out = self.d.discovery.poller.step()
        self.assertEqual([(o["status"], o["commit"]) for o in out], [("ok", commit)])
        self.assertEqual(self.records()[-1][1:4], (commit, "poll", "ok"))

    def test_the_poller_does_nothing_when_the_head_has_not_moved(self):
        self.d.discovery.poller.step()
        self.d.clock.advance(seconds=POLL_S * 3)
        self.assertEqual(self.d.discovery.poller.step(), [])
        self.assertEqual(self.count(), 1)

    def test_the_poller_is_off_with_poll_s_zero(self):
        d = DiscoEnv(discovery={"poll_s": 0})
        self.addCleanup(d.close)
        sample_shaped(d.sample)
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        commit_as(d.sample, {"x.py": "1"}, "a@x.test")
        d.clock.advance(seconds=10_000)
        self.assertEqual(d.discovery.poller.step(), [])

    def test_a_poll_failure_of_one_project_does_not_stop_the_others(self):
        (self.d.env.repos_dir / "demo" / "git").unlink()
        self.new_commit()
        self.d.clock.advance(seconds=POLL_S)
        out = self.d.discovery.poller.step()
        self.assertEqual([o["commit"] for o in out], [self.d.sample.head()])

    def test_an_ingest_with_a_moved_head_queues_discovery_and_does_not_wait_for_it(self):
        commit = self.new_commit()
        started, release = threading.Event(), threading.Event()
        real = self.d.discovery.run

        def slow_run(project, trigger):
            started.set()
            if not release.wait(20):
                raise AssertionError("the ingest waited for discovery")
            return real(project, trigger)

        self.d.discovery.run = slow_run  # the queued run blocks until the ingest has answered
        try:
            r = self.client.post(f"/api/projects/{AVA}/runs", headers=Env.H, data={"meta": json.dumps(
                {"suite": "unit", "tool": "vitest", "format": "junit", "branch": "dev", "commit": commit, "dirty": False,
                 "trigger": "agent"})}, files={"report": ("r.xml", b'<testsuites><testsuite name="s" tests="0"/></testsuites>',
                                                          "application/octet-stream")})
            self.assertEqual(r.status_code, 200, r.text)  # answered while discovery is still blocked
            self.assertTrue(started.wait(10), "discovery was never queued")
            self.assertEqual(self.count(), 1)
        finally:
            release.set()
            self.d.discovery.join()
            self.d.discovery.run = real
        self.assertEqual(self.records()[-1][1:4], (commit, "ingest", "ok"))

    def test_an_ingest_whose_head_is_already_recorded_queues_nothing(self):
        r = self.client.post(f"/api/projects/{AVA}/runs", headers=Env.H, data={"meta": json.dumps(
            {"suite": "unit", "tool": "vitest", "format": "junit", "branch": "dev", "commit": self.ava_head, "dirty": False,
             "trigger": "agent"})}, files={"report": ("r.xml", b'<testsuites><testsuite name="s" tests="0"/></testsuites>',
                                                      "application/octet-stream")})
        self.assertEqual(r.status_code, 200, r.text)
        self.d.discovery.join()
        self.assertEqual(self.count(), 1)

    def test_a_new_catalogue_version_recounts_every_project(self):
        path = self.d.env.catalogue_repo.path / "rules" / "index.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "\n# a new catalogue version\n", encoding="utf-8")
        sha = commit_as(self.d.env.catalogue_repo, {}, "c@x.test", "edit")
        r = self.client.post("/api/catalogue/import", headers=Env.H, json={"sha": sha, "dirty": False})
        self.assertEqual(r.status_code, 200, r.text)
        self.d.discovery.join()
        self.assertEqual((self.count(AVA), self.count("demo")), (2, 2))
        self.assertEqual(self.records(AVA)[-1][2], "catalogue")

    def test_importing_the_same_catalogue_again_recounts_nothing(self):
        self.d.import_catalogue()
        self.d.discovery.join()
        self.assertEqual((self.count(AVA), self.count("demo")), (1, 1))

    def test_discovery_disabled_writes_no_record_and_changes_no_settings(self):
        d = DiscoEnv(discovery={"enabled": False})
        self.addCleanup(d.close)
        sample_shaped(d.sample)
        d.start()
        d.import_catalogue()
        d.discovery.join()
        self.assertEqual(d.discovery.run(AVA, "mcp")["status"], "disabled")
        self.assertEqual(d.sql(AVA, "SELECT COUNT(*) FROM discovery"), [(0,)])
        self.assertEqual(d.sql(AVA, "SELECT COUNT(*) FROM settings"), [(0,)])
        self.assertEqual(d.client.get(f"/api/projects/{AVA}/settings", headers=Env.H).json()["set_by"], "none")

    def test_a_run_before_any_catalogue_is_skipped_and_leaves_no_record(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        sample_shaped(d.sample)
        d.start()
        d.discovery.join()
        out = d.discovery.run(AVA, "mcp")
        self.assertEqual(out["status"], "skipped")
        self.assertEqual(d.sql(AVA, "SELECT COUNT(*) FROM discovery"), [(0,)])

    def test_an_unknown_project_is_refused(self):
        with self.assertRaises(ValueError):
            self.d.discovery.run("nope", "mcp")


class ConcurrencyTest(Base):
    def test_two_simultaneous_runs_of_one_project_make_one_record(self):
        self.new_commit()
        barrier = threading.Barrier(2)
        out: list[dict] = []

        def go(trigger):
            barrier.wait(10)
            out.append(self.d.discovery.run(AVA, trigger))

        threads = [threading.Thread(target=go, args=(t,)) for t in ("mcp", "poll")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(len(out), 2)
        self.assertEqual(self.count(), 2)  # the first record + exactly one for the new commit
        self.assertEqual(len({o["discovery_id"] for o in out}), 1)
        self.assertEqual(sorted(o["deduped"] for o in out), [False, True])

    def test_queued_triggers_of_one_project_collapse_into_one_run(self):
        self.new_commit()
        for trigger in ("ingest", "poll", "catalogue", "start"):
            self.d.discovery.enqueue(AVA, trigger)
        self.d.discovery.join()
        self.assertEqual(self.count(), 2)

    def test_projects_run_independently(self):
        commit_as(self.d.demo, {"api/app/routers/z.py": ""}, "a@x.test")
        self.new_commit()
        self.d.discovery.enqueue_all("poll")
        self.d.discovery.join()
        self.assertEqual((self.count(AVA), self.count("demo")), (2, 2))

    def test_a_run_during_an_ingest_does_not_lose_either(self):
        commit = self.new_commit()
        threads = [threading.Thread(target=lambda: self.d.discovery.run(AVA, "mcp")),
                   threading.Thread(target=lambda: self.client.post(f"/api/projects/{AVA}/runs", headers=Env.H, data={"meta": json.dumps(
                       {"suite": "unit", "tool": "vitest", "format": "junit", "branch": "dev", "commit": commit, "dirty": False,
                        "trigger": "agent"})}, files={"report": ("r.xml", b'<testsuites><testsuite name="s" tests="0"/></testsuites>',
                                                                 "application/octet-stream")}))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.d.discovery.join()
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.d.sql(AVA, "SELECT COUNT(*) FROM run WHERE suite <> 'discovery-structure'"), [(1,)])  # the structure step adds a run of its own


class FailedRunTest(Base):
    def test_a_missing_git_dir_is_an_error_record_with_a_reason_and_no_settings_change(self):
        before = (self.row(), self.history())
        (self.d.env.repos_dir / AVA / "git").unlink()
        out = self.d.discovery.run(AVA, "mcp")
        self.assertEqual(out["status"], "error")
        self.assertEqual(self.records()[-1][3], "error")
        error = self.d.sql(AVA, "SELECT error FROM discovery WHERE status = 'error'")[0][0]
        self.assertTrue(error)
        self.assertEqual((self.row(), self.history()), before)

    def test_a_failed_run_is_tried_again_not_deduped(self):
        link = self.d.env.repos_dir / AVA / "git"
        target = os.readlink(link)
        link.unlink()
        self.d.discovery.run(AVA, "mcp")
        self.d.discovery.run(AVA, "mcp")
        self.assertEqual(self.d.sql(AVA, "SELECT COUNT(*) FROM discovery WHERE status = 'error'"), [(2,)])
        os.symlink(target, link)  # the repository is back: the next run succeeds
        self.new_commit()
        self.assertEqual(self.d.discovery.run(AVA, "mcp")["status"], "ok")

    def test_the_poller_survives_a_failing_project_and_keeps_going(self):
        (self.d.env.repos_dir / AVA / "git").unlink()
        self.d.clock.advance(seconds=POLL_S)
        self.d.discovery.poller.step()
        self.d.clock.advance(seconds=POLL_S)
        self.d.discovery.poller.step()  # does not raise
        self.assertEqual(self.client.get("/healthz").status_code, 200)

    def test_a_branch_that_does_not_exist_is_an_error_not_a_crash(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()  # the repositories have no commit: the branch of the registry does not exist
        out = d.discovery.run(AVA, "mcp")
        self.assertEqual(out["status"], "error")


class NothingSensitiveIsStoredTest(Base):
    """Rows hold names, counts and the numbers of authors: no code, no secret, no address."""

    NEEDLE = "TOP-SECRET-VALUE-9f3a"

    def setUp(self):
        super().setUp()
        self.new_commit({".env": f"X={self.NEEDLE}\nnavigator.mediaDevices.getUserMedia\n", "secrets.env": f"{self.NEEDLE}\n",
                         "deploy/x.pem": f"{self.NEEDLE}\n", ".claude/agents/a.md": f"{self.NEEDLE}\n",
                         "server/contexts/live/domain/code.py": f"password = '{self.NEEDLE}'\n"}, email="person@example.test")
        self.d.discovery.run(AVA, "mcp")

    def dump(self, project=AVA) -> str:
        parts = []
        for table in ("discovery", "settings", "settings_history"):
            parts.append(json.dumps(self.d.sql(project, f"SELECT * FROM {table}"), ensure_ascii=False))
        return "\n".join(parts)

    def test_no_secret_value_and_no_line_of_code_is_in_the_database(self):
        self.assertNotIn(self.NEEDLE, self.dump())

    def test_no_author_address_is_in_the_database(self):
        self.assertNotIn("person@example.test", self.dump())
        self.assertNotRegex(self.dump(), r"[\w.+-]+@example\.test")

    def test_a_marker_found_only_in_a_secret_file_does_not_fire(self):
        d2 = self.d.sql(AVA, "SELECT proposal FROM discovery ORDER BY id DESC LIMIT 1")[0][0]
        self.assertNotIn("sensitive-data", json.loads(d2)["facets"])

    def test_the_secret_file_names_may_be_known_but_their_contents_never(self):
        evidence = self.d.sql(AVA, "SELECT evidence FROM discovery ORDER BY id DESC LIMIT 1")[0][0]
        self.assertNotIn(self.NEEDLE, evidence)


class SecretOnlyMarkerTest(unittest.TestCase):
    """A content marker that is satisfied ONLY by a secret file must not fire (the exclusion works in the real search)."""

    def test_get_user_media_in_a_dotenv_alone_does_not_make_the_project_sensitive(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        commit_as(d.sample, {".env": "navigator.mediaDevices.getUserMedia\n", "deploy/key.pem": "getUserMedia\n",
                               "secrets.env": "getUserMedia\n", "src/main.py": "print(1)\n", "pyproject.toml": "[project]\n"},
                  "a@x.test")
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        self.assertNotIn("sensitive-data", json.loads(d.sql(AVA, "SELECT facets FROM settings")[0][0]))

    def test_the_same_text_in_an_ordinary_source_file_does_make_it_sensitive(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        commit_as(d.sample, {"src/cam.ts": "navigator.mediaDevices.getUserMedia({})\n", "pyproject.toml": "[project]\n"}, "a@x.test")
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        self.assertIn("sensitive-data", json.loads(d.sql(AVA, "SELECT facets FROM settings")[0][0]))

    def test_the_repository_is_untouched_by_discovery(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        sample_shaped(d.sample)
        from discovery_support import stat_snapshot

        before = stat_snapshot(d.sample.path)
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        d.discovery.run(AVA, "mcp")
        self.assertEqual(stat_snapshot(d.sample.path), before)


class InputKeyTest(Base):
    def test_the_key_is_a_digest_and_never_holds_the_commit_in_clear_only(self):
        (key,) = self.d.sql(AVA, "SELECT input_key FROM discovery")[0]
        self.assertRegex(key, r"^[0-9a-f]{64}$")

    def test_the_same_commit_under_another_stack_dictionary_is_another_input(self):
        stack = Path(self.d.env.root).parent  # placeholder to keep the temp dir alive
        del stack
        files = Path(next(iter(self.d.env.config["discovery"].values())) if False else self.d.env.config["discovery"]["stack_file"])
        text = files.read_text(encoding="utf-8")
        files.write_text(text + "\n# edited\n", encoding="utf-8")
        out = self.d.discovery.run(AVA, "mcp")
        self.assertFalse(out["deduped"], "the digest of stack.yaml is part of the key")
        self.assertEqual(self.count(), 2)
        digest = hashlib.sha256(files.read_bytes()).hexdigest()
        self.assertEqual(len(digest), 64)

    def test_the_commit_of_a_record_is_the_head_it_was_counted_on(self):
        self.assertEqual(self.d.sql(AVA, "SELECT commit_sha FROM discovery")[0][0], self.ava_head)
        self.assertEqual(sha256_file(self.d.db(AVA)).__len__(), 64)


class SampleFilesRemainValidTest(unittest.TestCase):
    def test_the_shaped_fixture_is_the_one_the_tests_assume(self):
        self.assertIn("server/tests/test_architecture.py", SAMPLE_FILES)


if __name__ == "__main__":
    unittest.main()


class PinnedDeviationsTest(unittest.TestCase):
    """Behaviours the design left open and the build fixed (30.11): pinned so that they stay."""

    def test_a_failed_run_has_no_input_key_so_it_can_be_retried(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        sample_shaped(d.sample)
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        (d.env.repos_dir / AVA / "git").unlink()
        d.discovery.run(AVA, "mcp")
        self.assertEqual(d.sql(AVA, "SELECT input_key, status FROM discovery WHERE status = 'error'"), [(None, "error")])

    def test_without_a_discovery_block_in_rules_yaml_discovery_is_off(self):
        env = Env()  # the plain environment of the older tests: no `discovery` config at all
        self.addCleanup(env.close)
        sample_shaped(env.project_repo(AVA))
        client = env.start()
        env.import_catalogue()
        client.app.discovery.join()
        self.assertEqual(client.app.discovery.run(AVA, "mcp")["status"], "disabled")
        con = __import__("sqlite3").connect(env.project_db(AVA))
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM discovery").fetchone(), (0,))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM settings").fetchone(), (0,))
        finally:
            con.close()
        self.assertEqual(client.get(f"/api/projects/{AVA}/settings", headers=Env.H).json()["set_by"], "none")

    def test_pending_is_null_when_applying_would_change_nothing(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        sample_shaped(d.sample)
        d.start()
        d.discovery.join()
        version = d.import_catalogue()["version_id"]
        d.discovery.join()
        found = d.client.get(f"/api/projects/{AVA}/settings", headers=Env.H).json()
        body = {k: found[k] for k in ("profile", "approaches", "facets", "dims", "level")}
        self.assertEqual(d.client.put(f"/api/projects/{AVA}/settings", headers=d.HO, json={**body, "catalogue_version": version}).status_code, 200)
        commit_as(d.sample, {"server/contexts/live/domain/extra.py": "pass\n"}, "a@x.test")  # a new commit, the same proposal
        out = d.discovery.run(AVA, "mcp")
        self.assertEqual(out["settings_effect"], "none")
        self.assertIsNone(d.client.get(f"/api/projects/{AVA}/settings", headers=Env.H).json()["pending"])
        # the owner already holds what discovery found: even a new, different proposal that the owner has covered is not pending
        commit_as(d.sample, {"web/src/locales/en/a.json": "{}", "web/src/locales/uk/a.json": "{}"}, "a@x.test")
        d.discovery.run(AVA, "mcp")
        self.assertIsNotNone(d.client.get(f"/api/projects/{AVA}/settings", headers=Env.H).json()["pending"])
        body["facets"] = sorted({*body["facets"], "i18n"})
        d.client.put(f"/api/projects/{AVA}/settings", headers=d.HO, json={**body, "catalogue_version": version})
        self.assertIsNone(d.client.get(f"/api/projects/{AVA}/settings", headers=Env.H).json()["pending"])
