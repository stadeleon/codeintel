"""Evaluators of the structure (PLAN 2B, Task B5, DESIGN 15.3) on small synthetic trees and on the REAL file lists of Sample
(``sample-6042c4c``) and Demo (``demo-7c1896b``).

The evaluators know no directory names: everything comes from DATA, here the real ``/discovery/bindings.yaml`` and the real
layer tables of catalogue 363c36b (hexagonal: domain, ports, application, public, adapters/driving, adapters/driven, testing;
layered: domain, application, presentation, infrastructure). Every evaluator has a tree with a deliberate violation (caught, with
place and line) and a clean one (0 findings). A rule with nothing to evaluate is ``not-applicable`` with a reason, never "passed".
"""
import ast
import json
import random
import unittest
from collections import Counter
from pathlib import Path

import yaml

from discovery_support import parse_cat, propose, snapshot
from domain.discovery.evaluators import (EVALUATED, HOST, NOT_APPLICABLE, PARTIAL, PARTIAL_NOTE, StructureInput, evaluate_all)
from support import TESTDATA
from domain.discovery.structure import Allowance, low_kind_breach
from domain.discovery.structure import (ImportEdge, StructureSpec, classify_all, layer_model, layer_dirs, classify, parse_spec, spec_digest,
                                        with_project_block)

BINDINGS = Path("/discovery/bindings.yaml")
SERVER_DIR = Path(__file__).resolve().parent.parent


def real_spec() -> StructureSpec:
    return parse_spec(yaml.safe_load(BINDINGS.read_text(encoding="utf-8")))


def project_spec(project: str) -> StructureSpec:
    """The spec of a project as the service builds it: ``bindings.yaml`` under the ``structure:`` block of its mapping file."""
    from domain.mapping import parse_mapping

    mapping = parse_mapping(yaml.safe_load((TESTDATA / "mappings" / f"{project}.yaml").read_text(encoding="utf-8")), project)
    return with_project_block(real_spec(), mapping.structure)


SPEC = real_spec()
CATALOGUE = parse_cat()[0]


def build(paths, edges=(), *, roots, approach="hexagonal", spec=SPEC) -> StructureInput:
    approaches = {approach} if isinstance(approach, str) else set(approach)
    model = layer_model(CATALOGUE.approaches, approaches, spec)
    classes = classify_all(paths, roots, spec, model)
    return StructureInput(tuple(roots), classes, tuple(ImportEdge(*e) if len(e) >= 3 else ImportEdge(e[0], e[1]) for e in edges),
                          model)


def run(rule_id: str, data: StructureInput, spec=SPEC):
    return next(r for r in evaluate_all(spec, data) if r.rule_id == rule_id)


def places(result):
    return [(f.path, f.line) for f in result.findings]


CTX = "web/src/contexts"
HEX_PATHS = [f"{CTX}/a/domain/x.ts", f"{CTX}/a/ports/p.ts", f"{CTX}/a/application/uc.ts", f"{CTX}/a/public.ts",
             f"{CTX}/a/adapters/driving/h.ts", f"{CTX}/a/adapters/driven/d.ts", f"{CTX}/a/testing/f.ts",
             f"{CTX}/b/domain/y.ts", f"{CTX}/b/application/uc.ts", f"{CTX}/b/public.ts", f"{CTX}/b/public-react.ts",
             "web/src/shared/s.ts", "web/src/main/boot.ts"]


def hexagonal(*edges):
    return build(HEX_PATHS, edges, roots=["web"])


class LayerDirectionHexagonalTest(unittest.TestCase):
    RULE = "ARCH-003"

    def test_domain_importing_a_driven_adapter_is_caught_with_place_and_line(self):
        r = run(self.RULE, hexagonal((f"{CTX}/a/domain/x.ts", f"{CTX}/a/adapters/driven/d.ts", 7)))
        self.assertEqual((r.state, places(r)), (EVALUATED, [(f"{CTX}/a/domain/x.ts", 7)]))
        self.assertIn("domain imports layer adapters/driven", r.findings[0].message)

    def test_the_legal_directions_are_clean_and_counted(self):
        r = run(self.RULE, hexagonal(
            (f"{CTX}/a/adapters/driving/h.ts", f"{CTX}/a/application/uc.ts", 1),
            (f"{CTX}/a/adapters/driven/d.ts", f"{CTX}/a/ports/p.ts", 2),
            (f"{CTX}/a/application/uc.ts", f"{CTX}/a/domain/x.ts", 3),
            (f"{CTX}/a/domain/x.ts", f"{CTX}/a/domain/x.ts", 4)))
        self.assertEqual((r.state, r.findings, r.checked), (EVALUATED, (), 4))

    def test_driving_to_driven_and_application_to_adapters_are_caught(self):
        r = run(self.RULE, hexagonal(
            (f"{CTX}/a/adapters/driving/h.ts", f"{CTX}/a/adapters/driven/d.ts", 1),
            (f"{CTX}/a/application/uc.ts", f"{CTX}/a/adapters/driving/h.ts", 2)))
        self.assertEqual(len(r.findings), 2)

    def test_testing_may_import_anything(self):
        r = run(self.RULE, hexagonal((f"{CTX}/a/testing/f.ts", f"{CTX}/a/adapters/driven/d.ts", 1),
                                     (f"{CTX}/a/testing/f.ts", "web/src/main/boot.ts", 2)))
        self.assertEqual(r.findings, ())

    def test_the_composition_root_may_import_anything(self):
        r = run(self.RULE, hexagonal(("web/src/main/boot.ts", f"{CTX}/a/adapters/driven/d.ts", 1),
                                     ("web/src/main/boot.ts", f"{CTX}/a/domain/x.ts", 2)))
        self.assertEqual(r.findings, ())

    def test_importing_the_composition_root_is_caught(self):
        r = run(self.RULE, hexagonal((f"{CTX}/a/application/uc.ts", "web/src/main/boot.ts", 5)))
        self.assertEqual(places(r), [(f"{CTX}/a/application/uc.ts", 5)])
        self.assertIn("composition root", r.findings[0].message)

    def test_the_shared_kernel_importing_a_context_is_caught_and_a_context_importing_shared_is_not(self):
        r = run(self.RULE, hexagonal(("web/src/shared/s.ts", f"{CTX}/a/domain/x.ts", 3),
                                     (f"{CTX}/a/domain/x.ts", "web/src/shared/s.ts", 4)))
        self.assertEqual(places(r), [("web/src/shared/s.ts", 3)])

    def test_layers_of_different_contexts_are_not_compared(self):
        r = run(self.RULE, hexagonal((f"{CTX}/a/domain/x.ts", f"{CTX}/b/public.ts", 1)))
        self.assertEqual(r.findings, ())  # that is the business of public-only and the arrow map

    def test_an_edge_with_an_unknown_file_is_skipped_not_a_crash(self):
        r = run(self.RULE, hexagonal((f"{CTX}/a/domain/x.ts", "web/vendor/ghost.ts", 1)))
        self.assertEqual(r.findings, ())

    def test_the_public_file_may_import_domain_and_ports_but_a_surface_reaching_into_the_use_cases_is_a_finding(self):
        ok = run(self.RULE, hexagonal((f"{CTX}/a/public.ts", f"{CTX}/a/domain/x.ts", 1), (f"{CTX}/a/public.ts", f"{CTX}/a/ports/p.ts", 2)))
        self.assertEqual(ok.findings, ())  # the arrow of the layer table: public -> [domain, ports, public]
        bad = run(self.RULE, hexagonal((f"{CTX}/a/public.ts", f"{CTX}/a/application/uc.ts", 3)))
        self.assertEqual(places(bad), [(f"{CTX}/a/public.ts", 3)])

    def test_the_findings_are_sorted_whatever_the_order_of_the_edges(self):
        edges = [(f"{CTX}/a/domain/x.ts", f"{CTX}/a/adapters/driven/d.ts", n) for n in (9, 2, 5)]
        r = run(self.RULE, hexagonal(*edges))
        self.assertEqual([line for _, line in places(r)], [2, 5, 9])


