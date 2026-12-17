"""Import edges read from the files of a COMMIT (PLAN 2B, Task B6, DESIGN 15.2): Python, TypeScript and Go, on a throw-away git
repository (real ``git``, the adapter ``GitCommitTree``). External packages are not edges; a relative import that resolves to no file
is counted and noted; secret files and ``.claude/`` are never read; the working tree is neither read nor changed.
"""
import tempfile
import unittest
from pathlib import Path

from adapters.driven.import_scanner import ImportScanner, lex_ts, strip_json_comments, ts_specifiers
from discovery_support import commit_as, make_commit_tree, stat_snapshot
from domain.discovery.structure import ImportEdge
from support import Repo

PY = {
    "api/app/__init__.py": "",
    "api/app/routers/__init__.py": "",
    "api/app/routers/r.py": ("from app.services import s\n"          # 1  -> services/s.py (a submodule imported by name)
                             "import app.models.m\n"                  # 2  -> models/m.py
                             "from . import helper\n"                 # 3  -> routers/helper.py (level 1)
                             "from ..models import m as mm\n"         # 4  -> models/m.py (level 2)
                             "from .ghost import nothing\n"           # 5  unresolved relative import
                             "import os\nimport fastapi\n"),          # external: no edge
    "api/app/routers/helper.py": "X = 1\n",
    "api/app/services/__init__.py": "",
    "api/app/services/s.py": "from app.models.m import Thing\n",
    "api/app/models/__init__.py": "",
    "api/app/models/m.py": "class Thing: ...\n",
}
TS = {
    "frontend/tsconfig.json": ('{\n  // comment\n  "compilerOptions": {\n    "baseUrl": ".", /* block */\n'
                               '    "paths": { "@/*": ["./src/*"], },\n  },\n}\n'),
    "frontend/src/app/page.tsx": ('import { a } from "@/lib/a";\n'               # 1 alias @/ -> src/lib/a.ts
                                  'import b from "../lib/b.js";\n'              # 2 .js -> .ts
                                  'import W from "./w?worker";\n'               # 3 ?worker
                                  'import { idx } from "../lib/dir";\n'         # 4 index.ts
                                  'export { c } from "./c";\n'                  # 5 export ... from
                                  'const d = await import("./d");\n'            # 6 dynamic import with a literal
                                  'import React from "react";\n'                # 7 external
                                  '// import x from "./commented";\n'           # 8 comment
                                  'const s = "import y from \'./instring\'";\n'  # 9 inside a string
                                  'import q from "./missing";\n'),              # 10 unresolved
    "frontend/src/lib/a.ts": "export const a = 1;\n", "frontend/src/lib/b.ts": "export const b = 1;\n",
    "frontend/src/app/w.ts": "export default 1;\n", "frontend/src/lib/dir/index.ts": "export const idx = 1;\n",
    "frontend/src/app/c.ts": "export const c = 1;\n", "frontend/src/app/d.ts": "export const d = 1;\n",
    "frontend/src/app/commented.ts": "export const x = 1;\n", "frontend/src/app/instring.ts": "export const y = 1;\n",
}
GO = {
    "gateway/go.mod": "module example.com/msg\n\ngo 1.22\n",
    "gateway/internal/handler/h.go": ('package handler\n\nimport (\n\t"fmt"\n\tst "example.com/msg/internal/storage"\n'
                                          '\t"github.com/x/y"\n)\nimport "example.com/msg/internal/config"\n'),
    "gateway/internal/storage/s.go": "package storage\n",
    "gateway/internal/storage/s_test.go": "package storage\n",
    "gateway/internal/config/c.go": "package config\n",
}
ROOTS = ("api", "frontend", "gateway")


class ScannerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.repo = Repo(Path(cls.tmp.name) / "r", "dev")
        files = {**PY, **TS, **GO,
                 "api/deploy/leak.py": "import app.models.m\n",  # under a secret pattern: never read
                 ".claude/hooks/x.py": "import app.models.m\n"}
        cls.sha = commit_as(cls.repo, files, "a@x.test", "tree")
        cls.sources = tuple(sorted(p for p in files if p.endswith((".py", ".ts", ".tsx", ".go"))))
        # the working tree moves on: an import that is not in the commit must not show
        (cls.repo.path / "api/app/services/s.py").write_text("from app.routers import r\n")
        cls.before = stat_snapshot(cls.repo.path)
        cls.result = ImportScanner().scan(make_commit_tree(cls.repo), cls.sha, cls.sources, ROOTS)
        cls.after = stat_snapshot(cls.repo.path)
        cls.edges = {(e.from_path, e.to_path, e.line) for e in cls.result.edges}


