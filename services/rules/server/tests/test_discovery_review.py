"""Four defects of the review of the discovery build (each fails on f420621 and must pass after the fix), pinned on the whole service
with real git repositories (``discovery_support.DiscoEnv``).  Nothing sleeps; the race is an explicit interleaving, not a timing.

1. a deduped run must still bring the settings to that record when discovery owns the row (head A -> B -> back to A);
2. an owner's reset that raced a discovery of a newer commit must end on the NEWEST record;
3. the retry cap must hold when the failure is a catalogue lookup, so the error record must carry the head;
4. ``apply-discovery`` with nothing to apply is a refusal (409) that writes nothing and does not move the base.
"""
import json
import unittest

from discovery_support import DiscoEnv, sample_shaped, commit_as
from support import Env, git

AVA = "sample"
LOCALES = {"web/src/locales/en/a.json": "{}", "web/src/locales/uk/a.json": "{}"}
POLL_S = 300


class Base(unittest.TestCase):
    def setUp(self, *, discovery=None):
        self.d = DiscoEnv(discovery=discovery)
        self.addCleanup(self.d.close)
        self.head_a = sample_shaped(self.d.sample)
        self.client = self.d.start()
        self.d.discovery.join()
        self.version = self.d.import_catalogue()["version_id"]
        self.d.discovery.join()

    def row(self):
        r = self.d.sql(AVA, "SELECT profile, approaches, facets, dimensions, level, set_by, discovery_id FROM settings")
        return r[0] if r else None

    def proposal(self, record_id):
        return json.loads(self.d.sql(AVA, "SELECT proposal FROM discovery WHERE id = ?", record_id)[0][0])

    def settings_as_proposal(self):
        profile, approaches, facets, dims, level, _, _ = self.row()
        return {"profile": profile, "approaches": sorted(json.loads(approaches)), "facets": sorted(json.loads(facets)),
                "dims": {k: sorted(v) for k, v in json.loads(dims).items() if v}, "level": level}

    @staticmethod
    def normal(p):
        return {"profile": p["profile"], "approaches": sorted(p["approaches"]), "facets": sorted(p["facets"]),
                "dims": {k: sorted(v) for k, v in p["dims"].items() if v}, "level": p["level"]}

    def history(self):
        return self.d.sql(AVA, "SELECT kind, by, discovery_id FROM settings_history ORDER BY id")


class DedupReappliesTheWritingRuleTest(Base):
    def test_back_to_an_older_head_the_settings_follow_that_proposal_and_the_head_counts_as_done(self):
        first = self.d.sql(AVA, "SELECT id FROM discovery ORDER BY id")[0][0]
        proposal_a = self.normal(self.proposal(first))
        self.assertEqual(self.settings_as_proposal(), proposal_a)
        commit_as(self.d.sample, LOCALES, "a@x.test")  # head B: a new facet, applied automatically
        self.d.discovery.run(AVA, "poll")
        self.assertIn("i18n", self.settings_as_proposal()["facets"])
        git(self.d.sample.path, "reset", "--hard", self.head_a)  # the branch goes back to A
        out = self.d.discovery.run(AVA, "mcp")
        self.assertTrue(out["deduped"], "the input of A is known")
        self.assertEqual(self.settings_as_proposal(), proposal_a, "discovery owns the row: it must follow the head")
        self.assertEqual(self.row()[5], "discovery")
        self.assertEqual(self.row()[6], first, "the base is the record the values came from")
        self.assertFalse(self.d.discovery.needs_run(AVA, self.head_a), "the head is counted: the poller must not run it again forever")

    def test_the_owners_row_is_still_never_touched_by_a_deduped_run(self):
        commit_as(self.d.sample, LOCALES, "a@x.test")
        self.d.discovery.run(AVA, "poll")
        r = self.client.put(f"/api/projects/{AVA}/settings", headers=self.d.HO, json={
            "profile": "monolith", "approaches": ["layered"], "facets": ["containers"], "dims": {}, "level": "baseline",
            "catalogue_version": self.version})
        self.assertEqual(r.status_code, 200, r.text)
        before = (self.row(), self.history())
        git(self.d.sample.path, "reset", "--hard", self.head_a)
        self.d.discovery.run(AVA, "mcp")
        self.assertEqual((self.row(), self.history()), before)