LAYERED_PATHS = ["api/app/routers/r.py", "api/app/services/s.py", "api/app/models/m.py", "api/app/infrastructure/db.py",
                 "api/app/storage/repo.py",
                 "api/app/main.py"]


def layered(*edges, paths=LAYERED_PATHS, spec=SPEC):
    return build(paths, edges, roots=["api"], approach="layered", spec=spec)


class LayerDirectionLayeredTest(unittest.TestCase):
    RULE = "ARCH-003"

    def test_directory_names_stand_for_layers_through_the_aliases_of_the_data(self):
        classes = layered().classes
        self.assertEqual([classes[p].layer for p in LAYERED_PATHS[:4]],
                         ["presentation", "application", "domain", "infrastructure"])

    def test_a_name_the_data_maps_to_a_layer_is_that_layer_even_when_the_catalogue_has_one_of_the_same_meaning(self):
        self.assertEqual(layered().classes["api/app/storage/repo.py"].layer, "application")  # bindings.yaml: storage -> application

    def test_models_importing_services_is_caught(self):
        r = run(self.RULE, layered(("api/app/models/m.py", "api/app/services/s.py", 3)))
        self.assertEqual(places(r), [("api/app/models/m.py", 3)])
        self.assertIn("domain imports layer application", r.findings[0].message)

    def test_services_importing_routers_is_caught_and_routers_importing_services_is_not(self):
        r = run(self.RULE, layered(("api/app/services/s.py", "api/app/routers/r.py", 1),
                                   ("api/app/routers/r.py", "api/app/services/s.py", 2)))
        self.assertEqual(places(r), [("api/app/services/s.py", 1)])

    def test_infrastructure_may_import_application_and_domain(self):
        r = run(self.RULE, layered(("api/app/infrastructure/db.py", "api/app/models/m.py", 1), ("api/app/infrastructure/db.py", "api/app/services/s.py", 2)))
        self.assertEqual(r.findings, ())

    def test_without_aliases_a_layered_tree_has_no_layers_and_the_rule_is_not_applicable_with_a_reason(self):
        no_aliases = parse_spec({"schema": 1, "evaluators": {"ARCH-003": {"evaluator": "layer-direction", "edges": "imports"}},
                                 "roles": {}})
        r = run(self.RULE, layered(("api/app/models/m.py", "api/app/services/s.py", 3), paths=LAYERED_PATHS[:3], spec=no_aliases), spec=no_aliases)
        self.assertEqual(r.state, NOT_APPLICABLE)
        self.assertIn("layer_aliases", r.reason)
        self.assertEqual(r.findings, ())

    def test_when_no_selected_approach_has_a_layer_table_the_rule_is_not_applicable(self):
        data = build(LAYERED_PATHS, [("api/app/models/m.py", "api/app/services/s.py", 1)], roots=["api"], approach="ddd")
        r = run(self.RULE, data)
        self.assertEqual(r.state, NOT_APPLICABLE)
        self.assertIn("layer table", r.reason)

    def test_with_two_selected_approaches_the_table_of_the_first_in_catalogue_order_wins(self):
        data = build(LAYERED_PATHS, roots=["api"], approach=("layered", "hexagonal"))
        self.assertEqual(data.model.approach, "hexagonal")


class ClosedWorldTest(unittest.TestCase):
    RULE = "ARCH-002"

    def test_three_unclassified_files_are_one_finding_with_the_count_and_examples(self):
        paths = HEX_PATHS + ["web/src/misc/a.ts", "web/src/misc/b.ts", "web/src/misc/c.ts"]
        r = run(self.RULE, build(paths, roots=["web"]))
        self.assertEqual((r.state, len(r.findings)), (EVALUATED, 1))
        f = r.findings[0]
        self.assertEqual(f.path, "web")
        self.assertIn("3 source file(s)", f.message)
        for name in ("a.ts", "b.ts", "c.ts"):
            self.assertIn(f"web/src/misc/{name}", f.message)

    def test_a_fully_classified_tree_is_clean(self):
        r = run(self.RULE, build(HEX_PATHS, roots=["web"]))
        self.assertEqual((r.state, r.findings, r.checked), (EVALUATED, (), 1))

    def test_the_examples_are_capped_by_the_data_and_the_count_stays_whole(self):
        paths = HEX_PATHS + [f"web/src/misc/f{i:02d}.ts" for i in range(25)]
        r = run(self.RULE, build(paths, roots=["web"]))  # closed_world_examples: 20 in bindings.yaml
        msg = r.findings[0].message
        self.assertIn("25 source file(s)", msg)
        self.assertEqual(msg.count("web/src/misc/f"), 20)
        self.assertTrue(msg.endswith("…"))

    def test_one_finding_per_root(self):
        paths = HEX_PATHS + ["web/src/misc/a.ts", "server/domain/d.py", "server/x/loose.py"]
        r = run(self.RULE, build(paths, roots=["web", "server"]))
        self.assertEqual(sorted(f.path for f in r.findings), ["server", "web"])

    def test_a_root_with_no_layers_is_left_alone_and_with_none_at_all_the_rule_is_not_applicable(self):
        r = run(self.RULE, build(["tools/a.py", "tools/b.py"], roots=["tools"]))
        self.assertEqual(r.state, NOT_APPLICABLE)
        self.assertIn("no root", r.reason)

    def test_testing_files_and_shared_and_the_composition_root_are_roles_not_loose(self):
        r = run(self.RULE, build(HEX_PATHS + ["web/src/foo.test.ts"], roots=["web"]))
        self.assertEqual(r.findings, ())

    def test_files_outside_any_root_are_not_counted(self):
        r = run(self.RULE, build(HEX_PATHS + ["scripts/tool.ts"], roots=["web"]))
        self.assertEqual(r.findings, ())


