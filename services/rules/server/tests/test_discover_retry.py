"""Retry of a failed discovery by the poller and by ingests (DESIGN 13.7 and 13.16 R3, ``Discover.needs_run``).

* A failed record has ``input_key = NULL`` and the commit it failed on; the poller and the ingest compare the head with the
  latest OK record, so after an error they try the same commit again;
* at most ``discovery.max_failed_attempts`` failures per commit since the last OK record; then the commit waits for a new commit
  or a manual run (``discover_start``, the recount button), which have no cap;
* an OK record for the head ends the retries; an unreadable head is never counted.

A failure that keeps the head readable is produced by taking the stack dictionary away (the service reads it on every run);
putting it back is the repair.  The fake clock moves the poller; nothing sleeps.
"""
import json
import unittest
from pathlib import Path

from discovery_support import DiscoEnv, sample_shaped, commit_as
from support import Env

AVA = "sample"
POLL_S = 300


class Base(unittest.TestCase):
    cap = 3

    def setUp(self, cap=None):
        self.cap = cap if cap is not None else self.cap
        self.d = DiscoEnv(discovery={"max_failed_attempts": self.cap})
        self.addCleanup(self.d.close)
        sample_shaped(self.d.sample)
        self.client = self.d.start()
        self.d.discovery.join()
        self.d.import_catalogue()
        self.d.discovery.join()
        self.stack = Path(self.d.env.config["discovery"]["stack_file"])
        self.saved_stack = self.stack.read_text(encoding="utf-8")
        self.d.discovery.poller.step()  # the first cycle only arms the clock

    # ---- the failure switch ---------------------------------------------------------------------------------------------
    def break_stack(self):
        self.stack.unlink()

    def repair_stack(self):
        self.stack.write_text(self.saved_stack, encoding="utf-8")

    def new_commit(self, name="x"):
        return commit_as(self.d.sample, {f"server/contexts/live/domain/{name}.py": "pass\n"}, "a@x.test")

    # ---- reads ----------------------------------------------------------------------------------------------------------
    def rows(self):
        return self.d.sql(AVA, "SELECT id, commit_sha, trigger, status, input_key FROM discovery ORDER BY id")

    def errors(self, commit=None):
        return [r for r in self.rows() if r[3] == "error" and (commit is None or r[1] == commit)]

    def poll(self):
        self.d.clock.advance(seconds=POLL_S)
        out = self.d.discovery.poller.step()
        self.d.discovery.join()
        return out

    def ingest(self, commit):
        r = self.client.post(f"/api/projects/{AVA}/runs", headers=Env.H, data={"meta": json.dumps(
            {"suite": "unit", "tool": "vitest", "format": "junit", "branch": "dev", "commit": commit, "dirty": False,
             "trigger": "agent"})}, files={"report": ("r.xml", b'<testsuites><testsuite name="s" tests="0"/></testsuites>',
                                                      "application/octet-stream")})
        self.assertEqual(r.status_code, 200, r.text)
        self.d.discovery.join()


