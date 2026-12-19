"""The matrix "directory -> directory" (PLAN 2B, Task B6, DESIGN 15.2): two numbers in a cell, ``imports`` (statements of the
commit, exact) and ``uses`` (references of the code graph, a weight); a cell against the direction of the layers is marked; a
directory is folded BY ITS ROLE (a file of a bounded context stands for the context directory, on web and on server alike); the
same inputs give the same JSON. 2B review: the diagonal cell, ``public`` (the "through public" mark), ``excepted``.
"""
import random
import unittest

from discovery_support import propose, snapshot
from domain.discovery.matrix import build_matrix, fold_dir, graph_fold_depth
from domain.discovery.evaluators import StructureInput, evaluate_all
from domain.discovery.structure import ImportEdge, classify_all, layer_model, with_project_block
from test_evaluators import CATALOGUE, CTX, HEX_PATHS, LAYERED_PATHS as LAYERED_PATHS_FOR_MATRIX, SPEC

SCTX = "server/contexts"
SERVER_PATHS = [f"{SCTX}/a/domain/x.py", f"{SCTX}/a/application/uc.py", f"{SCTX}/a/public.py", f"{SCTX}/a/adapters/driven/d.py",
                f"{SCTX}/b/domain/y.py", f"{SCTX}/b/public.py", "server/shared/s.py", "server/tools/t.py"]


def matrix(edges=(), uses=None, *, paths=HEX_PATHS, roots=("web",), depth=None, approach="hexagonal", excepted=None):
    model = layer_model(CATALOGUE.approaches, {approach}, SPEC)
    classes = classify_all(paths, roots, SPEC, model)
    return build_matrix(SPEC, tuple(roots), classes, [ImportEdge(*e) for e in edges], model, uses, depth, excepted)


def cell(m, src, dst):
    return next((c for c in m["cells"] if (c["from"], c["to"]) == (src, dst)), None)


A, B = f"{CTX}/a", f"{CTX}/b"


class FoldTest(unittest.TestCase):
    def test_a_directory_is_cut_to_depth_directories_below_its_root(self):
        self.assertEqual(fold_dir("web/src/contexts/a/domain", "web", 2), "web/src/contexts")
        self.assertEqual(fold_dir("web/src/contexts/a/domain", "web", 4), "web/src/contexts/a/domain")
        self.assertEqual(fold_dir("web/src", "web", 5), "web/src")

    def test_a_root_at_the_top_counts_from_the_top(self):
        self.assertEqual(fold_dir("src/a/b", ".", 1), "src")
        self.assertEqual(fold_dir("src/a/b", None, 2), "src/a")

    def test_the_graph_folds_deep_enough_for_every_root(self):
        self.assertEqual(graph_fold_depth(["web", "docs/research/x"], 2), 5)
        self.assertEqual(graph_fold_depth(["."], 2), 2)
        self.assertEqual(graph_fold_depth([], 2), 2)


class FoldByRoleTest(unittest.TestCase):
    """A file of a bounded context folds to the context directory whatever the depth, on web and on server (2B review)."""

    def test_web_and_server_contexts_are_the_same_level_at_every_depth(self):
        for depth in (1, 2, 3, 5):
            with self.subTest(depth=depth):
                web = matrix([(f"{A}/application/uc.ts", f"{B}/public.ts", 1)], depth=depth)
                self.assertEqual((web["cells"][0]["from"], web["cells"][0]["to"]), (A, B))
                srv = matrix([(f"{SCTX}/a/application/uc.py", f"{SCTX}/b/public.py", 1)], paths=SERVER_PATHS, roots=("server",), depth=depth)
                self.assertEqual((srv["cells"][0]["from"], srv["cells"][0]["to"]), (f"{SCTX}/a", f"{SCTX}/b"))

    def test_several_directories_of_one_context_make_one_cell_with_the_sum(self):
        m = matrix([(f"{A}/application/uc.ts", f"{B}/public.ts", 1), (f"{A}/domain/x.ts", f"{B}/public.ts", 2)])
        self.assertEqual([(c["from"], c["to"], c["imports"]) for c in m["cells"]], [(A, B, 2)])

    def test_a_directory_outside_every_context_is_cut_to_the_depth_below_its_root(self):
        m = matrix([("web/src/main/boot.ts", f"{A}/domain/x.ts", 1)], depth=2)
        self.assertEqual(cell(m, "web/src/main", A)["imports"], 1)
        shallow = matrix([("web/src/main/boot.ts", f"{A}/domain/x.ts", 1)], depth=1)
        self.assertEqual(cell(shallow, "web/src", A)["imports"], 1)

    def test_uses_of_any_directory_of_a_context_fold_to_the_context_too(self):
        m = matrix([], {(f"{A}/domain", f"{B}/adapters/driven"): 9})
        self.assertEqual((cell(m, A, B)["imports"], cell(m, A, B)["uses"]), (0, 9))