class PythonTest(ScannerCase):
    def edge(self, to, line):
        return ("api/app/routers/r.py", to, line)

    def test_absolute_imports_from_the_code_root(self):
        self.assertIn(self.edge("api/app/services/s.py", 1), self.edges)
        self.assertIn(self.edge("api/app/models/m.py", 2), self.edges)

    def test_relative_imports_of_level_one_and_two(self):
        self.assertIn(self.edge("api/app/routers/helper.py", 3), self.edges)
        self.assertIn(self.edge("api/app/models/m.py", 4), self.edges)

    def test_external_packages_are_not_edges(self):
        self.assertEqual({e for e in self.edges if e[0] == "api/app/routers/r.py" and e[2] in (6, 7)}, set())

    def test_a_relative_import_that_resolves_to_no_file_is_counted_and_noted_not_an_edge(self):
        self.assertFalse([e for e in self.edges if e[2] == 5 and e[0] == "api/app/routers/r.py"])
        self.assertGreaterEqual(self.result.unresolved, 1)
        self.assertTrue(any("r.py:5" in n for n in self.result.notes))

    def test_the_edges_come_from_the_commit_not_from_the_working_tree(self):
        self.assertIn(("api/app/services/s.py", "api/app/models/m.py", 1), self.edges)
        self.assertFalse([e for e in self.edges if e[0] == "api/app/services/s.py" and e[1] == "api/app/routers/r.py"])

    def test_a_file_that_is_not_python_syntax_is_a_note_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Repo(Path(d) / "r", "dev")
            sha = commit_as(repo, {"api/app/bad.py": "def (:\n", "api/app/ok.py": "import app.bad\n", "api/app/__init__.py": ""}, "a@x.test")
            res = ImportScanner().scan(make_commit_tree(repo), sha, ("api/app/bad.py", "api/app/ok.py"), ("api",))
        self.assertEqual([(e.from_path, e.to_path) for e in res.edges], [("api/app/ok.py", "api/app/bad.py")])
        self.assertTrue(any("bad.py" in n for n in res.notes))


class TypeScriptTest(ScannerCase):
    def edge(self, to, line):
        return ("frontend/src/app/page.tsx", to, line)

    def test_the_alias_of_a_tsconfig_with_comments_and_trailing_commas(self):
        self.assertIn(self.edge("frontend/src/lib/a.ts", 1), self.edges)

    def test_js_extension_resolves_to_the_ts_file(self):
        self.assertIn(self.edge("frontend/src/lib/b.ts", 2), self.edges)

    def test_the_bundler_query_suffix_is_dropped(self):
        self.assertIn(self.edge("frontend/src/app/w.ts", 3), self.edges)

    def test_a_directory_import_resolves_to_its_index_file(self):
        self.assertIn(self.edge("frontend/src/lib/dir/index.ts", 4), self.edges)

    def test_export_from_and_a_dynamic_import_with_a_literal(self):
        self.assertIn(self.edge("frontend/src/app/c.ts", 5), self.edges)
        self.assertIn(self.edge("frontend/src/app/d.ts", 6), self.edges)

    def test_an_external_package_a_comment_and_a_string_are_not_edges(self):
        got = {e[1] for e in self.edges if e[0] == "frontend/src/app/page.tsx"}
        self.assertNotIn("frontend/src/app/commented.ts", got)
        self.assertNotIn("frontend/src/app/instring.ts", got)
        self.assertEqual(len(got), 6)

    def test_an_unresolved_relative_import_is_counted(self):
        self.assertTrue(any("page.tsx:10" in n and "./missing" in n for n in self.result.notes))

    def test_lexer_lines_stay_right_after_a_multiline_comment_and_template(self):
        src = "/* a\nb */\nconst t = `x\ny`;\nimport z from './z';\n"
        self.assertEqual(ts_specifiers(src), [("./z", 5)])

    def test_lexer_blanks_comments_and_keeps_the_strings_in_order(self):
        code, strings = lex_ts("import a from 'x'; // import b from 'y'\nimport c from \"z\";")
        self.assertEqual(strings, ["x", "z"])
        self.assertNotIn("import b", code)

    def test_json_comments_and_trailing_commas_are_stripped_but_strings_are_kept(self):
        import json
        self.assertEqual(json.loads(strip_json_comments('{"a": "// not a comment", /* c */ "b": [1,],}')),
                         {"a": "// not a comment", "b": [1]})


class GoTest(ScannerCase):
    def test_block_and_single_imports_of_the_module_become_edges_to_a_non_test_file_of_the_package(self):
        got = {e for e in self.edges if e[0] == "gateway/internal/handler/h.go"}
        self.assertEqual(got, {("gateway/internal/handler/h.go", "gateway/internal/storage/s.go", 5),
                               ("gateway/internal/handler/h.go", "gateway/internal/config/c.go", 8)})

    def test_the_standard_library_and_third_party_imports_are_not_edges(self):
        self.assertFalse([e for e in self.edges if e[1].endswith("y.go")])