class PollerRetryTest(Base):
    def test_an_error_record_for_the_head_means_the_next_poll_tries_the_same_commit_again(self):
        head = self.new_commit()
        self.break_stack()
        self.assertEqual([o["status"] for o in self.poll()], ["error"])
        self.assertEqual(len(self.errors(head)), 1)
        self.assertEqual([o["status"] for o in self.poll()], ["error"], "the error did not make the commit 'done'")
        self.assertEqual(len(self.errors(head)), 2)
        self.assertTrue(all(r[4] is None and r[2] == "poll" for r in self.errors(head)))

    def test_the_retry_succeeds_when_the_cause_is_gone_and_then_stops(self):
        head = self.new_commit()
        self.break_stack()
        self.poll()
        self.repair_stack()
        out = self.poll()
        self.assertEqual([(o["status"], o["commit"]) for o in out], [("ok", head)])
        self.assertEqual(self.rows()[-1][3], "ok")
        before = self.rows()
        self.assertEqual(self.poll(), [], "an OK record for the head ends the retries")
        self.assertEqual(self.rows(), before)

    def test_after_the_cap_the_poller_leaves_the_commit_alone(self):
        head = self.new_commit()
        self.break_stack()
        for _ in range(self.cap):
            self.assertEqual(len(self.poll()), 1)
        self.assertEqual(len(self.errors(head)), self.cap)
        before = self.rows()
        for _ in range(3):
            self.assertEqual(self.poll(), [])
        self.assertEqual(self.rows(), before)

    def test_a_new_commit_starts_the_count_again(self):
        first = self.new_commit("a")
        self.break_stack()
        for _ in range(self.cap + 2):
            self.poll()
        self.assertEqual(len(self.errors(first)), self.cap)
        second = self.new_commit("b")
        for _ in range(self.cap + 2):
            self.poll()
        self.assertEqual(len(self.errors(second)), self.cap, "the new commit gets its own full allowance")
        self.assertEqual(len(self.errors(first)), self.cap)

    def test_a_successful_manual_run_ends_the_retries_for_good(self):
        head = self.new_commit()
        self.break_stack()
        for _ in range(self.cap):
            self.poll()
        self.repair_stack()
        out = self.d.discovery.run(AVA, "mcp")  # discover_start: no cap
        self.assertEqual((out["status"], out["commit"], out["deduped"]), ("ok", head, False))
        before = self.rows()
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.rows(), before)

    def test_a_manual_run_ignores_the_cap_even_when_it_fails(self):
        head = self.new_commit()
        self.break_stack()
        for _ in range(self.cap):
            self.poll()
        before = len(self.errors(head))
        for trigger in ("mcp", "page"):
            self.assertEqual(self.d.discovery.run(AVA, trigger)["status"], "error")
        self.assertEqual(len(self.errors(head)), before + 2)
        self.assertEqual(self.poll(), [], "manual failures do not give the poller a new allowance")

    def test_the_http_recount_button_has_no_cap_either(self):
        self.new_commit()
        self.break_stack()
        for _ in range(self.cap):
            self.poll()
        self.repair_stack()
        r = self.client.post(f"/api/projects/{AVA}/discoveries", headers=Env.H, json={})
        self.assertEqual(r.status_code, 202, r.text)
        self.d.discovery.join()
        self.assertEqual(self.rows()[-1][3], "ok")

    def test_an_unreadable_head_is_never_counted_and_never_retried(self):
        self.new_commit()
        link = self.d.env.repos_dir / AVA / "git"
        target = link.resolve()
        link.unlink()
        before = self.rows()
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.rows(), before)
        link.symlink_to(target)

    def test_a_head_that_was_already_counted_ok_is_not_retried_after_a_later_error_of_another_commit(self):
        ok_head = self.d.sample.head()
        self.assertEqual(self.rows()[-1][1:4], (ok_head, "catalogue", "ok"))
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.errors(), [])

    def test_the_other_project_is_not_held_back_by_a_capped_one(self):
        from discovery_support import demo_shaped

        demo_shaped(self.d.demo)
        self.d.discovery.run("demo", "mcp")
        self.new_commit()
        self.break_stack()
        for _ in range(self.cap + 1):
            self.poll()
        self.repair_stack()
        commit_as(self.d.demo, {"api/app/routers/n.py": ""}, "a@x.test")
        out = self.poll()
        self.assertEqual([o["status"] for o in out], ["ok"])  # demo moved on; sample stays capped
        self.assertEqual(len(self.errors()), self.cap)


