"""Fixes of the code review (775c004): behaviours that were wrong and are pinned here.

run_compare ``not_run`` · ``new_only`` of a branch's first run · ``unmapped: error`` counts as critical · a bad SARIF shape is
``invalid``, never a 500 · ``retention.raw_days`` deletes old raw files and ``has_raw`` follows · the catalogue import reads
the commit it checked (``<sha>:``) · a chunked body is capped · ``/healthz`` has no project keys · recommendations are in
Ukrainian.
"""
import copy
import os
import re
import time
import unittest
from pathlib import Path

from adapters.driven.git_tree import GitTree
from adapters.driven.parsers.sarif import SarifParser
from adapters.driven.yaml_catalogue_source import YamlCatalogueSource
from starlette.testclient import TestClient

from support import CATALOGUE_FIXTURE, HOST, Env, Repo, mcp_call, read_tree
from world import BASE_CASES, MAPPING, World, junit


class RunCompareNotRunTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.c1 = self.w.main_commit

    def run_suite(self, cases, *, branch, commit, suite="unit"):
        r = self.w.post_run(junit(list(cases) + BASE_CASES), branch=branch, commit=commit, suite=suite)
        self.assertEqual(r.status_code, 200, r.text)

    def compare(self, base, head):
        return mcp_call(self.w.client, "run_compare", {"project": "sample", "base": base, "head": head})

    def test_a_suite_that_did_not_run_on_head_is_not_run_not_fixed(self):
        self.run_suite([("m", "probe A", "fail")], branch="dev", commit=self.c1)
        self.run_suite([("m", "stable Q", "fail")], branch="dev", commit=self.c1, suite="quiet")
        c2 = self.w.commit_on("feature/x", message="feat")
        self.run_suite([("m", "probe B", "fail")], branch="feature/x", commit=c2)  # only `unit` ran on the feature branch
        out = self.compare("dev", "feature/x")
        self.assertEqual([f["raw_rule"] for f in out["fixed"]], ["probe A"], "unit ran and no longer fails: fixed")
        self.assertEqual([f["raw_rule"] for f in out["not_run"]], ["stable Q"], "quiet did not run: nothing is known")
        self.assertEqual(out["not_run_suites"], ["quiet"])
        self.assertEqual([f["raw_rule"] for f in out["new"]], ["probe B"])

    def test_when_every_suite_ran_there_is_nothing_not_run(self):
        self.run_suite([("m", "probe A", "fail")], branch="dev", commit=self.c1)
        c2 = self.w.commit_on("feature/x", message="feat")
        self.run_suite([("m", "probe A", "fail")], branch="feature/x", commit=c2)
        out = self.compare("dev", "feature/x")
        self.assertEqual((out["not_run"], out["not_run_suites"], out["fixed"]), ([], [], []))
        self.assertEqual([f["raw_rule"] for f in out["unchanged"]], ["probe A"])

    def test_a_branch_with_no_runs_fixes_nothing(self):
        self.run_suite([("m", "probe A", "fail")], branch="dev", commit=self.c1)
        self.w.commit_on("empty", message="e")
        out = self.compare("dev", "empty")
        self.assertEqual(out["fixed"], [])
        self.assertEqual([f["raw_rule"] for f in out["not_run"]], ["probe A"])
        self.assertEqual(out["not_run_suites"], ["unit"])


class NewOnlyFirstRunOfABranchTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def new_only(self, branch):
        r = self.w.client.get(f"/api/projects/sample/findings?branch={branch}&new_only=true", headers=self.w.H)
        self.assertEqual(r.status_code, 200, r.text)
        return sorted(f["raw_rule"] for f in r.json()["findings"])

    def test_the_first_run_of_a_branch_is_compared_with_the_main_branch(self):
        self.w.post_run(junit([("m", "probe A", "fail"), ("m", "probe B", "fail")] + BASE_CASES))  # main = dev
        c2 = self.w.commit_on("feature/x", message="feat")
        self.w.post_run(junit([("m", "probe A", "fail"), ("m", "probe NEW", "fail")] + BASE_CASES), branch="feature/x", commit=c2)
        self.assertEqual(self.new_only("feature/x"), ["probe NEW"], "probe A existed on main, so it is not new on the branch")

    def test_the_second_run_of_a_branch_is_compared_with_its_own_previous_run(self):
        self.w.post_run(junit([("m", "probe A", "fail")] + BASE_CASES))
        c2 = self.w.commit_on("feature/x", message="feat")
        self.w.post_run(junit([("m", "probe A", "fail"), ("m", "probe N1", "fail")] + BASE_CASES), branch="feature/x", commit=c2)
        c3 = self.w.commit_on("feature/x", message="more")
        self.w.post_run(junit([("m", "probe A", "fail"), ("m", "probe N1", "fail"), ("m", "probe N2", "fail")] + BASE_CASES),
                        branch="feature/x", commit=c3)
        self.assertEqual(self.new_only("feature/x"), ["probe N2"])

    def test_the_first_run_of_the_main_branch_has_nothing_to_compare_with_so_all_is_new(self):
        self.w.post_run(junit([("m", "probe A", "fail")] + BASE_CASES))
        self.assertEqual(self.new_only("dev"), ["probe A"])

    def test_a_branch_with_a_first_run_but_a_main_without_that_suite_sees_everything_as_new(self):
        c2 = self.w.commit_on("feature/x", message="feat")
        self.w.post_run(junit([("m", "stable Z", "fail")] + BASE_CASES), branch="feature/x", commit=c2, suite="quiet")
        self.assertEqual(self.new_only("feature/x"), ["stable Z"])