class CellsTest(unittest.TestCase):
    EDGES = [(f"{A}/application/uc.ts", f"{B}/public.ts", 1), (f"{A}/domain/x.ts", f"{B}/public.ts", 2)]

    def test_imports_are_counted_per_folded_directory_pair(self):
        self.assertEqual(cell(matrix(self.EDGES), A, B)["imports"], 2)

    def test_two_numbers_imports_and_uses_sit_in_one_cell(self):
        c = cell(matrix(self.EDGES[:1], {(f"{A}/application", B): 40}), A, B)
        self.assertEqual((c["imports"], c["uses"]), (1, 40))

    def test_a_cell_with_uses_only_has_zero_imports(self):
        c = cell(matrix([], {(f"{A}/domain", B): 12}), A, B)
        self.assertEqual((c["imports"], c["uses"], c["against"]), (0, 12, False))

    def test_without_the_graph_the_cells_carry_imports_only_and_the_matrix_says_so(self):
        m = matrix(self.EDGES[:1], None)
        self.assertFalse(m["has_uses"])
        self.assertTrue(all(c["uses"] == 0 for c in m["cells"]))

    def test_tests_are_not_in_the_matrix_in_either_direction(self):
        m = matrix([(f"{A}/testing/f.ts", f"{B}/public.ts", 1), (f"{B}/public.ts", f"{A}/testing/f.ts", 2)], {(f"{A}/testing", B): 9})
        self.assertEqual(m["cells"], [])

    def test_uses_of_a_directory_outside_every_root_are_dropped(self):
        self.assertEqual(matrix([], {("scripts", B): 5})["cells"], [])


