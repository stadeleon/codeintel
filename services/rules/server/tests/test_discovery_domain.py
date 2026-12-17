"""The discovery domain (PLAN Task D4, DESIGN 13.4-13.5, 13.11): ``propose(TreeFacts, Catalogue)`` on snapshots of the real
Sample and Demo commits, on small synthetic trees (one edge case each) and for determinism.

Everything here is pure: the catalogue is the dev-rules fixture 363c36b, the trees are JSON.  No I/O, no clock, no network.
The synthetic trees are built with ``discovery_support.facts_json``; a marker is never retyped when the catalogue has it
(``grep_for``).
"""
import json
import random
import unittest

from discovery_support import (SAMPLE_SNAPSHOT, CAT_NO_DISCOVERY, DEMO_SNAPSHOT, code_root, facts_json, grep_for, grep_hit,
                               propose, snapshot, sources)
from domain.discovery.evidence import canonical


def root_paths(*extra):
    return [*extra]


def with_arch(root: str, lines: int = 3) -> tuple[list[str], dict[str, int]]:
    """A code root plus its arch test, and the closed-world line counts of that file."""
    test = f"{root}/tests/test_architecture.py"
    return [*code_root(root), test], {test: lines}


GATES = [".claude/hooks/guard-push.sh", ".claude/hooks/test-guards.sh"]


class SampleSnapshotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = propose(snapshot(SAMPLE_SNAPSHOT))

    def test_the_type_is_modular_monolith_not_a_fallback(self):
        self.assertEqual(self.d.proposal["profile"], "modular-monolith")
        self.assertFalse(self.d.evidence["profile"]["fallback"])

    def test_the_approaches_are_ddd_and_hexagonal(self):
        self.assertEqual(self.d.proposal["approaches"], ["ddd", "hexagonal"])

    def test_the_process_is_spec_driven_and_agent_team(self):
        # 27 paths under .claude/ and `openspec/config.yaml` are in the commit.  The catalogue ignores `**/*.md`, which also
        # hides `.claude/agents/*.md`; the agent-team marker can then never fire.  DESIGN 13.11 expects both values.
        self.assertEqual(self.d.proposal["dims"]["process"], ["agent-team", "spec-driven"])

    def test_all_fourteen_facets_are_proposed(self):
        self.assertEqual(len(self.d.proposal["facets"]), 14)
        self.assertEqual(self.d.proposal["facets"], sorted(self.d.proposal["facets"]))

    def test_the_level_is_strict_with_four_roots_each_holding_a_closed_world_file(self):
        self.assertEqual(self.d.proposal["level"], "strict")
        roots = self.d.evidence["level"]["roots"]
        self.assertEqual([r["path"] for r in roots], ["helper", "server", "tools", "web"])
        for r in roots:
            self.assertTrue(r["checks"]["arch-test"]["closed_world_files"], r["path"])

    def test_the_stack_has_typescript_python_and_go_is_below_the_share_threshold(self):
        langs = {row["language"]: row for row in self.d.stack_summary["languages"]}
        self.assertEqual(list(langs), ["typescript", "python"])  # biggest first; go has 2 %, the threshold is 5 %
        self.assertAlmostEqual(langs["typescript"]["share"], 0.52, places=2)
        self.assertAlmostEqual(langs["python"]["share"], 0.45, places=2)

    def test_frameworks_come_with_exact_versions_and_the_lock_file_line(self):
        by_root = {r["path"]: {f["name"]: f for f in r["frameworks"]} for r in self.d.stack_summary["roots"]}
        self.assertEqual(by_root["server"]["fastapi"]["version"], "0.118.0")
        self.assertEqual(by_root["server"]["sqlalchemy"]["version"], "2.1.8")
        self.assertRegex(by_root["server"]["fastapi"]["source"], r"^uv\.lock:\d+$|uv\.lock:\d+")
        self.assertEqual(by_root["web"]["react"]["version"], "19.3.1")
        self.assertTrue(by_root["web"]["react"]["exact"])

    def test_the_evidence_has_one_entry_per_value_proposed_or_not(self):
        entries = self.d.evidence["entries"]
        by_dim = {}
        for e in entries:
            by_dim.setdefault(e["dimension"], []).append(e)
        self.assertEqual({k: len(v) for k, v in by_dim.items()}, {"profiles": 5, "approaches": 4, "process": 4, "facets": 14})
        # Sample has four independent manifests too: services-monorepo fires as well, the precedence picks modular-monolith
        self.assertEqual([e["id"] for e in by_dim["profiles"] if e["proposed"]], ["modular-monolith", "services-monorepo"])

    def test_the_evidence_shows_the_partial_hits_of_the_value_that_lost(self):
        ready = next(e for e in self.d.evidence["entries"] if e["id"] == "microservices-ready")
        self.assertFalse(ready["proposed"])
        self.assertEqual((ready["hits"], ready["total"]), (1, 3))

    def test_examples_are_at_most_five_and_alphabetical(self):
        for e in self.d.evidence["entries"]:
            for m in e["markers"]:
                ex = m.get("examples", [])
                self.assertLessEqual(len(ex), 5, e["id"])
                self.assertEqual(list(ex), sorted(ex), e["id"])