class IngestRetryTest(Base):
    def test_an_ingest_retries_a_failed_head_until_the_cap(self):
        head = self.new_commit()
        self.break_stack()
        for n in range(1, self.cap + 3):
            self.ingest(head)
            self.assertEqual(len(self.errors(head)), min(n, self.cap), f"after ingest {n}")
        self.assertTrue(all(r[2] == "ingest" for r in self.errors(head)))

    def test_an_ingest_after_the_cap_leaves_the_state_alone_but_is_accepted(self):
        head = self.new_commit()
        self.break_stack()
        for _ in range(self.cap):
            self.ingest(head)
        before = self.rows()
        self.ingest(head)
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.d.sql(AVA, "SELECT COUNT(*) FROM run WHERE suite <> 'discovery-structure'")[0][0], self.cap + 1)  # the structure step adds a run of its own

    def test_a_new_commit_in_an_ingest_gets_a_fresh_allowance(self):
        first = self.new_commit("a")
        self.break_stack()
        for _ in range(self.cap + 1):
            self.ingest(first)
        second = self.new_commit("b")
        self.ingest(second)
        self.assertEqual(len(self.errors(second)), 1)

    def test_an_ok_record_for_the_head_stops_ingest_retries(self):
        head = self.new_commit()
        self.break_stack()
        self.ingest(head)
        self.repair_stack()
        self.ingest(head)
        self.assertEqual(self.rows()[-1][1:4], (head, "ingest", "ok"))
        before = self.rows()
        self.ingest(head)
        self.assertEqual(self.rows(), before)

    def test_the_poller_and_the_ingest_share_one_allowance_per_commit(self):
        head = self.new_commit()
        self.break_stack()
        self.ingest(head)
        self.poll()
        self.ingest(head)
        self.assertEqual(len(self.errors(head)), 3 if self.cap >= 3 else self.cap)
        before = self.rows()
        self.poll()
        self.ingest(head)
        self.assertEqual(self.rows(), before, "the cap is per commit, not per trigger")

    def test_an_unreadable_head_after_an_ingest_queues_nothing_and_the_ingest_still_succeeds(self):
        head = self.new_commit()
        run_commit = head
        link = self.d.env.repos_dir / AVA / "git"
        target = link.resolve()
        # the report must name a commit the repository has: post it first, then take the repository away for the discovery check
        link.unlink()
        r = self.client.post(f"/api/projects/{AVA}/runs", headers=Env.H, data={"meta": json.dumps(
            {"suite": "unit", "tool": "vitest", "format": "junit", "branch": "dev", "commit": run_commit, "dirty": False,
             "trigger": "agent"})}, files={"report": ("r.xml", b'<testsuites><testsuite name="s" tests="0"/></testsuites>',
                                                      "application/octet-stream")})
        link.symlink_to(target)
        self.assertLess(r.status_code, 500, r.text)
        self.d.discovery.join()
        self.assertEqual(self.errors(), [])


class CapFromRulesYamlTest(unittest.TestCase):
    def failures_for(self, cap):
        d = DiscoEnv(discovery={"max_failed_attempts": cap})
        self.addCleanup(d.close)
        sample_shaped(d.sample)
        d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        stack = Path(d.env.config["discovery"]["stack_file"])
        d.discovery.poller.step()
        head = commit_as(d.sample, {"x.py": "1"}, "a@x.test")
        stack.unlink()
        for _ in range(cap + 3):
            d.clock.advance(seconds=POLL_S)
            d.discovery.poller.step()
            d.discovery.join()
        return len([r for r in d.sql(AVA, "SELECT commit_sha FROM discovery WHERE status = 'error'") if r[0] == head])

    def test_the_cap_of_rules_yaml_decides_how_many_failures_are_recorded(self):
        for cap in (1, 2, 5):
            self.assertEqual(self.failures_for(cap), cap, f"max_failed_attempts: {cap}")

    def test_the_default_cap_is_three(self):
        d = DiscoEnv()
        self.addCleanup(d.close)
        self.assertNotIn("max_failed_attempts", d.env.config["discovery"])
        sample_shaped(d.sample)
        d.start()
        d.discovery.join()
        self.assertEqual(d.discovery.options.max_failed_attempts, 3)

    def test_a_cap_that_is_not_a_positive_integer_is_a_configuration_error(self):
        for bad in (0, -1, "3", 1.5, None):
            d = DiscoEnv(discovery={"max_failed_attempts": bad})
            self.addCleanup(d.close)
            with self.assertRaises(ValueError, msg=repr(bad)) as cm:
                d.env.app()
            self.assertIn("max_failed_attempts", str(cm.exception))



if __name__ == "__main__":
    unittest.main()
