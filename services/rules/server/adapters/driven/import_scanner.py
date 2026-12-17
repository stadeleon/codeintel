"""Import edges read from the files of a COMMIT (DESIGN 15.2): who imports whom, as written in the source text.

Python through ``ast``; TypeScript/JavaScript by a small lexer that blanks comments and string contents first (so an import
inside a comment or a string is not an edge) and then reads ``import … from``, ``export … from``, ``import '…'``,
``import('…')`` and ``require('…')``; Go from the ``import`` blocks and the module line of ``go.mod``. An external package
is not an edge. A relative import that resolves to no file of the commit is counted and shown as a note, not a finding.
Nothing is checked out: the files come from ``CommitTree.read_many``.
"""
from __future__ import annotations

import ast
import json
import posixpath
import re

from domain.discovery.structure import ImportEdge
from domain.discovery.tree import ext_of
from ports.discovery import CommitTree, ScanResult

_TS_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_PY_EXT = (".py",)
_GO_EXT = (".go",)
_NOTES = 8  # examples of unresolved imports that are kept

_STR = "\x01"  # a string literal replaced by <_STR><index><_STR>
# the clause holds only names, braces, commas and `*` (no other statement, so a file without semicolons is read statement by statement)
_FROM = re.compile(rf"\b(?:import|export)\b(?P<clause>(?:(?!\b(?:import|export)\b)[\w\s{{}},*$])*?)\bfrom\s*{_STR}(?P<idx>\d+){_STR}")
_BARE = re.compile(rf"\bimport\s*{_STR}(\d+){_STR}")
_DYNAMIC = re.compile(rf"\bimport\s*\(\s*{_STR}(\d+){_STR}\s*[,)]")
_REQUIRE = re.compile(rf"\brequire\s*\(\s*{_STR}(\d+){_STR}\s*\)")
_GO_BLOCK = re.compile(r"\bimport\s*\(([^)]*)\)")
_GO_ONE = re.compile(r'^\s*import\s+(?:[\w.]+\s+)?"([^"]+)"', re.M)
_GO_LINE = re.compile(r'^\s*(?:[\w.]+\s+)?"([^"]+)"', re.M)


def lex_ts(src: str) -> tuple[str, list[str]]:
    """The source with comments blanked (newlines kept, so lines stay right) and every string literal replaced by a
    numbered placeholder; the literals are returned in order."""
    out: list[str] = []
    strings: list[str] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c in "'\"`":
            j = i + 1
            while j < n and src[j] != c:
                if src[j] == "\\":
                    j += 1
                elif src[j] == "\n" and c != "`":
                    break
                j += 1
            if j < n and src[j] == c:
                strings.append(src[i + 1:j])
                out.append(f"{_STR}{len(strings) - 1}{_STR}" + "\n" * src.count("\n", i, j))
                i = j + 1
            else:  # unterminated (a quote in a regex or in JSX text): leave it and go on
                out.append(c)
                i += 1
        elif src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", src[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out), strings


def _type_only_clause(clause: str) -> bool:
    """`import type …` or every specifier of the braces carries its own `type` (the import names types only)."""
    text = clause.strip()
    if re.match(r"type\b", text):
        return True
    inner = re.search(r"\{([^}]*)\}", text)
    names = [n.strip() for n in inner.group(1).split(",") if n.strip()] if inner else []
    return bool(names) and text.startswith("{") and all(re.match(r"type\s", n) for n in names)


def ts_imports(src: str) -> list[tuple[str, int, bool]]:
    """``(specifier, line, type_only)`` of every import in a TS/JS source, in source order."""
    code, strings = lex_ts(src)
    found: set[tuple[int, str, bool]] = set()
    for m in _FROM.finditer(code):
        found.add((m.start(), strings[int(m.group("idx"))], _type_only_clause(m.group("clause"))))
    for rx in (_BARE, _DYNAMIC, _REQUIRE):
        for m in rx.finditer(code):
            found.add((m.start(), strings[int(m.group(1))], False))
    return [(spec, code.count("\n", 0, pos) + 1, typed) for pos, spec, typed in sorted(found)]


def ts_specifiers(src: str) -> list[tuple[str, int]]:
    """``(specifier, line)`` of every import in a TS/JS source, in source order."""
    return [(spec, line) for spec, line, _typed in ts_imports(src)]