class DemoSnapshotTest(unittest.TestCase):
    """Demo at 7c1896b.  The catalogue 363c36b has the profile ``services-monorepo`` that DESIGN 13.11 (written for
    5a0d2d7) did not have, so the type is that profile, found by evidence, and ``layered`` is found through ``routers/``."""

    @classmethod
    def setUpClass(cls):
        cls.d = propose(snapshot(DEMO_SNAPSHOT))

    def test_the_type_is_services_monorepo_by_evidence(self):
        self.assertEqual(self.d.proposal["profile"], "services-monorepo")
        self.assertFalse(self.d.evidence["profile"]["fallback"])

    def test_layered_is_found_through_routers_services_models(self):
        self.assertEqual(self.d.proposal["approaches"], ["layered"])

    def test_the_process_is_spec_driven_and_agent_team(self):
        self.assertEqual(self.d.proposal["dims"]["process"], ["agent-team", "spec-driven"])  # see the Sample twin

    def test_the_facets_are_the_eleven_of_the_new_catalogue(self):
        self.assertEqual(self.d.proposal["facets"],
                         ["admin-surface", "code-intel", "containers", "http-api", "multi-tenant", "persistent-data", "polyglot",
                          "sensitive-data", "server", "ui", "worklog"])

    def test_i18n_ml_models_and_web_bundle_are_not_proposed(self):
        for gone in ("i18n", "ml-models", "web-bundle"):
            self.assertNotIn(gone, self.d.proposal["facets"])

    def test_the_level_is_standard_and_the_reason_names_the_missing_checks(self):
        self.assertEqual(self.d.proposal["level"], "standard")
        reason = self.d.evidence["level"]["reason"]
        self.assertIn("arch-test", reason)
        self.assertIn("0 of 4 roots", reason)
        self.assertIn("gate-hook-tests", reason)

    def test_the_stack_has_python_typescript_and_go_with_next_as_a_range(self):
        self.assertEqual([r["language"] for r in self.d.stack_summary["languages"]], ["python", "typescript", "go"])
        by_root = {r["path"]: {f["name"]: f for f in r["frameworks"]} for r in self.d.stack_summary["roots"]}
        self.assertEqual(by_root["api"]["fastapi"]["version"], "0.162.0")
        self.assertEqual(by_root["gateway"]["github.com/coder/websocket"]["version"], "v2.2.0")
        self.assertEqual(by_root["frontend"]["next"]["version"], "16.4.*")
        self.assertFalse(by_root["frontend"]["next"]["exact"])
        self.assertIn("без lock-файла", by_root["frontend"]["next"]["source"])

    def test_tools_directories_below_ten_source_files_are_not_roots(self):
        self.assertEqual([r["path"] for r in self.d.stack_summary["roots"]], ["api", "frontend", "gateway", "worker"])