class PublicOnlyTest(unittest.TestCase):
    RULE = "ARCH-009"

    def test_an_import_into_another_contexts_domain_is_caught(self):
        r = run(self.RULE, hexagonal((f"{CTX}/a/application/uc.ts", f"{CTX}/b/domain/y.ts", 6)))
        self.assertEqual(places(r), [(f"{CTX}/a/application/uc.ts", 6)])
        self.assertIn("not the surface of context", r.findings[0].message)

    def test_an_import_of_public_and_of_public_react_is_allowed(self):
        r = run(self.RULE, hexagonal((f"{CTX}/a/application/uc.ts", f"{CTX}/b/public.ts", 1),
                                     (f"{CTX}/a/adapters/driving/h.ts", f"{CTX}/b/public-react.ts", 2)))
        self.assertEqual(r.findings, ())
        self.assertEqual(r.checked, 2)

    def test_the_result_is_partial_and_says_the_arrow_map_is_not_checked_even_when_clean(self):
        r = run(self.RULE, hexagonal((f"{CTX}/a/application/uc.ts", f"{CTX}/b/public.ts", 1)))
        self.assertEqual((r.state, r.reason), (PARTIAL, PARTIAL_NOTE))
        self.assertIn("arrow map", r.reason)

    def test_an_import_inside_one_context_and_a_test_importing_a_context_are_not_edges_of_the_rule(self):
        r = run(self.RULE, hexagonal((f"{CTX}/a/application/uc.ts", f"{CTX}/a/domain/x.ts", 1),
                                     (f"{CTX}/a/testing/f.ts", f"{CTX}/b/domain/y.ts", 2)))
        self.assertEqual((r.findings, r.checked), ((), 0))

    def test_without_contexts_the_rule_is_not_applicable(self):
        r = run(self.RULE, build(["api/app/services/s.py"], roots=["api"], approach="layered"))
        self.assertEqual(r.state, NOT_APPLICABLE)
        self.assertIn("no bounded contexts", r.reason)


class ContextAcyclicTest(unittest.TestCase):
    RULE = "ARCH-010"

    def tree(self, names, *pairs):
        paths = [f"{CTX}/{n}/public.ts" for n in names] + [f"{CTX}/{n}/application/uc.ts" for n in names]
        return build(paths, [(f"{CTX}/{a}/application/uc.ts", f"{CTX}/{b}/public.ts", i + 1) for i, (a, b) in enumerate(pairs)],
                     roots=["web"])

    def test_a_two_context_cycle_is_one_finding_with_the_path_and_the_links(self):
        r = run(self.RULE, self.tree("ab", ("a", "b"), ("b", "a")))
        self.assertEqual((r.state, len(r.findings)), (EVALUATED, 1))
        msg = r.findings[0].message
        self.assertIn(f"{CTX}/a -> {CTX}/b -> {CTX}/a", msg)
        self.assertIn(f"at {CTX}/a/application/uc.ts:1", msg)

    def test_a_three_context_cycle_is_one_finding(self):
        r = run(self.RULE, self.tree("abc", ("a", "b"), ("b", "c"), ("c", "a")))
        self.assertEqual(len(r.findings), 1)
        self.assertIn(f"{CTX}/a -> {CTX}/b -> {CTX}/c -> {CTX}/a", r.findings[0].message)

    def test_an_acyclic_map_is_clean(self):
        r = run(self.RULE, self.tree("abc", ("a", "b"), ("b", "c"), ("a", "c")))
        self.assertEqual((r.state, r.findings, r.checked), (EVALUATED, (), 3))

    def test_two_disjoint_cycles_are_two_findings(self):
        r = run(self.RULE, self.tree("abcd", ("a", "b"), ("b", "a"), ("c", "d"), ("d", "c")))
        self.assertEqual(len(r.findings), 2)

    def test_an_import_of_a_non_surface_file_is_not_an_edge_of_the_map(self):
        paths = [f"{CTX}/a/public.ts", f"{CTX}/a/domain/x.ts", f"{CTX}/b/public.ts", f"{CTX}/b/domain/y.ts"]
        data = build(paths, [(f"{CTX}/a/domain/x.ts", f"{CTX}/b/public.ts", 1), (f"{CTX}/b/domain/y.ts", f"{CTX}/a/domain/x.ts", 2)],
                     roots=["web"])
        self.assertEqual(run(self.RULE, data).findings, ())  # b -> a goes to a domain file: that is public-only's finding

    def test_a_duplicate_edge_does_not_make_a_second_cycle(self):
        r = run(self.RULE, self.tree("ab", ("a", "b"), ("a", "b"), ("b", "a")))
        self.assertEqual(len(r.findings), 1)

    def test_without_contexts_it_is_not_applicable(self):
        r = run(self.RULE, build(["api/app/services/s.py"], roots=["api"], approach="layered"))
        self.assertEqual(r.state, NOT_APPLICABLE)