class UnmappedErrorIsCriticalTest(unittest.TestCase):
    def world(self, mode):
        mapping = copy.deepcopy(MAPPING)
        mapping["suites"]["unit"]["unmapped"] = mode
        w = World(mapping=mapping)
        self.addCleanup(w.close)
        return w

    def post(self, w):
        r = w.post_run(junit([("m", "mystery test", "fail")] + BASE_CASES))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_error_counts_as_critical_and_not_as_unmapped(self):
        w = self.world("error")
        out = self.post(w)
        self.assertEqual((out["counts"]["critical"], out["counts"]["unmapped"]), (1, 0))
        f = [x for x in w.findings() if x["raw_rule"] == "mystery test"][0]
        self.assertEqual((f["rule_id"], f["severity"], f["severity_source"]), (None, "critical", "mapping"))

    def test_the_counters_of_the_summary_and_the_project_card_follow(self):
        w = self.world("error")
        self.post(w)
        counts = w.client.get("/api/projects/sample/summary", headers=w.H).json()["counts"]
        self.assertEqual((counts["critical"], counts["unmapped"]), (1, 0))
        card = next(p for p in w.client.get("/api/projects", headers=w.H).json()["projects"] if p["key"] == "sample")
        self.assertEqual(card["summary"]["critical"], 1)

    def test_the_findings_filter_by_severity_agrees_with_the_counters(self):
        w = self.world("error")
        self.post(w)
        crit = w.client.get("/api/projects/sample/findings?severity=critical", headers=w.H).json()["findings"]
        self.assertEqual([f["raw_rule"] for f in crit], ["mystery test"])
        self.assertEqual(w.client.get("/api/projects/sample/findings?severity=unmapped", headers=w.H).json()["findings"], [])

    def test_note_stays_unmapped_and_ignore_stays_silent(self):
        out = self.post(self.world("note"))
        self.assertEqual((out["counts"]["critical"], out["counts"]["unmapped"]), (0, 1))
        out = self.post(self.world("ignore"))
        self.assertEqual((out["counts"]["critical"], out["counts"]["unmapped"]), (0, 0))

    def test_the_compare_tool_counts_it_like_every_other_critical(self):
        w = self.world("error")
        self.post(w)
        out = mcp_call(w.client, "run_compare", {"project": "sample", "base": "dev", "head": "dev"})
        self.assertEqual([f["raw_rule"] for f in out["unchanged"]], ["mystery test"])