class AgainstTest(unittest.TestCase):
    def test_a_violation_inside_one_context_is_the_diagonal_cell_marked_against_and_counting_only_such_imports(self):
        m = matrix([(f"{A}/domain/x.ts", f"{A}/adapters/driven/d.ts", 1), (f"{A}/application/uc.ts", f"{A}/domain/x.ts", 2)])
        c = cell(m, A, A)
        self.assertEqual((c["imports"], c["against"]), (1, True))  # the legal import inside the context has no cell
        self.assertEqual([x["from"] for x in m["against"]], [A])

    def test_a_legal_direction_makes_no_against_cell(self):
        m = matrix([(f"{A}/adapters/driving/h.ts", f"{A}/application/uc.ts", 1)])
        self.assertEqual(m["against"], [])

    def test_a_use_alone_is_never_marked_against_the_direction_only_imports_are_proof(self):
        m = matrix([], {(f"{A}/domain", f"{A}/adapters/driven"): 3})
        self.assertEqual(m["against"], [])

    def test_the_composition_root_importing_anything_is_not_against_but_importing_it_is(self):
        out = matrix([("web/src/main/boot.ts", f"{A}/domain/x.ts", 1)])
        self.assertFalse(cell(out, "web/src/main", A)["against"])
        back = matrix([(f"{A}/application/uc.ts", "web/src/main/boot.ts", 1)])
        self.assertTrue(cell(back, A, "web/src/main")["against"])

    def test_importing_the_shared_kernel_is_never_against_but_the_shared_kernel_importing_a_context_is(self):
        into = matrix([(f"{A}/domain/x.ts", "web/src/shared/s.ts", 1)])
        self.assertFalse(cell(into, A, "web/src/shared")["against"])
        out = matrix([("web/src/shared/s.ts", f"{A}/domain/x.ts", 1)])
        self.assertTrue(cell(out, "web/src/shared", A)["against"])
        out_server = matrix([("server/shared/s.py", f"{SCTX}/a/domain/x.py", 1)], paths=SERVER_PATHS, roots=("server",))
        self.assertTrue(cell(out_server, "server/shared", f"{SCTX}/a")["against"])

    def test_a_tree_with_no_layer_table_marks_nothing(self):
        m = matrix([(f"{A}/domain/x.ts", f"{A}/adapters/driven/d.ts", 1)], approach="ddd")
        self.assertEqual(m["against"], [])

    def test_the_matrix_and_the_evaluator_agree_on_what_is_against(self):
        from domain.discovery.evaluators import StructureInput, layer_direction
        from domain.discovery.structure import Binding
        edges = [(f"{A}/domain/x.ts", f"{A}/adapters/driven/d.ts", 1), (f"{A}/application/uc.ts", "web/src/main/boot.ts", 2),
                 ("web/src/shared/s.ts", f"{A}/domain/x.ts", 3), (f"{A}/adapters/driving/h.ts", f"{A}/application/uc.ts", 4)]
        model = layer_model(CATALOGUE.approaches, {"hexagonal"}, SPEC)
        classes = classify_all(HEX_PATHS, ("web",), SPEC, model)
        res = layer_direction(Binding("ARCH-003", "layer-direction"), StructureInput(("web",), classes, tuple(ImportEdge(*e) for e in edges), model))
        found = {(f.path, f.target) for f in res.findings}
        m = matrix(edges)
        marked = {(c["from"], c["to"]) for c in m["against"]}
        self.assertEqual(len(found), 3)
        self.assertEqual(len(marked), 3)


class LowKindAgreementTest(unittest.TestCase):
    """The matrix marks a cell against exactly when the evaluator reports a finding, for the lowest kinds too (one decision, ``low_kind_breach``)."""

    PATHS = [*LAYERED_PATHS_FOR_MATRIX, "api/app/config/c.py", "api/app/logx/l.py", "api/app/alembic/v/021.py"]
    @classmethod
    def setUpClass(cls):
        cls.TOOL_SPEC = with_project_block(SPEC, {"roles": {"tool": {"kind": "tooling", "globs": ["api/app/alembic/"]}}})

    def both(self, edge, spec):
        model = layer_model(CATALOGUE.approaches, {"layered"}, spec)
        classes = classify_all(self.PATHS, ("api",), spec, model)
        m = build_matrix(spec, ("api",), classes, [ImportEdge(*edge)], model, None, None, None)
        res = next(r for r in evaluate_all(spec, StructureInput(("api",), classes, (ImportEdge(*edge),), model)) if r.rule_id == "ARCH-003")
        return len(m["against"]), len(res.findings)

    def test_every_case_gives_the_same_answer_in_the_matrix_and_in_the_evaluator(self):
        cases = [(("api/app/config/c.py", "api/app/services/s.py", 1), SPEC, 1), (("api/app/config/c.py", "api/app/models/m.py", 1), SPEC, 1),
                 (("api/app/config/c.py", "api/app/main.py", 1), SPEC, 1), (("api/app/config/c.py", "api/app/logx/l.py", 1), SPEC, 0),
                 (("api/app/services/s.py", "api/app/config/c.py", 1), SPEC, 0),
                 (("api/app/alembic/v/021.py", "api/app/services/s.py", 1), self.TOOL_SPEC, 1),
                 (("api/app/alembic/v/021.py", "api/app/models/m.py", 1), self.TOOL_SPEC, 0),
                 (("api/app/alembic/v/021.py", "api/app/config/c.py", 1), self.TOOL_SPEC, 0)]
        for edge, spec, expected in cases:
            with self.subTest(edge=edge[:2]):
                self.assertEqual(self.both(edge, spec), (expected, expected))