class CrossRootTest(unittest.TestCase):
    RULE = "ARCH-030"
    PATHS = ["web/src/a.ts", "web/src/b.ts", "server/app/x.py", "server/app/y.py", "server/tests/test_x.py"]

    def tree(self, *edges):
        return build(self.PATHS, edges, roots=["web", "server"])

    def test_an_import_between_two_roots_is_caught(self):
        r = run(self.RULE, self.tree(("web/src/a.ts", "server/app/x.py", 4)))
        self.assertEqual((r.state, places(r)), (EVALUATED, [("web/src/a.ts", 4)]))
        self.assertIn("another root server", r.findings[0].message)

    def test_imports_inside_one_root_are_clean_and_counted(self):
        r = run(self.RULE, self.tree(("web/src/a.ts", "web/src/b.ts", 1), ("server/app/x.py", "server/app/y.py", 2)))
        self.assertEqual((r.findings, r.checked), ((), 2))

    def test_a_test_may_cross_the_root(self):
        r = run(self.RULE, self.tree(("server/tests/test_x.py", "web/src/a.ts", 1)))
        self.assertEqual(r.findings, ())

    def test_a_single_root_is_not_applicable(self):
        r = run(self.RULE, build(self.PATHS[:2], roots=["web"]))
        self.assertEqual(r.state, NOT_APPLICABLE)
        self.assertIn("single code root", r.reason)


class SemgrepBindingsAndDataTest(unittest.TestCase):
    def test_semgrep_rules_run_on_the_host_not_here(self):
        results = evaluate_all(SPEC, hexagonal())
        host = {r.rule_id: r for r in results if r.state == HOST}
        self.assertEqual(sorted(host), ["ARCH-004", "ARCH-006"])
        self.assertTrue(all(r.findings == () and r.checked == 0 for r in host.values()))

    def test_one_result_per_binding_in_the_order_of_the_file(self):
        self.assertEqual([r.rule_id for r in evaluate_all(SPEC, hexagonal())], [b.rule_id for b in SPEC.bindings])

    def test_a_rule_that_is_not_in_the_bindings_has_no_result_here(self):
        self.assertNotIn("ARCH-001", [r.rule_id for r in evaluate_all(SPEC, hexagonal())])  # the caller marks it "not evaluated"

    def test_the_project_block_wins_over_bindings_by_role_and_by_approach(self):
        merged = with_project_block(SPEC, {"roles": {"testing": {"kind": "testing", "globs": ["**/specs/"]}},
                                           "layer_aliases": {"layered": {"presentation": ["views"]}}})
        self.assertEqual(next(r for r in merged.roles if r.name == "testing").globs, ("**/specs/",))
        self.assertEqual(merged.layer_aliases["layered"], {"presentation": ("views",)})
        self.assertEqual(SPEC.layer_aliases["layered"]["presentation"], ("routers", "handler", "schemas"))  # the file itself is untouched
        classes = classify_all(["api/app/views/v.py", "api/app/routers/r.py"], ["api"], merged,
                               layer_model(CATALOGUE.approaches, {"layered"}, merged))
        self.assertEqual((classes["api/app/views/v.py"].layer, classes["api/app/routers/r.py"].layer), ("presentation", None))

    def test_a_broken_project_block_is_an_error_naming_the_field(self):
        for block, field in (({"roles": {"x": {"kind": "nonsense", "globs": ["a"]}}}, "structure.roles.x.kind"),
                             ({"matrix_depth": 0}, "structure.matrix_depth"), ({"stray": 1}, "structure")):
            with self.subTest(block=block):
                with self.assertRaises(ValueError) as cm:
                    with_project_block(SPEC, block)
                self.assertIn(field, str(cm.exception))

    def test_bindings_validation_names_the_field(self):
        for doc, field in (({"schema": 2}, "schema"), ({"schema": 1, "evaluators": {"X": {"evaluator": "magic"}}}, "evaluators.X.evaluator"),
                           ({"schema": 1, "evaluators": {"X": {"evaluator": "semgrep"}}}, "evaluators.X.config"),
                           ({"schema": 1, "evaluators": {"X": {"evaluator": "closed-world", "edges": "graph"}}}, "evaluators.X.edges")):
            with self.subTest(doc=doc):
                with self.assertRaises(ValueError) as cm:
                    parse_spec(doc)
                self.assertIn(field, str(cm.exception))

    def test_the_digest_changes_with_any_data_of_the_spec(self):
        base = spec_digest(SPEC)
        self.assertEqual(base, spec_digest(real_spec()))
        self.assertNotEqual(base, spec_digest(with_project_block(SPEC, {"matrix_depth": 3})))
        self.assertNotEqual(base, spec_digest(with_project_block(SPEC, {"layer_aliases": {"layered": {"domain": ["entities"]}}})))