class ResetRacingANewerDiscoveryTest(Base):
    def test_the_reset_ends_on_the_newest_record(self):
        svc_store = self.d.discovery._settings._store
        real = svc_store.latest_discovery
        fired = []
        newest = {}

        def stale_then_race(project, status="ok"):
            got = real(project, status)  # the reset reads the record that is the latest NOW ...
            if not fired and project == AVA and status == "ok":
                fired.append(1)  # ... and before it writes, discovery counts a newer commit (and applies it: discovery owns the row)
                commit_as(self.d.sample, LOCALES, "a@x.test")
                newest.update(self.d.discovery.run(AVA, "poll"))
            return got

        svc_store.latest_discovery = stale_then_race
        try:
            r = self.client.post(f"/api/projects/{AVA}/settings/reset-to-discovery", headers=self.d.HO)
        finally:
            svc_store.latest_discovery = real
        self.assertEqual(r.status_code, 200, r.text)
        if fired:
            self.assertEqual(newest["status"], "ok")
        # fired: discovery counted a newer commit between the read and the write; not fired: the reset no longer reads through
        # latest_discovery (one transaction), so there is nothing to interleave - either way it must end on the newest record
        newest_id = self.d.sql(AVA, "SELECT MAX(id) FROM discovery WHERE status = 'ok'")[0][0]
        self.assertEqual(self.settings_as_proposal(), self.normal(self.proposal(newest_id)), "the settings are the newest proposal")
        self.assertEqual(self.row()[6], newest_id, "and the base is the newest record")
        self.assertEqual(self.row()[5], "discovery")

    def test_without_a_race_the_reset_takes_the_latest_record(self):
        commit_as(self.d.sample, LOCALES, "a@x.test")
        out = self.d.discovery.run(AVA, "poll")
        self.client.put(f"/api/projects/{AVA}/settings", headers=self.d.HO, json={
            "profile": "monolith", "approaches": [], "facets": [], "dims": {}, "level": "baseline", "catalogue_version": self.version})
        r = self.client.post(f"/api/projects/{AVA}/settings/reset-to-discovery", headers=self.d.HO)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.settings_as_proposal(), self.normal(self.proposal(out["discovery_id"])))
        self.assertEqual((self.row()[5], self.row()[6]), ("discovery", out["discovery_id"]))


class RetryCapHoldsWhenTheCatalogueLookupFailsTest(Base):
    CAP = 2

    def setUp(self):
        super().setUp(discovery={"max_failed_attempts": self.CAP})
        self.d.discovery.poller.step()  # arms the clock

    def poll(self):
        self.d.clock.advance(seconds=POLL_S)
        out = self.d.discovery.poller.step()
        self.d.discovery.join()
        return out

    def test_the_error_record_names_the_head_and_the_cap_stops_the_retries(self):
        head = commit_as(self.d.sample, {"server/contexts/live/domain/extra.py": "pass\n"}, "a@x.test")
        catalogues = self.d.discovery._catalogues
        real = catalogues.get

        def broken(version_id):
            raise RuntimeError("the catalogue store is unavailable")

        catalogues.get = broken
        try:
            for _ in range(self.CAP + 3):
                self.poll()
        finally:
            catalogues.get = real
        errors = self.d.sql(AVA, "SELECT commit_sha FROM discovery WHERE status = 'error' ORDER BY id")
        self.assertTrue(errors, "the failures are recorded")
        self.assertEqual({c for (c,) in errors}, {head}, "every error record carries the head it failed on")
        self.assertEqual(len(errors), self.CAP, "after N attempts the poller leaves the commit alone")
        self.assertFalse(self.d.discovery.needs_run(AVA, head))

    def test_a_new_commit_gets_its_own_allowance_after_such_failures(self):
        first = commit_as(self.d.sample, {"x1.py": "1"}, "a@x.test")
        catalogues = self.d.discovery._catalogues
        real = catalogues.get
        catalogues.get = lambda version_id: (_ for _ in ()).throw(RuntimeError("down"))
        try:
            for _ in range(self.CAP + 1):
                self.poll()
            second = commit_as(self.d.sample, {"x2.py": "2"}, "a@x.test")
            for _ in range(self.CAP + 1):
                self.poll()
        finally:
            catalogues.get = real
        by_commit = {}
        for (c,) in self.d.sql(AVA, "SELECT commit_sha FROM discovery WHERE status = 'error'"):
            by_commit[c] = by_commit.get(c, 0) + 1
        self.assertEqual(by_commit, {first: self.CAP, second: self.CAP})


class ApplyWithNothingToApplyTest(Base):
    """Assumption (to be confirmed by the developer): nothing to apply is a 409, as «no discovery record» and «stale id» are."""

    def owner_takes_what_discovery_found(self):
        profile, approaches, facets, dims, level, _, _ = self.row()
        body = {"profile": profile, "approaches": json.loads(approaches), "facets": json.loads(facets), "dims": json.loads(dims),
                "level": level, "catalogue_version": self.version}
        r = self.client.put(f"/api/projects/{AVA}/settings", headers=self.d.HO, json=body)
        self.assertEqual(r.status_code, 200, r.text)

    def test_apply_when_the_owner_already_holds_everything_is_409_with_no_write_and_no_base_move(self):
        self.owner_takes_what_discovery_found()
        commit_as(self.d.sample, {"server/contexts/live/domain/extra.py": "pass\n"}, "a@x.test")  # a new commit, the same proposal
        out = self.d.discovery.run(AVA, "mcp")
        self.assertEqual(out["settings_effect"], "none")
        self.assertIsNone(self.client.get(f"/api/projects/{AVA}/settings", headers=Env.H).json()["pending"])
        before = (self.row(), self.history())
        r = self.client.post(f"/api/projects/{AVA}/settings/apply-discovery", headers=self.d.HO, json={"discovery_id": out["discovery_id"]})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual((self.row(), self.history()), before, "no write, no history row, the base did not move")

    def test_apply_still_works_when_there_is_something_to_apply(self):
        self.owner_takes_what_discovery_found()
        commit_as(self.d.sample, LOCALES, "a@x.test")
        out = self.d.discovery.run(AVA, "mcp")
        self.assertEqual(out["settings_effect"], "pending")
        r = self.client.post(f"/api/projects/{AVA}/settings/apply-discovery", headers=self.d.HO, json={"discovery_id": out["discovery_id"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("i18n", json.loads(self.row()[2]))
        self.assertEqual(self.row()[6], out["discovery_id"])


if __name__ == "__main__":
    unittest.main()