class ExceptedAndPublicTest(unittest.TestCase):
    def test_an_import_the_guard_of_the_project_excepts_is_shown_apart_and_is_not_against(self):
        edges = [(f"{A}/domain/x.ts", f"{A}/adapters/driven/d.ts", 1)]
        m = matrix(edges, excepted=lambda src, dst: True)
        c = cell(m, A, A)
        self.assertEqual((c["against"], c["excepted"]), (False, 1))
        self.assertEqual(m["against"], [])

    def test_only_the_excepted_import_is_waived_the_other_one_of_the_cell_is_still_against(self):
        edges = [(f"{A}/domain/x.ts", f"{A}/adapters/driven/d.ts", 1), (f"{A}/domain/x.ts", f"{A}/adapters/driving/h.ts", 2)]
        m = matrix(edges, excepted=lambda src, dst: dst.endswith("d.ts"))
        c = cell(m, A, A)
        self.assertEqual((c["against"], c["excepted"]), (True, 1))

    def test_the_excepted_key_exists_only_when_there_is_one(self):
        c = cell(matrix([(f"{A}/application/uc.ts", f"{B}/public.ts", 1)], excepted=lambda s, d: False), A, B)
        self.assertNotIn("excepted", c)

    def test_public_counts_the_imports_that_go_to_the_surface_of_a_context(self):
        m = matrix([(f"{A}/application/uc.ts", f"{B}/public.ts", 1), (f"{A}/application/uc.ts", f"{B}/public-react.ts", 2),
                    (f"{A}/application/uc.ts", f"{B}/domain/y.ts", 3)])
        c = cell(m, A, B)
        self.assertEqual((c["imports"], c["via_surface"]), (3, 2))



class DeterminismTest(unittest.TestCase):
    def test_a_shuffled_input_gives_the_same_json(self):
        edges = [(f"{A}/application/uc.ts", f"{B}/public.ts", 1), (f"{A}/domain/x.ts", f"{A}/adapters/driven/d.ts", 2),
                 (f"{B}/application/uc.ts", f"{A}/public.ts", 3), ("web/src/shared/s.ts", f"{A}/domain/x.ts", 4)]
        uses = {(f"{A}/domain", B): 5, (f"{B}/application", A): 2}
        first = matrix(edges, uses)
        for seed in range(5):
            e, u = edges[:], list(uses.items())
            random.Random(seed).shuffle(e)
            random.Random(seed).shuffle(u)
            self.assertEqual(matrix(e, dict(u)), first)

    def test_cells_are_sorted_by_root_then_from_then_to(self):
        m = matrix([(f"{B}/application/uc.ts", f"{A}/public.ts", 1), (f"{A}/application/uc.ts", f"{B}/public.ts", 2)])
        keys = [(c["root"], c["from"], c["to"]) for c in m["cells"]]
        self.assertEqual(keys, sorted(keys))


class RealTreesTest(unittest.TestCase):
    def test_both_projects_give_a_matrix_with_the_roots_of_the_stack(self):
        for name, approach in (("sample-6042c4c", "hexagonal"), ("demo-7c1896b", "layered")):
            with self.subTest(name=name):
                data = snapshot(name)
                roots = [r["path"] for r in propose(data).stack_summary["roots"]]
                paths = [p for p in data["paths"] if p.endswith((".py", ".ts", ".tsx", ".go"))]
                m = matrix([], None, paths=paths, roots=roots, approach=approach)
                self.assertEqual(m["roots"], sorted(roots))
                self.assertEqual(m["cells"], [])


if __name__ == "__main__":
    unittest.main()