class SarifBadShapeTest(unittest.TestCase):
    # not a SARIF document at all, or `runs` is not a list of objects: invalid
    BAD = [b'{"version":"2.1.0","runs":"x"}', b'{"version":"2.1.0","runs":[1]}', b'{"version":"2.1.0","runs":[null]}',
           b'[1,2,3]', b'"just a string"', b'42', b'null', b'{"runs":{"a":1}}']
    # a SARIF document with oddly shaped parts: the parser may tolerate them, but it must never raise
    ODD = [b'{"version":"2.1.0","runs":[{"results":"x"}]}', b'{"version":"2.1.0","runs":[{"results":[1,2]}]}',
           b'{"version":"2.1.0","runs":[{"tool":5,"results":[{"ruleId":"r"}]}]}',
           b'{"version":"2.1.0","runs":[{"tool":{"driver":[]},"results":[{"ruleId":"r","locations":"x"}]}]}',
           b'{"version":"2.1.0","runs":[{"tool":{"driver":{"name":"t"}},"results":[{"ruleId":"r","locations":[5]}]}]}',
           b'{"version":"2.1.0","runs":[{"tool":{"driver":{"name":"t"}},"results":[{"ruleId":"r","locations":[{"physicalLocation":5}]}]}]}',
           b'{"version":"2.1.0","runs":[{"results":[{"ruleId":["a"],"level":5,"message":7}]}]}']

    def test_odd_parts_never_raise_and_never_make_a_500(self):
        parser = SarifParser()
        for raw in self.ODD:
            with self.subTest(raw=raw):
                self.assertIn(parser.parse(raw).status, ("ok", "failed", "invalid"))
        w = World()
        self.addCleanup(w.close)
        for raw in self.ODD:
            with self.subTest(http=raw):
                r = w.post_run(raw, suite="semgrep", format="sarif", tool="semgrep")
                self.assertEqual(r.status_code, 200, r.text)

    def test_the_parser_never_raises_and_says_invalid_with_a_reason(self):
        parser = SarifParser()
        for raw in self.BAD:
            with self.subTest(raw=raw):
                res = parser.parse(raw)
                self.assertEqual(res.status, "invalid", raw)
                self.assertTrue(res.reason)

    def test_over_http_a_bad_shape_is_an_invalid_run_not_a_500(self):
        w = World()
        self.addCleanup(w.close)
        for raw in self.BAD:
            with self.subTest(raw=raw):
                r = w.post_run(raw, suite="semgrep", format="sarif", tool="semgrep")
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["status"], "invalid")
        self.assertEqual(w.findings(), [], "an invalid report stores no finding")

    def test_a_deeply_nested_document_is_invalid_too(self):
        res = SarifParser().parse(b"[" * 5000 + b"]" * 5000)
        self.assertEqual(res.status, "invalid")


class RawDaysTest(unittest.TestCase):
    """``retention.raw_days``: older raw files are deleted when the service starts; the run stays, ``has_raw`` follows."""

    def setUp(self):
        self.w = World(config={"retention": {"raw_days": 7}})
        self.addCleanup(self.w.close)
        self.raw_dir = self.w.env.data_dir / "raw" / "sample"

    def files(self):
        return sorted(p.name for p in self.raw_dir.iterdir()) if self.raw_dir.is_dir() else []

    def test_a_raw_file_older_than_raw_days_goes_at_the_next_start_and_a_young_one_stays(self):
        old = self.w.post_run(junit([("m", "probe old", "fail")] + BASE_CASES)).json()["run_id"]
        young = self.w.post_run(junit([("m", "probe young", "fail")] + BASE_CASES)).json()["run_id"]
        self.assertEqual(len(self.files()), 2)
        aged = next(p for p in self.raw_dir.iterdir() if p.name.startswith(f"{old}."))
        past = time.time() - 8 * 86400
        os.utime(aged, (past, past))
        with TestClient(self.w.env.app(), base_url=HOST) as c:  # a restart: the store prunes at start
            d_old = c.get(f"/api/projects/sample/runs/{old}", headers=Env.H).json()
            d_young = c.get(f"/api/projects/sample/runs/{young}", headers=Env.H).json()
            self.assertFalse(d_old["has_raw"], "the file is gone, so has_raw follows")
            self.assertTrue(d_young["has_raw"])
            self.assertEqual(c.get(f"/api/projects/sample/runs/{old}/raw", headers=Env.H).status_code, 404)
            self.assertEqual(c.get(f"/api/projects/sample/runs/{young}/raw", headers=Env.H).status_code, 200)
            self.assertEqual(d_old["findings"][0]["raw_rule"], "probe old", "the findings of the run stay")
        self.assertEqual(self.files(), [p for p in self.files() if p.startswith(f"{young}.")])

    def test_a_file_just_inside_the_limit_stays(self):
        run_id = self.w.post_run(junit([("m", "probe a", "fail")] + BASE_CASES)).json()["run_id"]
        f = next(self.raw_dir.iterdir())
        edge = time.time() - 6.5 * 86400
        os.utime(f, (edge, edge))
        with TestClient(self.w.env.app(), base_url=HOST) as c:
            self.assertTrue(c.get(f"/api/projects/sample/runs/{run_id}", headers=Env.H).json()["has_raw"])

    def test_has_raw_is_false_for_a_run_that_never_had_a_report(self):
        out = self.w.post_run(with_report=False, tool_error=2).json()
        d = self.w.client.get(f"/api/projects/sample/runs/{out['run_id']}", headers=self.w.H).json()
        self.assertFalse(d["has_raw"])

    def test_the_option_is_validated_and_named(self):
        for bad in (0, -1, True, "7", 1.5, None):
            with self.subTest(raw_days=bad):
                env = Env(config={"retention": {"raw_days": bad}})
                self.addCleanup(env.close)
                with self.assertRaises(ValueError) as cm:
                    env.app()
                self.assertIn("retention.raw_days", str(cm.exception))