class SemgrepScopeTest(unittest.TestCase):
    """``scope_layer`` of a Semgrep binding: the directories of that layer are the scan scope (``layer_dirs``), and a commit with none of them
    has nothing for the rule to scan (``_host_rule``: not applicable, not an unmeasured scan)."""

    def test_the_bindings_of_the_two_semgrep_rules_name_the_domain_layer(self):
        self.assertEqual({b.rule_id: b.scope_layer for b in SPEC.bindings if b.evaluator == "semgrep"}, {"ARCH-004": "domain", "ARCH-006": "domain"})
        self.assertTrue(all(b.scope_layer is None for b in SPEC.bindings if b.evaluator != "semgrep"))

    def test_the_directories_of_a_layer_are_its_name_and_the_aliases_of_the_data(self):
        self.assertEqual(layer_dirs(hexagonal().model, "domain"), ("domain",))
        self.assertEqual(layer_dirs(layered().model, "domain"), ("domain", "models"))
        self.assertEqual(layer_dirs(layered().model, "presentation"), ("presentation", "routers", "handler", "schemas"))

    def test_a_layer_the_approach_does_not_have_and_no_model_at_all_have_no_directories(self):
        self.assertEqual(layer_dirs(hexagonal().model, "presentation"), ())
        self.assertEqual(layer_dirs(None, "domain"), ())

    def test_the_aliases_of_the_project_block_are_the_scope(self):
        spec = with_project_block(SPEC, {"layer_aliases": {"layered": {"domain": ["entities"]}}})
        self.assertEqual(layer_dirs(layered(spec=spec).model, "domain"), ("domain", "entities"))

    def test_a_commit_with_a_domain_directory_is_left_to_the_host(self):
        for data in (hexagonal(), layered()):
            with self.subTest(approach=data.model.approach):
                r = run("ARCH-004", data)
                self.assertEqual((r.state, r.findings), (HOST, ()))

    def test_a_commit_without_a_directory_of_the_layer_is_not_applicable_and_says_which_names_it_looked_for(self):
        data = layered(paths=["api/app/routers/r.py", "api/app/services/s.py"])
        for rule in ("ARCH-004", "ARCH-006"):
            with self.subTest(rule=rule):
                r = run(rule, data)
                self.assertEqual(r.state, NOT_APPLICABLE)
                self.assertIn("domain, models", r.reason)

    def test_a_hexagonal_commit_without_a_domain_directory_is_not_applicable(self):
        data = build([f"{CTX}/a/ports/p.ts", f"{CTX}/a/application/uc.ts"], roots=["web"])
        self.assertEqual(run("ARCH-006", data).state, NOT_APPLICABLE)

    def test_an_approach_without_the_layer_is_not_applicable_and_says_so(self):
        data = build(LAYERED_PATHS, roots=["api"], approach="ddd")
        r = run("ARCH-004", data)
        self.assertEqual(r.state, NOT_APPLICABLE)
        self.assertIn("no layer domain", r.reason)

    def test_a_semgrep_binding_without_a_scope_layer_is_always_the_hosts(self):
        spec = parse_spec({"schema": 1, "evaluators": {"X-1": {"evaluator": "semgrep", "config": "c.yml"}}, "roles": {}})
        data = build([f"{CTX}/a/ports/p.ts"], roots=["web"], spec=spec)
        self.assertEqual(run("X-1", data, spec=spec).state, HOST)

    def test_the_scope_layer_is_read_and_a_stray_key_is_still_refused(self):
        spec = parse_spec({"schema": 1, "evaluators": {"X-1": {"evaluator": "semgrep", "config": "c.yml", "scope_layer": "domain"}}, "roles": {}})
        self.assertEqual(spec.bindings[0].scope_layer, "domain")
        with self.assertRaises(ValueError) as cm:
            parse_spec({"schema": 1, "evaluators": {"X-1": {"evaluator": "semgrep", "config": "c.yml", "scope": "domain"}}, "roles": {}})
        self.assertIn("evaluators.X-1", str(cm.exception))

    def test_the_scope_layer_is_part_of_the_digest_so_a_change_recounts_the_structure(self):
        def digest(layer):
            body = {"evaluator": "semgrep", "config": "c.yml", **({"scope_layer": layer} if layer else {})}
            return spec_digest(parse_spec({"schema": 1, "evaluators": {"X-1": body}, "roles": {}}))

        self.assertNotEqual(digest("domain"), digest(None))
        self.assertNotEqual(digest("domain"), digest("application"))
        self.assertEqual(digest("domain"), digest("domain"))


class DeterminismTest(unittest.TestCase):
    def test_a_shuffled_edge_list_gives_the_same_results(self):
        edges = [(f"{CTX}/a/domain/x.ts", f"{CTX}/a/adapters/driven/d.ts", 7), (f"{CTX}/a/application/uc.ts", f"{CTX}/b/domain/y.ts", 6),
                 (f"{CTX}/a/application/uc.ts", f"{CTX}/b/public.ts", 2), (f"{CTX}/b/application/uc.ts", f"{CTX}/a/public.ts", 3),
                 ("web/src/shared/s.ts", f"{CTX}/a/domain/x.ts", 4), (f"{CTX}/a/application/uc.ts", "web/src/main/boot.ts", 5)]
        first = evaluate_all(SPEC, hexagonal(*edges))
        for seed in range(5):
            shuffled = edges[:]
            random.Random(seed).shuffle(shuffled)
            self.assertEqual(evaluate_all(SPEC, hexagonal(*shuffled)), first)

    def test_the_input_order_of_the_paths_does_not_matter_either(self):
        a = classify_all(HEX_PATHS, ["web"], SPEC, layer_model(CATALOGUE.approaches, {"hexagonal"}, SPEC))
        b = classify_all(list(reversed(HEX_PATHS)), ["web"], SPEC, layer_model(CATALOGUE.approaches, {"hexagonal"}, SPEC))
        self.assertEqual(list(a.items()), list(b.items()))


class NoLiteralsOfProjectsTest(unittest.TestCase):
    """The names of directories, layers and roles are data: no code of the structure step may spell them (PLAN 2B constraint)."""

    # "shared" and "testing" are ROLE KINDS: the vocabulary of what the code understands (structure.py), not names of directories
    FORBIDDEN = {"routers", "services", "models", "contexts", "public", "domain", "application", "adapters", "presentation",
                 "infrastructure", "main", "ports", "tests", "handler", "storage"}
    FILES = ("domain/discovery/structure.py", "domain/discovery/evaluators.py", "domain/discovery/matrix.py",
             "adapters/driven/bindings_yaml.py", "adapters/driven/import_scanner.py", "application/structure_step.py")

    @staticmethod
    def strings(tree):
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body \
                    and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                docstrings.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                yield node.value

    def test_no_string_constant_names_a_directory_a_layer_or_a_role(self):
        found = {}
        for rel in self.FILES:
            path = SERVER_DIR / rel
            if not path.is_file():
                continue
            hits = sorted({s for s in self.strings(ast.parse(path.read_text(encoding="utf-8")))
                           if s.strip("/*.").lower() in self.FORBIDDEN or any(f"/{w}/" in s for w in self.FORBIDDEN)})
            if hits:
                found[rel] = hits
        self.assertEqual(found, {})

    def test_the_check_is_not_vacuous(self):
        tree = ast.parse('"""doc routers"""\nx = "services"\ny = ["a", "contexts"]\n')
        self.assertEqual(sorted(self.strings(tree)), ["a", "contexts", "services"])