def strip_json_comments(text: str) -> str:
    """tsconfig.json is JSON with comments and trailing commas: drop both, keep strings as they are."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


class ImportScanner:
    def scan(self, tree: CommitTree, sha: str, source_paths: tuple[str, ...], roots: tuple[str, ...]) -> ScanResult:
        all_paths = frozenset(tree.paths(sha))
        by_ext = {ext: [p for p in source_paths if ext_of(p) == ext] for ext in (*_TS_EXT, *_PY_EXT, *_GO_EXT)}
        wanted = [p for paths in by_ext.values() for p in paths]
        config_files = sorted(p for p in all_paths if p.rsplit("/", 1)[-1] in ("tsconfig.json", "go.mod"))
        contents = tree.read_many(sha, [*wanted, *config_files])
        edges: set[ImportEdge] = set()
        notes: list[str] = []
        unresolved = 0
        ts_alias = _TsAliases(contents, config_files)
        go_modules = _go_modules(contents, config_files)
        for path in sorted(wanted):
            data = contents.get(path)
            if data is None:
                continue
            text = data.decode("utf-8", "replace")
            ext = ext_of(path)
            if ext in _PY_EXT:
                found, bad, note = _python(path, text, all_paths, roots)
            elif ext in _GO_EXT:
                found, bad, note = _go(path, text, all_paths, go_modules), 0, None
            else:
                found, bad, note = _typescript(path, text, all_paths, ts_alias)
            edges.update(found)
            unresolved += bad
            if note and len(notes) < _NOTES:
                notes.append(note)
        ordered = tuple(sorted(edges, key=lambda e: (e.from_path, e.line if e.line is not None else -1, e.to_path)))
        return ScanResult(edges=ordered, unresolved=unresolved, notes=tuple(notes))


# ---------------------------------------------------------------------------------------------------- TypeScript

class _TsAliases:
    """``compilerOptions.paths`` of the nearest ``tsconfig.json`` above a file (``extends`` is not followed)."""

    def __init__(self, contents: dict[str, bytes], config_files: list[str]):
        self._by_dir: dict[str, list[tuple[str, list[str]]]] = {}
        for path in config_files:
            if not path.endswith("tsconfig.json") or path not in contents:
                continue
            try:
                doc = json.loads(strip_json_comments(contents[path].decode("utf-8", "replace")))
            except ValueError:
                continue
            opts = doc.get("compilerOptions") if isinstance(doc, dict) else None
            if not isinstance(opts, dict) or not isinstance(opts.get("paths"), dict):
                continue
            base = posixpath.normpath(posixpath.join(posixpath.dirname(path), str(opts.get("baseUrl") or ".")))
            rules = [(k[:-1] if k.endswith("*") else k, [posixpath.normpath(posixpath.join(base, t.rstrip("*")))
                                                          for t in v if isinstance(t, str)])
                     for k, v in opts["paths"].items() if isinstance(k, str) and isinstance(v, list)]
            self._by_dir[posixpath.dirname(path)] = rules

    def candidates(self, from_path: str, spec: str) -> list[str]:
        d = posixpath.dirname(from_path)
        while True:
            rules = self._by_dir.get(d if d != "" else "")
            if rules is not None:
                for prefix, targets in rules:
                    if spec.startswith(prefix) and (prefix.endswith("/") or spec == prefix):
                        return [posixpath.normpath(posixpath.join(t, spec[len(prefix):])) for t in targets]
                return []
            if d in ("", "."):
                return []
            d = posixpath.dirname(d)


def _resolve_ts(base: str, all_paths: frozenset[str]) -> str | None:
    stem = re.sub(r"\.(?:js|jsx|mjs|cjs)$", "", base)
    for cand in (base, *(base + e for e in _TS_EXT), *(stem + e for e in _TS_EXT if stem != base),
                 *(base + "/index" + e for e in _TS_EXT)):
        if cand in all_paths:
            return cand
    return None


def _typescript(path: str, text: str, all_paths: frozenset[str], alias: _TsAliases) -> tuple[list[ImportEdge], int, str | None]:
    edges: list[ImportEdge] = []
    bad, note = 0, None
    for spec, line, typed in ts_imports(text):
        spec = spec.split("?", 1)[0].split("#", 1)[0]  # the bundler's suffixes: ?worker, ?url, ?raw
        if spec.startswith("."):
            target = _resolve_ts(posixpath.normpath(posixpath.join(posixpath.dirname(path), spec)), all_paths)
            if target is None:
                bad += 1
                note = note or f"{path}:{line}: relative import {spec!r} does not resolve to a file of the commit"
            else:
                edges.append(ImportEdge(path, target, line, typed))
        else:  # an alias of tsconfig.json, or an external package (not an edge)
            for base in alias.candidates(path, spec):
                target = _resolve_ts(base, all_paths)
                if target is not None:
                    edges.append(ImportEdge(path, target, line, typed))
                    break
    return edges, bad, note


# ---------------------------------------------------------------------------------------------------- Python

def _python(path: str, text: str, all_paths: frozenset[str], roots: tuple[str, ...]) -> tuple[list[ImportEdge], int, str | None]:
    try:
        module = ast.parse(text)
    except (SyntaxError, ValueError):
        return [], 0, f"{path}: not parsed (syntax error)"
    base = max((r for r in roots if r != "." and (path == r or path.startswith(r + "/"))), key=len, default="")
    here = posixpath.dirname(path)

    def find(directory: str, parts: list[str]) -> str | None:
        stem = posixpath.join(directory, *parts) if parts else directory
        for cand in (stem + ".py", posixpath.join(stem, "__init__.py")):
            if cand in all_paths:
                return cand
        return None

    typed_nodes: set[int] = set()  # imports under `if TYPE_CHECKING:` name types only
    for guard in ast.walk(module):
        if isinstance(guard, ast.If) and (
                (isinstance(guard.test, ast.Name) and guard.test.id == "TYPE_CHECKING")
                or (isinstance(guard.test, ast.Attribute) and guard.test.attr == "TYPE_CHECKING")):
            for stmt in guard.body:
                typed_nodes.update(id(n) for n in ast.walk(stmt))

    edges: list[ImportEdge] = []
    bad, note = 0, None
    for node in ast.walk(module):
        if isinstance(node, ast.Import):
            targets = [(a.name.split("."), []) for a in node.names]
            directory = base
        elif isinstance(node, ast.ImportFrom):
            directory = base
            if node.level:
                directory = here
                for _ in range(node.level - 1):
                    directory = posixpath.dirname(directory)
            head = node.module.split(".") if node.module else []
            targets = [(head, [a.name for a in node.names])]
        else:
            continue
        relative = isinstance(node, ast.ImportFrom) and bool(node.level)
        for head, names in targets:
            hit = find(directory, head) if head or relative else None  # `from . import x`: the package itself (its __init__)
            sub = [t for n in names if (t := find(directory, [*head, n])) is not None]
            # `from pkg import mod, VALUE`: the module `pkg.mod` AND the package, whose __init__ defines what is not a module
            wanted = [*sub, *([hit] if hit and (not sub or len(sub) < len(names)) else [])]
            for target in dict.fromkeys(wanted):
                edges.append(ImportEdge(path, target, node.lineno, id(node) in typed_nodes))
            if isinstance(node, ast.ImportFrom) and node.level and hit is None and not sub:
                bad += 1
                note = note or f"{path}:{node.lineno}: relative import does not resolve to a file of the commit"
    return edges, bad, note


# ---------------------------------------------------------------------------------------------------- Go

def _go_modules(contents: dict[str, bytes], config_files: list[str]) -> dict[str, str]:
    """directory of a ``go.mod`` -> its module path."""
    out: dict[str, str] = {}
    for path in config_files:
        if path.endswith("go.mod") and path in contents:
            m = re.search(r"^module\s+(\S+)", contents[path].decode("utf-8", "replace"), re.M)
            if m:
                out[posixpath.dirname(path)] = m.group(1)
    return out


def _go(path: str, text: str, all_paths: frozenset[str], modules: dict[str, str]) -> list[ImportEdge]:
    owner = max((d for d in modules if d == "" or path.startswith(d + "/")), key=len, default=None)
    if owner is None:
        return []
    module = modules[owner]
    specs: list[tuple[str, int]] = []
    for m in _GO_BLOCK.finditer(text):
        offset = text.count("\n", 0, m.start(1))
        for lm in _GO_LINE.finditer(m.group(1)):
            specs.append((lm.group(1), offset + m.group(1).count("\n", 0, lm.start()) + 1))
    for m in _GO_ONE.finditer(text):
        specs.append((m.group(1), text.count("\n", 0, m.start()) + 1))
    edges: list[ImportEdge] = []
    for spec, line in specs:
        if spec != module and not spec.startswith(module + "/"):
            continue
        directory = posixpath.join(owner, spec[len(module):].lstrip("/")) if spec != module else owner
        files = sorted(p for p in all_paths if posixpath.dirname(p) == directory.rstrip("/") and p.endswith(".go")
                       and not p.endswith("_test.go"))
        if files:
            edges.append(ImportEdge(path, files[0], line))
    return edges