class CatalogueImportReadsTheCheckedCommitTest(unittest.TestCase):
    """TOCTOU: head_sha() is read once; every later read is of THAT commit, whatever HEAD became in between."""

    def setUp(self):
        self.env = Env(with_catalogue_repo=False)
        self.addCleanup(self.env.close)
        self.repo = Repo(self.env.catalogue_dir, "main")
        self.first = self.repo.commit(read_tree(CATALOGUE_FIXTURE), "catalogue")
        self.source = YamlCatalogueSource(GitTree(str(self.env.catalogue_dir)))

    def test_index_and_document_checks_are_of_the_commit_given_not_of_the_head_that_moved_on(self):
        sha = self.source.head_sha()
        self.assertEqual(sha, self.first)
        before = self.source.read_index(sha)
        self.repo.commit({"rules/index.yaml": "schema: 1\nrules: []\n", "rules/01-DOC.md": None}, "someone moved HEAD")
        self.assertNotEqual(GitTree(str(self.env.catalogue_dir)).head(), sha)
        self.assertEqual(self.source.read_index(sha), before, "the index is the one of the revision passed, not of the new HEAD")
        self.assertTrue(self.source.doc_exists("rules/01-DOC.md#DOC-001", sha), "the document existed in the checked commit")

    def test_without_a_revision_the_source_reads_the_head_there_is_no_hidden_pin(self):
        sha = self.source.head_sha()
        before = self.source.read_index()
        self.repo.commit({"rules/index.yaml": "schema: 1\nrules: []\n", "rules/01-DOC.md": None}, "someone moved HEAD")
        self.assertEqual(self.source.read_index(sha), before)
        self.assertNotEqual(self.source.read_index(), before, "no rev: HEAD as it is now")
        self.assertFalse(self.source.doc_exists("rules/01-DOC.md#DOC-001"), "gone at the new HEAD")
        self.assertTrue(self.source.doc_exists("rules/01-DOC.md#DOC-001", sha))

    def test_asking_for_the_head_again_gives_the_new_head_and_pins_nothing(self):
        self.source.head_sha()
        second = self.repo.commit({"rules/new.md": "x\n"}, "next")
        self.assertEqual(self.source.head_sha(), second)
        self.assertTrue(self.source.doc_exists("rules/new.md"))
        self.assertTrue(self.source.doc_exists("rules/new.md", second))
        self.assertFalse(self.source.doc_exists("rules/new.md", self.first))

    def test_head_that_moves_in_the_middle_of_an_import_does_not_change_what_is_imported(self):
        """The import checks HEAD == the SHA it was asked for, then reads the index and the documents.  Someone commits in
        between (here: inside ``read_index``, after the check): the version stored is the checked commit, whole and under its SHA."""
        from adapters.driven.sqlite_catalogue_store import SqliteCatalogueStore
        from application.import_catalogue import import_catalogue
        from support import FakeClock

        checked = self.first
        repo, real = self.repo, self.source

        class Moving:
            moved = None

            def head_sha(self):
                return real.head_sha()

            def is_clean(self):
                return real.is_clean()

            def read_index(self, rev=None):
                Moving.moved = repo.commit({"rules/index.yaml": "schema: 1\nrules: []\n", "rules/01-DOC.md": None}, "moved mid-import")
                return real.read_index(rev)

            def doc_exists(self, ref, rev=None):
                return real.doc_exists(ref, rev)

        store = SqliteCatalogueStore(str(self.env.root / "mid.db"))
        out = import_catalogue(Moving(), store, FakeClock(), checked, False)
        self.assertIsNotNone(Moving.moved)
        self.assertNotEqual(GitTree(str(self.env.catalogue_dir)).head(), checked, "HEAD really moved during the import")
        self.assertEqual(out["counts"]["rules"], 149, "all the rules of the checked commit, not the empty index of the new HEAD")
        self.assertEqual(out["warnings"], [], "no document was reported missing: they are looked up in the checked commit")
        self.assertEqual(store.find(checked).rule_count, 149, "stored under the SHA that was checked")
        self.assertIsNone(store.find(Moving.moved))

    def test_git_tree_show_and_exists_take_a_revision(self):
        tree = GitTree(str(self.env.catalogue_dir))
        self.repo.commit({"rules/only-later.md": "x\n"}, "later")
        self.assertFalse(tree.exists("rules/only-later.md", self.first))
        self.assertTrue(tree.exists("rules/only-later.md"))
        self.assertIn(b"schema", tree.show("rules/index.yaml", self.first))

    def test_over_http_the_import_of_a_commit_that_is_no_longer_head_is_refused_and_nothing_is_stored(self):
        env = Env()
        self.addCleanup(env.close)
        client = env.start()
        old = env.catalogue_repo.head()
        env.catalogue_repo.commit({"rules/extra.md": "x\n"}, "moved on")
        r = client.post("/api/catalogue/import", headers=Env.H, json={"sha": old, "dirty": False})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(client.get("/api/catalogue", headers=Env.H).json()["versions"], [])