class RealTreesTest(unittest.TestCase):
    """The REAL file lists of the two projects (``testdata/discovery``): classification of known files and the closed world."""

    @classmethod
    def setUpClass(cls):
        cls.trees, cls.specs = {}, {}
        for name, approach, project in (("sample-6042c4c", "hexagonal", "sample"), ("demo-7c1896b", "layered", "demo")):
            data = snapshot(name)
            cls.specs[name] = project_spec(project)  # the way the live path does it: bindings.yaml under the project's `structure:` block
            roots = [r["path"] for r in propose(data).stack_summary["roots"]]
            paths = [p for p in data["paths"] if p.endswith((".py", ".ts", ".tsx", ".go"))]
            cls.trees[name] = build(paths, roots=roots, approach=approach, spec=cls.specs[name])
            cls.bare = getattr(cls, "bare", {})
            cls.bare[name] = build(paths, roots=roots, approach=approach)  # the shared bindings alone

    def test_sample_surfaces_and_layers_of_known_files(self):
        c = self.trees["sample-6042c4c"].classes
        for path, layer, kind in (("web/src/contexts/avatar/public.ts", "public", "surface"),
                                  ("server/contexts/live/public.py", "public", "surface"),
                                  ("web/src/contexts/avatar/domain/pack.ts", "domain", None),
                                  ("web/src/main/react-islands.ts", None, "composition-root")):
            with self.subTest(path=path):
                self.assertEqual((c[path].layer, c[path].kind), (layer, kind))
        self.assertEqual(c["web/src/contexts/avatar/domain/pack.ts"].context, "web/src/contexts/avatar")

    def test_sample_has_four_roots_and_the_contexts_of_adr_0010(self):
        d = self.trees["sample-6042c4c"]
        self.assertEqual(set(d.roots), {"helper", "server", "tools", "web"})
        web = {c.context for p, c in d.classes.items() if c.context and p.startswith("web/src/")}
        self.assertTrue({"web/src/contexts/avatar", "web/src/contexts/live", "web/src/contexts/studio"} <= web)

    def test_demo_layers_follow_the_aliases_in_the_data(self):
        c = self.trees["demo-7c1896b"].classes
        self.assertEqual((c["api/app/services/mod_1886.py"].layer, c["api/app/routers/auth.py"].layer,
                          c["api/app/models/mod_1832.py"].layer), ("application", "presentation", "domain"))

    def test_demo_tests_are_testing_and_not_layers(self):
        c = self.trees["demo-7c1896b"].classes
        tests = [v for p, v in c.items() if p.startswith("api/tests/")]
        self.assertTrue(tests)
        self.assertEqual({(v.layer, v.kind) for v in tests}, {("testing", "testing")})

    def test_demo_closed_world_reports_loose_files_per_root_with_counts(self):
        r = run("ARCH-002", self.trees["demo-7c1896b"])
        by = {f.path: f.message for f in r.findings}
        self.assertEqual(r.state, EVALUATED)
        self.assertIn("api", by)
        self.assertRegex(by["api"], r"^\d+ source file\(s\) belong to no layer or role")

    def test_sample_closed_world_is_zero_with_its_project_block_as_its_own_structure_tests_say(self):
        r = run("ARCH-002", self.trees["sample-6042c4c"], spec=self.specs["sample-6042c4c"])
        self.assertEqual([f.path for f in r.findings], [])

    def test_a_project_using_the_shared_bindings_only_does_not_inherit_the_sample_scope(self):
        r = run("ARCH-002", self.bare["sample-6042c4c"])
        self.assertTrue(r.findings, "the ignore globs and helper roles are Sample's own: the shared file must not hide these files")

    def test_the_demo_spec_is_the_shared_bindings_alone(self):
        self.assertNotEqual(spec_digest(self.specs["sample-6042c4c"]), spec_digest(self.specs["demo-7c1896b"]))
        self.assertEqual(spec_digest(self.specs["demo-7c1896b"]), spec_digest(SPEC))


def classify_one(path, roots, *, spec=SPEC, approach="layered"):
    return classify(path, roots, spec, layer_model(CATALOGUE.approaches, {approach}, spec))


class GenericRolesTest(unittest.TestCase):
    """The generic roles of ``bindings.yaml``: entry points, cross-cutting infrastructure, and the order in which the kinds decide."""

    def test_entry_points_are_composition_roots_in_any_language(self):
        for path in ("gateway/cmd/server/main.go", "gateway/cmd/tool/x.go", "svc/main.go", "api/app/__main__.py", "api/manage.py",
                     "api/app/wsgi.py", "api/app/asgi.py", "api/app/main.py", "server.ts", "src/server.ts", "svc/server.ts", "svc/src/server.ts"):
            with self.subTest(path=path):
                c = classify_one(path, ["api", "gateway", "svc", "."])
                self.assertEqual(c.kind, "composition-root", c)

    def test_a_server_ts_deeper_than_the_entry_depth_is_not_an_entry_point(self):
        self.assertIsNone(classify_one("a/b/server.ts", ["a"]).kind)
        self.assertIsNone(classify_one("a/b/c/src/server.ts", ["a"]).kind)

    def test_index_ts_is_a_barrel_not_a_composition_root(self):
        for path in ("web/src/index.ts", "lib/index.ts", "svc/src/index.ts", "index.ts"):
            with self.subTest(path=path):
                self.assertIsNone(classify_one(path, ["web", "lib", "svc", "."]).kind)

    def test_cross_cutting_directories_are_shared(self):
        for path in ("api/app/config/settings.py", "gateway/internal/config/c.go", "gateway/internal/logx/l.go", "svc/logger/l.go",
                     "svc/logging/l.py", "svc/metrics/m.go", "svc/metrics/metricstest/t.go", "svc/health/h.go", "svc/telemetry/t.ts",
                     "svc/constants/k.ts"):
            with self.subTest(path=path):
                c = classify_one(path, ["api", "gateway", "svc"])
                self.assertEqual((c.kind, c.role), ("shared", "cross_cutting"), c)

    def test_a_file_that_is_only_named_like_a_cross_cutting_directory_is_not_shared(self):
        self.assertIsNone(classify_one("api/app/services/x/config.py", ["api"]).kind)
        self.assertEqual(classify_one("api/app/services/x/config.py", ["api"]).layer, "application")
        self.assertIsNone(classify_one("web/src/contexts/a/application/settings.py", ["web"], approach="hexagonal").kind)
        self.assertEqual(classify_one("web/src/contexts/a/application/settings.py", ["web"], approach="hexagonal").layer, "application")

    def test_an_explicit_layer_member_beats_a_generic_shared_glob_and_keeps_kind_none(self):
        spec = with_project_block(SPEC, {"roles": {"my_config": {"kind": "layer-member", "layer": "domain", "globs": ["api/app/config/"]}}})
        mine = classify_one("api/app/config/settings.py", ["api"], spec=spec)
        self.assertEqual((mine.layer, mine.kind, mine.role), ("domain", None, "my_config"))
        self.assertEqual(classify_one("api/app/config/settings.py", ["api"]).kind, "shared", "without the project's statement the generic role wins")

    def test_composition_root_and_testing_still_beat_a_layer_member(self):
        spec = with_project_block(SPEC, {"roles": {"all_go": {"kind": "layer-member", "layer": "domain", "globs": ["svc/**"]}}})
        self.assertEqual(classify_one("svc/cmd/x/main.go", ["svc"], spec=spec).kind, "composition-root")
        self.assertEqual(classify_one("svc/pkg/a_test.go", ["svc"], spec=spec).kind, "testing")
        self.assertEqual(classify_one("svc/pkg/a.go", ["svc"], spec=spec).layer, "domain")

    def test_a_layer_member_beats_a_surface_glob_too(self):
        spec = with_project_block(SPEC, {"roles": {"mine": {"kind": "layer-member", "layer": "domain", "globs": ["web/src/contexts/a/public.ts"]}}})
        c = classify_one("web/src/contexts/a/public.ts", ["web"], spec=spec, approach="hexagonal")
        self.assertEqual((c.layer, c.kind), ("domain", None))