class ProfileTest(unittest.TestCase):
    def profile(self, paths, **kw):
        return propose(facts_json(paths, **kw)).proposal["profile"]

    def test_an_empty_tree_is_none_and_baseline(self):
        d = propose(facts_json([]))
        self.assertEqual((d.proposal["profile"], d.proposal["level"]), ("none", "baseline"))
        self.assertTrue(d.evidence["profile"]["fallback"])

    def test_code_without_a_matching_profile_falls_back_to_monolith(self):
        d = propose(facts_json(code_root("app")))
        self.assertEqual(d.proposal["profile"], "monolith")
        self.assertTrue(d.evidence["profile"]["fallback"])

    def test_a_profile_without_markers_never_fires_by_itself(self):
        entries = {e["id"]: e for e in propose(facts_json(code_root("app"))).evidence["entries"] if e["dimension"] == "profiles"}
        self.assertFalse(entries["none"]["proposed"])
        self.assertFalse(entries["monolith"]["proposed"])
        self.assertEqual(entries["monolith"]["note"], "no markers")

    def test_microservices_ready_wins_over_modular_monolith_when_both_fire(self):
        paths = ["srv/contexts/a/public.py", "srv/contexts/a/adapters/remote/c.py", "srv/outbox.py", "srv/shared/x.py",
                 "srv/contexts/a/domain/d.py"]
        d = propose(facts_json(paths))
        entries = {e["id"]: e["proposed"] for e in d.evidence["entries"] if e["dimension"] == "profiles"}
        self.assertTrue(entries["modular-monolith"] and entries["microservices-ready"])  # both matched ...
        self.assertEqual(d.proposal["profile"], "microservices-ready")  # ... the deeper one by `extends` is chosen

    def test_modular_monolith_wins_over_services_monorepo_when_both_fire(self):
        paths = ["a/contexts/x/public.py", "a/contexts/x/domain/d.py", "a/shared/s.py", "a/pyproject.toml", "b/pyproject.toml"]
        d = propose(facts_json(paths))
        entries = {e["id"]: e["proposed"] for e in d.evidence["entries"] if e["dimension"] == "profiles"}
        self.assertTrue(entries["modular-monolith"] and entries["services-monorepo"])
        self.assertEqual(d.proposal["profile"], "modular-monolith")  # equal depth: the first in the catalogue order

    def test_services_monorepo_needs_two_manifests_of_one_kind_or_a_pair_of_kinds(self):
        self.assertEqual(self.profile(["a/pyproject.toml", "b/pyproject.toml"]), "services-monorepo")
        self.assertEqual(self.profile(["a/pyproject.toml", "b/go.mod"]), "services-monorepo")
        self.assertNotEqual(self.profile(["a/pyproject.toml"]), "services-monorepo")

    def test_a_partial_profile_does_not_fire(self):
        self.assertNotEqual(self.profile(["a/contexts/x/public.py", "a/contexts/x/d.py"]), "modular-monolith")  # no shared/


class ApproachTest(unittest.TestCase):
    def approaches(self, paths):
        return propose(facts_json(paths)).proposal["approaches"]

    def test_layered_is_detected_through_routers(self):
        self.assertEqual(self.approaches(["api/routers/r.py", "api/services/s.py", "api/models/m.py"]), ["layered"])

    def test_layered_is_detected_through_routes_as_well(self):
        self.assertEqual(self.approaches(["api/routes/r.py", "api/services/s.py", "api/models/m.py"]), ["layered"])

    def test_layered_is_detected_through_the_four_classic_layers(self):
        self.assertEqual(self.approaches(["a/domain/d.py", "a/application/u.py", "a/presentation/p.py", "a/infrastructure/i.py"]),
                         ["ddd", "layered"])

    def test_routers_alone_do_not_make_it_layered(self):
        self.assertEqual(self.approaches(["api/routers/r.py", "api/services/s.py"]), [])

    def test_a_directory_glob_matches_a_directory_and_not_a_file_of_that_name(self):
        self.assertEqual(self.approaches(["app/domain.py"]), [])
        self.assertEqual(self.approaches(["app/domain/x.py"]), ["ddd"])

    def test_hexagonal_is_all_of_and_ddd_stays_when_the_rest_is_missing(self):
        self.assertEqual(self.approaches(["a/domain/d.py", "a/ports/p.py"]), ["ddd"])
        self.assertEqual(self.approaches(["a/domain/d.py", "a/ports/p.py", "a/adapters/driving/h.py", "a/adapters/driven/e.py"]),
                         ["ddd", "hexagonal"])