class ChunkedBodyCapTest(unittest.TestCase):
    def setUp(self):
        self.w = World(config={"ingest": {"max_bytes": 2000}})
        self.addCleanup(self.w.close)

    def post_chunked(self, size):
        def body():
            yield b'--B\r\nContent-Disposition: form-data; name="meta"\r\n\r\n'
            yield b'{"suite":"unit","tool":"vitest","format":"junit","branch":"dev","commit":"' + self.w.main_commit.encode() + b'","dirty":false,"trigger":"agent"}\r\n'
            yield b'--B\r\nContent-Disposition: form-data; name="report"; filename="r.xml"\r\nContent-Type: text/xml\r\n\r\n'
            for _ in range(size // 1000):
                yield b"x" * 1000
            yield b"\r\n--B--\r\n"
        return self.w.client.post("/api/projects/sample/runs", headers={**self.w.H, "Content-Type": "multipart/form-data; boundary=B"}, content=body())

    def test_an_oversized_chunked_upload_is_413_and_stores_nothing(self):
        r = self.post_chunked(200_000)
        self.assertEqual(r.status_code, 413, r.text)
        self.assertEqual(self.w.runs(), [])
        raw = self.w.env.data_dir / "raw"
        self.assertEqual(list(raw.rglob("*.gz")) if raw.exists() else [], [])

    def test_the_declared_length_is_still_checked(self):
        r = self.w.client.post("/api/projects/sample/runs", headers={**self.w.H, "Content-Length": "9999999", "Content-Type": "multipart/form-data; boundary=B"}, content=b"")
        self.assertEqual(r.status_code, 413, r.text)

    def test_a_small_chunked_upload_still_works(self):
        r = self.post_chunked(1000)
        self.assertNotEqual(r.status_code, 413, r.text)


class HealthzTest(unittest.TestCase):
    def test_healthz_answers_without_a_key_and_names_no_project(self):
        w = World()
        self.addCleanup(w.close)
        r = w.client.get("/healthz")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(set(body), {"ok", "catalogue_versions"})
        self.assertTrue(body["ok"])
        self.assertEqual(body["catalogue_versions"], 1)
        for key in ("sample", "demo"):
            self.assertNotIn(key, r.text)


class RecommendationsAreUkrainianTest(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def recs(self):
        return self.w.client.get("/api/projects/sample/summary", headers=self.w.H).json()["recommendations"]

    def test_the_unmapped_test_recommendation_names_the_test_and_the_suite_in_ukrainian(self):
        self.w.post_run(junit([("m", "mystery thing", "fail")] + BASE_CASES))
        text = next(r["text"] for r in self.recs() if "mystery thing" in r["text"])
        self.assertRegex(text, r"[А-Яа-яІіЇїЄє]{4,}")
        self.assertIn("«mystery thing»", text)
        self.assertIn("«unit»", text)
        self.assertNotIn("No rule is mapped", text)

    def test_the_stale_pattern_recommendation_is_in_ukrainian(self):
        self.w.post_run(junit([("m", "something else", "pass")]))
        texts = [r["text"] for r in self.recs()]
        stale = [t for t in texts if "застарілий шаблон" in t]
        self.assertTrue(stale, texts)
        self.assertTrue(all(re.search(r"[А-Яа-я]{4,}", t) for t in texts))
        self.assertFalse([t for t in texts if t.startswith("Fix or remove")])

    def test_a_very_long_test_name_is_cut_in_the_text(self):
        self.w.post_run(junit([("m", "x" * 400, "fail")] + BASE_CASES))
        text = next(r["text"] for r in self.recs() if "xxxx" in r["text"])
        self.assertLess(len(text), 400)


if __name__ == "__main__":
    unittest.main()