class MigrationsAndScriptsAreOutsideTheClosedWorldTest(unittest.TestCase):
    ROOT_FILES = ["api/app/routers/r.py", "api/app/services/s.py", "api/app/models/m.py"]

    def loose(self, extra):
        r = run("ARCH-002", layered(paths=[*self.ROOT_FILES, *extra]))
        return r, {f.path: f.message for f in r.findings}

    def test_tool_directories_in_a_root_that_has_layers_are_not_loose(self):
        extra = ["api/app/alembic/versions/x.py", "api/alembic/versions/y.py", "api/app/migrations/0001_init.py", "api/migrate/m.py",
                 "api/scripts/seed.py", "api/app/scripts/clean.py"]
        r, by = self.loose(extra)
        self.assertEqual((r.state, by), (EVALUATED, {}))

    def test_a_synthetic_alembic_file_alone_gives_no_finding(self):
        _, by = self.loose(["api/alembic/versions/x.py"])
        self.assertEqual(by, {})

    def test_a_loose_file_elsewhere_is_still_a_finding_so_the_check_is_not_vacuous(self):
        _, by = self.loose(["api/app/alembic/versions/x.py", "api/app/stray/z.py"])
        self.assertRegex(by["api"], r"^1 source file\(s\)")

    def test_the_ignore_list_is_data_of_the_spec(self):
        for name in ("**/alembic/", "**/migrations/", "**/migrate/", "**/scripts/"):
            self.assertIn(name, SPEC.closed_world_ignore)


class RoleTablesChangeTheDigestTest(unittest.TestCase):
    def test_a_changed_role_and_a_changed_ignore_list_change_the_digest(self):
        base = spec_digest(SPEC)
        self.assertNotEqual(base, spec_digest(with_project_block(SPEC, {"roles": {"extra": {"kind": "shared", "globs": ["**/extra/"]}}})))
        self.assertNotEqual(base, spec_digest(with_project_block(SPEC, {"closed_world_ignore": ["**/__init__.py", "**/vendor/"]})))
        self.assertNotEqual(base, spec_digest(with_project_block(SPEC, {"roles": {"cross_cutting": {"kind": "shared", "globs": ["**/config/"]}}})))
        self.assertEqual(base, spec_digest(real_spec()))

    def test_the_shared_roles_in_the_file_are_the_ones_the_tests_assume(self):
        roles = {r.name: r for r in SPEC.roles}
        self.assertEqual(roles["cross_cutting"].kind, "shared")
        self.assertEqual(set(roles["cross_cutting"].globs), {f"**/{n}/" for n in ("config", "logger", "logging", "logx", "metrics", "health", "telemetry", "constants")})
        self.assertIn("**/cmd/", roles["composition_root"].globs)
        self.assertNotIn("**/index.ts", roles["composition_root"].globs)


LOW_PATHS = [*LAYERED_PATHS, "api/app/config/c.py", "api/app/logx/l.py", "api/app/stray/z.py"]
SHARED_FILE = "api/app/config/c.py"


def low_run(*edges, paths=LOW_PATHS, spec=SPEC, allow=()):
    """ARCH-003 on a layered tree; ``allow`` are the allowances of the project (``StructureInput.allow``)."""
    model = layer_model(CATALOGUE.approaches, {"layered"}, spec)
    classes = classify_all(paths, ["api"], spec, model)
    data = StructureInput(("api",), classes, tuple(ImportEdge(*e) for e in edges), model, allow)
    return next(r for r in evaluate_all(spec, data) if r.rule_id == "ARCH-003")


class LowKindBreachTest(unittest.TestCase):
    """``shared`` is the lowest level (owner 02.12.2026: an architecture error is shown as an error): a shared file that imports a layer, a
    bounded context or the composition root is an ARCH-003 finding with the file and the line; shared -> shared, -> external and
    -> a file no role owns are not."""

    def test_a_shared_file_importing_an_application_file_is_a_finding_with_file_and_line(self):
        r = low_run((SHARED_FILE, "api/app/services/s.py", 7))
        self.assertEqual(places(r), [(SHARED_FILE, 7)])
        self.assertEqual(r.findings[0].message, "the shared kernel imports layer application file api/app/services/s.py")
        self.assertEqual(r.findings[0].target, "api/app/services/s.py")

    def test_importing_a_domain_or_presentation_file_is_a_finding_too_the_domain_is_a_layer(self):
        r = low_run((SHARED_FILE, "api/app/models/m.py", 3), (SHARED_FILE, "api/app/routers/r.py", 4))
        self.assertEqual(places(r), [(SHARED_FILE, 3), (SHARED_FILE, 4)])
        self.assertEqual([f.message.split(" file ")[0] for f in r.findings],
                         ["the shared kernel imports layer domain", "the shared kernel imports layer presentation"])

    def test_a_shared_file_importing_the_composition_root_is_a_finding(self):
        r = low_run((SHARED_FILE, "api/app/main.py", 9))
        self.assertEqual(places(r), [(SHARED_FILE, 9)])
        self.assertIn("imports the composition root", r.findings[0].message)

    def test_a_shared_file_importing_a_bounded_context_file_is_a_finding(self):
        r = run("ARCH-003", hexagonal(("web/src/shared/s.ts", f"{CTX}/a/domain/x.ts", 5)))
        self.assertEqual(places(r), [("web/src/shared/s.ts", 5)])
        self.assertIn("imports bounded context file", r.findings[0].message)

    def test_shared_to_shared_external_and_unclassified_are_not_findings_but_are_checked(self):
        r = low_run((SHARED_FILE, "api/app/logx/l.py", 1), (SHARED_FILE, "api/vendor/ext.py", 2), (SHARED_FILE, "api/app/stray/z.py", 3))
        self.assertEqual(r.findings, ())
        self.assertGreaterEqual(r.checked, 1)

    def test_an_import_of_a_shared_file_is_never_a_finding(self):
        self.assertEqual(low_run(("api/app/services/s.py", SHARED_FILE, 1), ("api/app/models/m.py", SHARED_FILE, 2)).findings, ())

    def test_an_allowance_of_the_project_waives_a_shared_finding(self):
        allow = (Allowance("api/app/config/**", "api/app/services/**", "api/tests/test_x.py:1"),)
        waived = low_run((SHARED_FILE, "api/app/services/s.py", 7), allow=allow)
        self.assertEqual(waived.findings, ())
        other = low_run((SHARED_FILE, "api/app/models/m.py", 7), allow=allow)
        self.assertEqual(places(other), [(SHARED_FILE, 7)], "an allowance waives only the imports it names")

    def test_the_decision_is_one_function_for_the_evaluator_and_the_matrix(self):
        model = layer_model(CATALOGUE.approaches, {"layered"}, SPEC)
        c = classify_all(LOW_PATHS, ["api"], SPEC, model)
        self.assertIsNotNone(low_kind_breach(c[SHARED_FILE], c["api/app/services/s.py"], model))
        self.assertIsNone(low_kind_breach(c[SHARED_FILE], c["api/app/logx/l.py"], model))
        self.assertIsNone(low_kind_breach(c["api/app/services/s.py"], c["api/app/models/m.py"], model), "only shared and tooling are judged here")