class SemanticsTest(unittest.TestCase):
    TREE = ["w/a.html", "w/b.html", "w/x.tsx"]

    def test_all_of_and_any_of_on_one_set_of_paths(self):
        d = propose(facts_json(self.TREE))
        self.assertIn("ui", d.proposal["facets"])  # any-of: one .tsx is enough
        self.assertNotIn("web-bundle", d.proposal["facets"])  # all-of: two html files but no bundler config

    def test_web_bundle_fires_with_the_bundler_config_hit(self):
        grep = grep_for("web-bundle", ["w/vite.config.ts"], index=0)
        d = propose(facts_json(self.TREE, grep=[grep]))
        self.assertIn("web-bundle", d.proposal["facets"])


class FacetMarkersTest(unittest.TestCase):
    def facets(self, paths, **kw):
        return propose(facts_json(paths, **kw)).proposal["facets"]

    def test_facet_markers_still_honour_the_ignore_list(self):
        self.assertEqual(self.facets(["docs/web/a.tsx"]), [])
        self.assertEqual(self.facets(["web/node_modules/x/a.tsx"]), [])
        self.assertIn("ui", self.facets(["web/a.tsx"]))
        self.assertEqual(self.facets(["docs/deploy/Dockerfile"]), [])

    def test_profile_and_approach_markers_still_honour_the_ignore_list(self):
        paths = ["docs/srv/contexts/a/public.py", "docs/srv/contexts/a/domain/d.py", "docs/srv/shared/x.py"]
        d = propose(facts_json(paths))
        self.assertNotEqual(d.proposal["profile"], "modular-monolith")
        self.assertEqual(d.proposal["approaches"], [])

    def test_min_distinct_counts_directories_not_files(self):
        one_dir = [f"web/src/locales/en/f{i}.json" for i in range(4)]
        self.assertNotIn("i18n", self.facets(one_dir))
        self.assertIn("i18n", self.facets([*one_dir, "web/src/locales/uk/f0.json"]))

    def test_sensitive_data_fires_on_two_model_files_and_not_on_one(self):
        marker = grep_for("sensitive-data", ["app/models/a.py", "app/models/b.py"], index=1)
        self.assertIn("sensitive-data", self.facets(["app/models/a.py", "app/models/b.py"], grep=[marker]))
        one = grep_for("sensitive-data", ["app/models/a.py"], index=1)
        self.assertNotIn("sensitive-data", self.facets(["app/models/a.py"], grep=[one]))

    def test_a_content_hit_in_a_test_file_is_ignored(self):
        marker = grep_for("sensitive-data", ["app/tests/a.py", "app/tests/b.py"], index=1)
        self.assertNotIn("sensitive-data", self.facets(["app/tests/a.py", "app/tests/b.py"], grep=[marker]))

    def test_a_content_hit_in_an_ignored_path_is_ignored(self):
        marker = grep_for("sensitive-data", ["docs/models/a.sql", "docs/models/b.sql"], index=1)
        self.assertNotIn("sensitive-data", self.facets(["docs/models/a.sql", "docs/models/b.sql"], grep=[marker]))

    def test_code_intel_and_worklog_come_from_the_overlay_facts(self):
        got = self.facets([], registry=["graph"], overlay=["worklog"])
        self.assertEqual(got, ["code-intel", "worklog"])
        self.assertEqual(self.facets([]), [])