class NeverReadsTest(ScannerCase):
    def test_a_file_under_a_secret_pattern_or_claude_is_never_read(self):
        self.assertFalse([e for e in self.edges if e[0].startswith(("api/deploy/", ".claude/"))])

    def test_the_working_tree_is_unchanged_by_the_scan(self):
        self.assertEqual(self.before, self.after)

    def test_the_result_is_sorted_and_repeatable(self):
        self.assertEqual(list(self.result.edges),
                         sorted(self.result.edges, key=lambda e: (e.from_path, e.line if e.line is not None else -1, e.to_path)))
        again = ImportScanner().scan(make_commit_tree(self.repo), self.sha, tuple(reversed(self.sources)), ROOTS)
        self.assertEqual(again.edges, self.result.edges)

    def test_edges_are_the_dataclass_of_the_domain(self):
        self.assertTrue(all(isinstance(e, ImportEdge) for e in self.result.edges))


if __name__ == "__main__":
    unittest.main()


class ReviewCasesTest(unittest.TestCase):
    """2B review: a TypeScript file without semicolons, ``from . import x`` and ``from .pkg import mod, VALUE`` in Python."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        repo = Repo(Path(cls.tmp.name) / "r", "dev")
        files = {
            "web/package.json": "{}\n",
            "web/src/nosemi.ts": ('import a from "./a"\n'                       # 1
                                  'import type { T } from "./types"\n'          # 2
                                  'export type { U } from "./u"\n'              # 3
                                  'export * from "./star"\n'                    # 4
                                  'import { b,\n  c } from "./bc"\n'            # 5-6 (multi-line clause)
                                  'const x = 1\n'
                                  'import d from "./d"\n'),                     # 8
            "web/src/nosemi2.ts": "export const k = 1\nconst q = compute()\nexport { z } from \"./star\"\nconst r = 2\nimport w from \"./d\"\n",
            **{f"web/src/{n}.ts": "export const v = 1\n" for n in ("a", "types", "u", "star", "bc", "d")},
            "server/pyproject.toml": "[project]\nname='s'\n",
            "server/pkg/__init__.py": "VALUE = 1\n",
            "server/pkg/helper.py": "X = 1\n",
            "server/pkg/consumer.py": "from . import helper\n",                    # -> helper.py (a module of the package)
            "server/pkg/consumer2.py": "from . import VALUE\n",                    # -> the package __init__ (VALUE is not a module)
            "server/pkg/sub/__init__.py": "VALUE = 2\n",
            "server/pkg/sub/mod.py": "Y = 1\n",
            "server/pkg/consumer3.py": "from .sub import mod, VALUE\n",            # -> sub/mod.py AND sub/__init__.py
        }
        sha = commit_as(repo, files, "a@x.test", "tree")
        sources = tuple(sorted(p for p in files if p.endswith((".ts", ".py"))))
        res = ImportScanner().scan(make_commit_tree(repo), sha, sources, ("web", "server"))
        cls.edges = {(e.from_path, e.to_path, e.line) for e in res.edges}

    def from_file(self, path):
        return {(t, n) for f, t, n in self.edges if f == path}

    def test_a_file_without_semicolons_is_read_statement_by_statement(self):
        got = self.from_file("web/src/nosemi.ts")
        self.assertEqual(got, {("web/src/a.ts", 1), ("web/src/types.ts", 2), ("web/src/u.ts", 3), ("web/src/star.ts", 4),
                               ("web/src/bc.ts", 5), ("web/src/d.ts", 8)})

    def test_the_line_of_an_edge_is_the_line_of_its_own_statement_not_of_an_earlier_one(self):
        self.assertEqual(self.from_file("web/src/nosemi2.ts"), {("web/src/star.ts", 3), ("web/src/d.ts", 5)})

    def test_from_dot_import_a_module_is_an_edge_to_that_module(self):
        self.assertIn(("server/pkg/helper.py", 1), self.from_file("server/pkg/consumer.py"))

    def test_from_dot_import_a_value_is_an_edge_to_the_package_init(self):
        self.assertEqual(self.from_file("server/pkg/consumer2.py"), {("server/pkg/__init__.py", 1)})

    def test_from_a_package_import_a_module_and_a_value_gives_both_edges(self):
        self.assertEqual(self.from_file("server/pkg/consumer3.py"), {("server/pkg/sub/mod.py", 1), ("server/pkg/sub/__init__.py", 1)})

    def test_a_name_that_is_only_a_module_does_not_add_the_package_edge(self):
        self.assertNotIn(("server/pkg/__init__.py", 1), self.from_file("server/pkg/consumer.py"))
        # `from .sub import mod` alone: the module only
        with tempfile.TemporaryDirectory() as d:
            repo = Repo(Path(d) / "r", "dev")
            files = {"server/pkg/__init__.py": "", "server/pkg/sub/__init__.py": "", "server/pkg/sub/mod.py": "", "server/pkg/c.py": "from .sub import mod\n"}
            sha = commit_as(repo, files, "a@x.test", "t")
            res = ImportScanner().scan(make_commit_tree(repo), sha, tuple(sorted(files)), ("server",))
        self.assertEqual({(e.to_path) for e in res.edges if e.from_path == "server/pkg/c.py"}, {"server/pkg/sub/mod.py"})