TOOLING_ROLE = {"roles": {"tool": {"kind": "tooling", "globs": ["api/scripts/", "api/app/alembic/"]}}}
TOOL = "api/app/alembic/versions/021.py"
TOOL_PATHS = [*LOW_PATHS, TOOL, "api/scripts/repair.py"]


class ToolingKindTest(unittest.TestCase):
    """``tooling``: opt-in by a project block. It may import the lowest layer of the approach plus shared, tooling and external."""

    @classmethod
    def setUpClass(cls):
        cls.SPEC = with_project_block(globals()["SPEC"], TOOLING_ROLE)

    def test_the_kind_parses_and_nobody_is_opted_in_by_the_shared_bindings(self):
        self.assertEqual({r.kind for r in self.SPEC.roles if r.name == "tool"}, {"tooling"})
        self.assertNotIn("tooling", {r.kind for r in SPEC.roles})

    def test_a_tooling_file_is_classified_after_the_composition_root_and_before_layer_member_and_shared(self):
        spec = with_project_block(self.SPEC, {"roles": {"mine": {"kind": "layer-member", "layer": "domain", "globs": ["api/scripts/"]},
                                                        "sh": {"kind": "shared", "globs": ["api/scripts/"]}}})
        self.assertEqual(classify_one("api/scripts/repair.py", ["api"], spec=spec).kind, "tooling")
        self.assertEqual(classify_one("api/scripts/main.py", ["api"], spec=spec).kind, "composition-root")
        self.assertEqual(classify_one("api/scripts/config/x.py", ["api"], spec=spec).kind, "tooling", "the generic shared directory does not take it")
        self.assertEqual(classify_one("api/scripts/test_x.py", ["api"], spec=spec).kind, "testing")

    def test_tooling_may_import_the_lowest_layer_shared_tooling_and_external(self):
        edges = [(TOOL, "api/app/models/m.py", 1), (TOOL, SHARED_FILE, 2), (TOOL, "api/scripts/repair.py", 3), (TOOL, "api/vendor/ext.py", 4),
                 (TOOL, "api/app/stray/z.py", 5)]
        self.assertEqual(low_run(*edges, paths=TOOL_PATHS, spec=self.SPEC).findings, ())

    def test_tooling_importing_a_higher_layer_is_a_finding_with_file_and_line(self):
        r = low_run((TOOL, "api/app/services/s.py", 12), ("api/scripts/repair.py", "api/app/routers/r.py", 6), paths=TOOL_PATHS, spec=self.SPEC)
        self.assertEqual(places(r), [(TOOL, 12), ("api/scripts/repair.py", 6)])
        self.assertEqual(r.findings[0].message, "tooling imports layer application file api/app/services/s.py")
        self.assertEqual(r.findings[1].message, "tooling imports layer presentation file api/app/routers/r.py")

    def test_tooling_importing_the_composition_root_is_a_finding(self):
        r = low_run((TOOL, "api/app/main.py", 3), paths=TOOL_PATHS, spec=self.SPEC)
        self.assertEqual(places(r), [(TOOL, 3)])

    def test_importing_a_tooling_file_is_never_a_finding(self):
        r = low_run(("api/app/services/s.py", TOOL, 1), (SHARED_FILE, TOOL, 2), paths=TOOL_PATHS, spec=self.SPEC)
        self.assertEqual(r.findings, ())

    def test_in_a_hexagonal_tree_tooling_reaches_the_domain_of_a_context_but_not_its_public_file(self):
        spec = with_project_block(SPEC, {"roles": {"tool": {"kind": "tooling", "globs": ["web/scripts/"]}}})
        paths = [*HEX_PATHS, "web/scripts/gen.ts"]
        ok = run("ARCH-003", build(paths, [("web/scripts/gen.ts", f"{CTX}/a/domain/x.ts", 1)], roots=["web"], spec=spec), spec=spec)
        self.assertEqual(ok.findings, ())
        bad = run("ARCH-003", build(paths, [("web/scripts/gen.ts", f"{CTX}/a/application/uc.ts", 2), ("web/scripts/gen.ts", f"{CTX}/a/public.ts", 3)],
                                    roots=["web"], spec=spec), spec=spec)
        self.assertEqual(places(bad), [("web/scripts/gen.ts", 2), ("web/scripts/gen.ts", 3)])

    def test_a_hypothetical_optin_of_the_migration_directories_names_what_they_import_upward(self):
        """What the owner's choice would show for a services-monorepo tree: the alembic files and scripts that import services."""
        edges = [("api/app/alembic/versions/021.py", "api/app/services/s.py", 4), ("api/app/alembic/versions/021.py", "api/app/models/m.py", 5),
                 ("api/scripts/repair.py", "api/app/services/s.py", 8)]
        r = low_run(*edges, paths=TOOL_PATHS, spec=self.SPEC)
        self.assertEqual(places(r), [("api/app/alembic/versions/021.py", 4), ("api/scripts/repair.py", 8)])


if __name__ == "__main__":
    unittest.main()