class ProcessTest(unittest.TestCase):
    def process(self, paths, **kw):
        return propose(facts_json(paths, **kw)).proposal["dims"]["process"]

    def test_spec_driven_from_openspec_config(self):
        self.assertEqual(self.process(["openspec/config.yaml"]), ["spec-driven"])

    def test_agent_team_from_two_agent_files_and_not_from_one(self):
        self.assertEqual(self.process([".cursor/rules/a", ".cursor/rules/b"]), ["agent-team"])
        self.assertEqual(self.process([".cursor/rules/a"]), [])

    def test_agent_team_from_claude_agents_markdown(self):
        # `.claude/agents/*.md` is the first marker of the value: markdown files are part of its definition
        self.assertEqual(self.process([".claude/agents/a.md", ".claude/agents/b.md"]), ["agent-team"])

    def test_solo_agent_alone(self):
        self.assertEqual(self.process([".cursorrules"]), ["solo-agent"])

    def test_a_process_marker_fires_on_a_markdown_file_the_catalogue_ignores_for_everything_else(self):
        # `ignore` holds `**/*.md` and `docs/**`; process markers see the whole tree (owner decision of 30.11)
        self.assertEqual(self.process(["CLAUDE.md"]), ["solo-agent"])
        self.assertEqual(self.process(["AGENTS.md"]), ["solo-agent"])
        self.assertEqual(self.process([".claude/agents/a.md", ".claude/agents/b.md"]), ["agent-team"])
        self.assertEqual(self.process(["openspec/project.md"]), ["spec-driven"])
        self.assertEqual(self.process(["docs/openspec/config.yaml"]), [], "a glob anchored at the root still means the root")

    def test_unless_still_works_with_markdown_markers(self):
        self.assertEqual(self.process(["CLAUDE.md", ".claude/agents/a.md", ".claude/agents/b.md"]), ["agent-team"])

    def test_unless_blocks_solo_agent_when_a_team_is_found(self):
        d = propose(facts_json([".cursorrules", ".cursor/rules/a", ".cursor/rules/b"]))
        self.assertEqual(d.proposal["dims"]["process"], ["agent-team"])
        solo = next(e for e in d.evidence["entries"] if e["id"] == "solo-agent")
        self.assertFalse(solo["proposed"])
        self.assertIn("agent-team", solo["note"])

    def test_human_team_from_codeowners_and_from_three_authors_in_200_commits(self):
        self.assertEqual(self.process([".github/CODEOWNERS"]), ["human-team"])
        self.assertEqual(self.process([], authors=[{"commits": 200, "distinct": 3}]), ["human-team"])
        self.assertEqual(self.process([], authors=[{"commits": 200, "distinct": 2}]), [])

    def test_only_the_number_of_authors_is_in_the_facts_and_the_evidence(self):
        d = propose(facts_json([], authors=[{"commits": 200, "distinct": 3}]))
        self.assertNotRegex(json.dumps(d.evidence), r"[\w.+-]+@[\w-]+\.[\w.]+")  # no e-mail address anywhere


class LevelTest(unittest.TestCase):
    def level(self, paths, closed_world=None, **kw):
        d = propose(facts_json(paths, closed_world=closed_world, **kw))
        return d.proposal["level"], d

    def strict_tree(self):
        a, ca = with_arch("server")
        b, cb = with_arch("web", 2)
        return [*a, *b, *GATES], {**ca, **cb}

    def test_every_root_with_a_closed_world_test_plus_gates_is_strict(self):
        paths, cw = self.strict_tree()
        self.assertEqual(self.level(paths, cw)[0], "strict")

    def test_one_root_without_closed_world_lowers_strict_to_standard(self):
        paths, cw = self.strict_tree()
        cw = {k: v for k, v in cw.items() if k.startswith("server")}
        level, d = self.level(paths, cw)
        self.assertEqual(level, "standard")
        self.assertIn("1 of 2 roots", d.evidence["level"]["reason"])

    def test_an_arch_test_file_with_zero_closed_world_lines_is_not_a_proof(self):
        paths, cw = self.strict_tree()
        self.assertEqual(self.level(paths, {k: 0 for k in cw})[0], "standard")

    def test_strict_needs_the_hook_tests_too(self):
        paths, cw = self.strict_tree()
        paths = [p for p in paths if "test-guards" not in p]
        level, d = self.level(paths, cw)
        self.assertEqual(level, "standard")
        self.assertIn("gate-hook-tests", d.evidence["level"]["reason"])

    def test_one_machine_check_is_standard_and_hooks_count(self):
        self.assertEqual(self.level([*code_root("app"), ".claude/hooks/guard-x.sh"])[0], "standard")
        self.assertEqual(self.level([*code_root("app"), "app/tests/test_architecture.py"])[0], "standard")

    def test_no_machine_check_is_baseline(self):
        self.assertEqual(self.level(code_root("app"))[0], "baseline")

    def test_build_graph_is_not_required_without_the_web_bundle_facet(self):
        paths, cw = self.strict_tree()
        self.assertNotIn("web-bundle", propose(facts_json(paths)).proposal["facets"])
        self.assertEqual(self.level(paths, cw)[0], "strict")

    def test_build_graph_is_required_with_the_web_bundle_facet_and_absence_lowers_the_level(self):
        paths, cw = self.strict_tree()
        bundle = [*paths, "web/a.html", "web/b.html"]
        grep = [grep_for("web-bundle", ["web/vite.config.ts"], index=0)]
        level, d = self.level(bundle, cw, grep=grep)
        self.assertIn("web-bundle", d.proposal["facets"])
        self.assertEqual(level, "standard")
        self.assertIn("build-graph", d.evidence["level"]["reason"])

    def test_build_graph_present_with_the_web_bundle_facet_keeps_strict(self):
        paths, cw = self.strict_tree()
        bundle = [*paths, "web/a.html", "web/b.html", "web/build/dist-graph.test.ts"]
        grep = [grep_for("web-bundle", ["web/vite.config.ts"], index=0)]
        self.assertEqual(self.level(bundle, cw, grep=grep)[0], "strict")

    def test_a_root_with_nine_source_files_is_not_a_root(self):
        small = code_root("tiny", n=9)
        big, cw = with_arch("server")
        level, d = self.level([*small, *big, *GATES], {**cw})
        self.assertEqual([r["path"] for r in d.stack_summary["roots"]], ["server"])
        self.assertEqual(level, "strict")  # the tiny root does not have to prove anything

    def test_a_root_with_ten_source_files_counts_and_must_prove_it(self):
        ten = code_root("ten", n=10)
        big, cw = with_arch("server")
        level, d = self.level([*ten, *big, *GATES], cw)
        self.assertEqual([r["path"] for r in d.stack_summary["roots"]], ["server", "ten"])
        self.assertEqual(level, "standard")

    def test_a_nested_root_is_not_counted_on_its_own(self):
        outer = [*code_root("app"), *code_root("app/inner", manifest="package.json", ext=".ts")]
        d = propose(facts_json(outer))
        self.assertEqual([r["path"] for r in d.stack_summary["roots"]], ["app"])

    def test_ignored_paths_do_not_make_a_root_or_a_check(self):
        d = propose(facts_json([*code_root("docs/app"), "docs/x/test_architecture.py"]))
        self.assertEqual(d.stack_summary["roots"], [])
        self.assertEqual(d.proposal["level"], "baseline")

    def test_the_level_evidence_is_a_table_check_by_root(self):
        paths, cw = self.strict_tree()
        _, d = self.level(paths, cw)
        rows = {t["check"]: t for t in d.evidence["level"]["table"]}
        self.assertEqual([r["root"] for r in rows["arch-test"]["rows"]], ["server", "web"])
        self.assertTrue(all(r["closed_world"] for r in rows["arch-test"]["rows"]))
        self.assertEqual(rows["arch-test"]["rows"][0]["files"][0]["path"], "server/tests/test_architecture.py")


class NoDiscoveryDataTest(unittest.TestCase):
    """The old catalogue 5a0d2d7 has no ``ext.discovery``: only type and approaches are proposed."""

    def setUp(self):
        self.d = propose(facts_json([*code_root("app"), "app/domain/d.py", "openspec/config.yaml", "x.tsx"]), CAT_NO_DISCOVERY)

    def test_only_the_type_and_the_approaches_are_proposed(self):
        self.assertEqual(self.d.proposal["approaches"], ["ddd"])
        self.assertEqual(self.d.proposal["facets"], [])
        self.assertEqual(self.d.proposal["dims"].get("process", []), [])

    def test_the_level_is_standard_and_the_notes_say_why(self):
        self.assertEqual(self.d.proposal["level"], "standard")
        self.assertTrue(any("no discovery data in catalogue" in n for n in self.d.evidence["notes"]))

    def test_the_profile_falls_back_to_none(self):
        self.assertEqual(self.d.proposal["profile"], "none")


class DeterminismTest(unittest.TestCase):
    def shuffled(self, data, seed):
        rng = random.Random(seed)
        out = json.loads(json.dumps(data))
        rng.shuffle(out["paths"])
        rng.shuffle(out["grep"])
        for g in out["grep"]:
            rng.shuffle(g["files"])
        items = list(out["closed_world"].items())
        rng.shuffle(items)
        out["closed_world"] = dict(items)
        out["registry"] = list(reversed(out["registry"]))
        for root, deps in list(out["deps"].items()):
            rng.shuffle(deps)
        keys = list(out["deps"])
        rng.shuffle(keys)
        out["deps"] = {k: out["deps"][k] for k in keys}
        return out

    def test_the_order_of_paths_matches_and_dependencies_does_not_change_the_result(self):
        for name in (SAMPLE_SNAPSHOT, DEMO_SNAPSHOT):
            base = propose(snapshot(name))
            for seed in (1, 2, 3):
                again = propose(self.shuffled(snapshot(name), seed))
                self.assertEqual(again.proposal_hash, base.proposal_hash, name)
                self.assertEqual(canonical(again.evidence), canonical(base.evidence), name)
                self.assertEqual(canonical(again.stack_summary), canonical(base.stack_summary), name)

    def test_the_hash_differs_when_the_proposal_differs(self):
        a = propose(snapshot(SAMPLE_SNAPSHOT)).proposal_hash
        b = propose(snapshot(DEMO_SNAPSHOT)).proposal_hash
        self.assertNotEqual(a, b)

    def test_the_hash_is_a_sha256_hex_and_two_runs_agree(self):
        one, two = propose(snapshot(SAMPLE_SNAPSHOT)), propose(snapshot(SAMPLE_SNAPSHOT))
        self.assertRegex(one.proposal_hash, r"^[0-9a-f]{64}$")
        self.assertEqual(one.proposal_hash, two.proposal_hash)

    def test_the_input_snapshot_is_not_mutated(self):
        data = snapshot(SAMPLE_SNAPSHOT)
        before = json.dumps(data, sort_keys=True)
        propose(data)
        self.assertEqual(json.dumps(data, sort_keys=True), before)

    def test_examples_are_the_first_five_alphabetically_whatever_the_input_order(self):
        paths = [f"srv/contexts/c{i}/public.py" for i in range(9)] + ["srv/shared/x.py"]
        d = propose(facts_json(list(reversed(paths))))
        entry = next(e for e in d.evidence["entries"] if e["id"] == "modular-monolith")
        ex = entry["markers"][0]["examples"]
        self.assertEqual(len(ex), 5)
        self.assertEqual(ex, sorted(ex))
        self.assertEqual(ex[0], "srv/contexts/c0/public.py")


if __name__ == "__main__":
    unittest.main()
