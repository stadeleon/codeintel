#!/usr/bin/env python3
"""Reads whose target is found while the test RUNS (2026-11-19, owner's word "роби зараз").

testedges.py resolves path literals and folds simple path expressions with regexes. Three kinds of
test escaped it, each of which let a regression into the project's branch:

1. guards that walk the whole FastAPI app (`all_routes(app)`, `app.openapi()`, `get_openapi`,
   `/openapi.json`, `pkgutil.walk_packages(routers.__path__)`): they reference no symbol of the
   router they judge and read no file -> `rules` (a declarative kind in runtime-readers.json);
2. a test whose targets lie as DATA in an imported module (frontend mutants-anchors.test.ts reads
   `TARGETS[...].src` from tests/mutants/mutants.mjs) -> `data_module_edges`;
3. walks over the test's own directory or over a path built from constants of ANOTHER module
   (`TESTS_DIR = Path(__file__).resolve().parent; TESTS_DIR.rglob("*.py")`,
   `m.VERSIONS.glob(...)`, `from app.routers.help_content import FAQ_FILE`) -> `PyPaths` (an AST
   evaluator; it complements the regex pass, it does not replace it).

Nothing is executed: Python is read with `ast`, TS data modules with the literal regex of
testedges. Every edge carries `via` (ast-path | data-module:<file> | rule:<kind> | declared) so
graph_info can count them and tests_for_change can say why a test was selected.
"""
from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
import os
import re

# ---------------------------------------------------------------- declarative rules

RULES_VERSION = 1


class RulesError(ValueError):
    pass


def load_rules(path: str | None) -> dict:
    """runtime-readers.json -> validated dict. Absent path = no rules (empty, not an error).
    Every kind, every read target, every excluded test and every declared test must carry a reason:
    a row without one is refused, so a new exception is always a conscious one."""
    if not path or not os.path.exists(path):
        return {"version": RULES_VERSION, "kinds": {}, "tests": [], "http_apps": [], "sha256": "", "path": path or ""}
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise RulesError(f"{path}: not JSON: {e}") from e
    if data.get("version") != RULES_VERSION:
        raise RulesError(f"{path}: version must be {RULES_VERSION}")

    def need(obj, key, where):
        v = obj.get(key)
        if not isinstance(v, str) or not v.strip():
            raise RulesError(f"{path}: {where}: '{key}' must be a non-empty string")
        return v

    def reads(lst, where):
        if not isinstance(lst, list) or not lst:
            raise RulesError(f"{path}: {where}: 'reads' must be a non-empty list")
        for i, r in enumerate(lst):
            need(r, "path", f"{where}.reads[{i}]")
            need(r, "why", f"{where}.reads[{i}]")
        return lst

    kinds = data.get("kinds") or {}
    for name, k in kinds.items():
        need(k, "reason", f"kinds.{name}")
        reads(k.get("reads"), f"kinds.{name}")
        if not (k.get("calls") or k.get("strings")):
            raise RulesError(f"{path}: kinds.{name}: needs 'calls' and/or 'strings' to detect it")
        for i, c in enumerate(k.get("calls") or []):
            need(c, "name", f"kinds.{name}.calls[{i}]")
            need(c, "why", f"kinds.{name}.calls[{i}]")
        for i, s in enumerate(k.get("strings") or []):
            need(s, "value", f"kinds.{name}.strings[{i}]")
            need(s, "why", f"kinds.{name}.strings[{i}]")
        for i, ex in enumerate(k.get("exclude") or []):
            need(ex, "test", f"kinds.{name}.exclude[{i}]")
            need(ex, "why", f"kinds.{name}.exclude[{i}]")
    for i, h in enumerate(data.get("http_apps") or []):
        for key in ("app", "var", "why"):
            need(h, key, f"http_apps[{i}]")
        if not isinstance(h.get("callers"), list) or not h["callers"]:
            raise RulesError(f"{path}: http_apps[{i}]: 'callers' must be a non-empty list of path prefixes")
    tests = data.get("tests") or []
    for i, t in enumerate(tests):
        need(t, "test", f"tests[{i}]")
        need(t, "reason", f"tests[{i}]")
        reads(t.get("reads"), f"tests[{i}]")
    return {"version": RULES_VERSION, "kinds": kinds, "tests": tests, "http_apps": data.get("http_apps") or [],
            "sha256": hashlib.sha256(raw).hexdigest(), "path": path}


# ---------------------------------------------------------------- Python: AST path evaluation

READ_METHODS = {"glob", "rglob", "iterdir", "read_text", "read_bytes", "open", "walk", "exists", "is_file",
                "is_dir", "stat", "readlink", "samefile"}
WALK_METHODS = {"glob", "rglob", "iterdir", "walk"}
WALK_FUNCS = {"os.walk", "os.listdir", "os.scandir", "glob.glob", "glob.iglob", "pkgutil.walk_packages",
              "pkgutil.iter_modules", "walk_packages", "iter_modules"}
PATH_CTORS = {"Path", "pathlib.Path", "PurePath", "PosixPath", "pathlib.PurePath", "pathlib.PosixPath"}
SAME_VALUE = {"str", "os.fspath", "os.path.abspath", "os.path.realpath", "os.path.normpath"}
SAME_METHODS = {"resolve", "absolute", "expanduser"}
# calls that take a path without reading below it (import path set-up, path arithmetic)
NOT_A_READ = {"os.path.join", "os.path.dirname", "sys.path.insert", "sys.path.append", "os.path.relpath",
              "relative_to", "monkeypatch.syspath_prepend"}


def dotted(node) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _norm(p: str) -> str | None:
    p = os.path.normpath(p)
    if p.startswith("..") or p.startswith("/"):
        return None
    return p


class Mod:
    """A module (or package) reference: its file (x.py or x/__init__.py)."""
    __slots__ = ("file",)

    def __init__(self, file: str):
        self.file = file


class PyPaths:
    """Evaluates path-valued expressions of the Python files of one repository.

    Values: list of ('p', repo path) | ('s', string constant) | ('m', Mod). Module-level constants
    of any module are evaluated lazily and memoised, so `m.VERSIONS` and `from x import FAQ_FILE`
    resolve through the defining module."""

    def __init__(self, root: str, files: set):
        self.root, self.files = root, files
        self._consts: dict[str, dict] = {}
        self._imports: dict[str, dict] = {}
        self._trees: dict[str, ast.Module | None] = {}
        self._busy: set = set()

    # -- modules
    def tree(self, f: str):
        if f not in self._trees:
            try:
                with open(os.path.join(self.root, f), encoding="utf-8", errors="replace") as fh:
                    self._trees[f] = ast.parse(fh.read())
            except (OSError, SyntaxError, ValueError):
                self._trees[f] = None
        return self._trees[f]

    def module_file(self, name: str, importer: str) -> str | None:
        """'app.routers.billing' / '_billing_mig' -> repo file, searched like the api test
        container's sys.path: the service root (api/), the importer's directory, api/tests."""
        if not name:
            return None
        rel = name.replace(".", "/")
        svc = importer.split("/", 1)[0]
        bases = [svc, os.path.dirname(importer), f"{svc}/tests"]
        for b in bases:
            for c in (f"{b}/{rel}.py", f"{b}/{rel}/__init__.py"):
                c = os.path.normpath(c)
                if c in self.files:
                    return c
        return None

    def imports(self, f: str) -> dict:
        """alias -> ('mod', file) | ('name', module file, attr)"""
        if f in self._imports:
            return self._imports[f]
        out: dict = {}
        t = self.tree(f)
        for node in ast.walk(t) if t else ():
            if isinstance(node, ast.Import):
                for a in node.names:
                    mf = self.module_file(a.name, f)
                    if mf:
                        out[a.asname or a.name.split(".")[0]] = ("mod", mf) if a.asname else \
                            ("mod", self.module_file(a.name.split(".")[0], f) or mf)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for a in node.names:
                    sub = self.module_file(f"{node.module}.{a.name}", f)
                    if sub:
                        out[a.asname or a.name] = ("mod", sub)
                        continue
                    mf = self.module_file(node.module, f)
                    if mf:
                        out[a.asname or a.name] = ("name", mf, a.name)
        self._imports[f] = out
        return out

    def consts(self, f: str) -> dict:
        """Module-level names of `f` with a path / string / module value."""
        if f in self._consts:
            return self._consts[f]
        if f in self._busy:
            return {}
        self._busy.add(f)
        env: dict = {}
        t = self.tree(f)
        for node in (t.body if t else ()):
            self._bind_assign(node, f, env)
        self._busy.discard(f)
        self._consts[f] = env
        return env

    def _bind_assign(self, node, f, env):
        if isinstance(node, ast.Assign):
            v = self.eval(node.value, f, env)
            if v:
                for tg in node.targets:
                    if isinstance(tg, ast.Name):
                        env[tg.id] = v
        elif isinstance(node, ast.AnnAssign) and node.value is not None and isinstance(node.target, ast.Name):
            v = self.eval(node.value, f, env)
            if v:
                env[node.target.id] = v

    def lookup(self, name: str, f: str, env: dict):
        if name == "__file__":
            return [("p", f)]
        if name in env:
            return env[name]
        imp = self.imports(f).get(name)
        if imp:
            if imp[0] == "mod":
                return [("m", Mod(imp[1]))]
            return self.consts(imp[1]).get(imp[2])
        return None

    # -- evaluation
    def eval(self, node, f: str, env: dict):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [("s", node.value)]
        if isinstance(node, ast.Name):
            return self.lookup(node.id, f, env)
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            out = []
            for e in node.elts:
                out += self.eval(e, f, env) or []
            return out or None
        if isinstance(node, ast.Attribute):
            if node.attr == "parent":
                base = self.eval(node.value, f, env)
                return [("p", os.path.dirname(v)) for k, v in base or () if k == "p"] or None
            base = self.eval(node.value, f, env)
            out = []
            for k, v in base or ():
                if k != "m":
                    continue
                if node.attr == "__file__":
                    out.append(("p", v.file))
                elif node.attr == "__path__" and v.file.endswith("/__init__.py"):
                    out.append(("p", os.path.dirname(v.file)))
                else:
                    sub = None
                    if v.file.endswith("/__init__.py"):
                        pkg = os.path.dirname(v.file)
                        sub = next((c for c in (f"{pkg}/{node.attr}.py", f"{pkg}/{node.attr}/__init__.py")
                                    if c in self.files), None)
                    if sub:
                        out.append(("m", Mod(sub)))
                    else:
                        out += self.consts(v.file).get(node.attr) or []
            return out or None
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
            idx = node.slice
            if isinstance(idx, ast.Constant) and isinstance(idx.value, int):
                base = self.eval(node.value.value, f, env)
                out = []
                for k, v in base or ():
                    if k == "p":
                        for _ in range(idx.value + 1):
                            v = os.path.dirname(v)
                        out.append(("p", v))
                return out or None
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left = [v for k, v in self.eval(node.left, f, env) or () if k == "p"]
            right = [v for k, v in self.eval(node.right, f, env) or () if k == "s"]
            if left and right:
                return [("p", os.path.join(l, r)) for l in left for r in right]
            return None
        if isinstance(node, ast.Call):
            name = dotted(node.func)
            if name in PATH_CTORS or name in SAME_VALUE or name == "os.path.join":
                vals = [self.eval(a, f, env) or [] for a in node.args]
                if not vals or not vals[0]:
                    return None
                base = []
                for k, v in vals[0]:
                    if k == "p":
                        base.append(v)
                    elif k == "s" and v.startswith("/repo/") and name in PATH_CTORS | {"os.path.join"}:
                        base.append(v[len("/repo/"):].strip("/") or ".")
                    elif k == "s" and v == "/repo":
                        base.append(".")
                if name == "os.path.dirname":
                    base = [os.path.dirname(b) for b in base]
                for rest in vals[1:]:
                    segs = [v for k, v in rest if k == "s"]
                    if not segs:
                        break
                    base = [os.path.join(b, s) for b in base for s in segs]
                return [("p", b) for b in base] or None
            if name == "os.path.dirname" and node.args:
                base = self.eval(node.args[0], f, env)
                return [("p", os.path.dirname(v)) for k, v in base or () if k == "p"] or None
            if isinstance(node.func, ast.Attribute) and node.func.attr in SAME_METHODS:
                return self.eval(node.func.value, f, env)
        return None

    # -- reads of one test-side file
    def reads(self, f: str):
        """-> [(repo path, line, walk)] for every path value used in a read context:
        receiver of a read method, argument of a call (any call: a helper taking a path reads it),
        or the left side of `/` with a runtime right side (a file chosen at run time below it)."""
        t = self.tree(f)
        if t is None:
            return []
        module_env = dict(self.consts(f))
        out: list = []

        def visit_scope(body_nodes, env):
            # bind assignments and loop targets of this scope (flow-insensitive), then find reads
            for node in body_nodes:
                for sub in ast.walk(node):
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and sub is not node:
                        continue
                    if isinstance(sub, (ast.Assign, ast.AnnAssign)):
                        self._bind_assign(sub, f, env)
                    elif isinstance(sub, (ast.For, ast.AsyncFor, ast.comprehension)):
                        tg = sub.target
                        if isinstance(tg, ast.Name):
                            v = self.eval(sub.iter, f, env)
                            if v and all(k in ("p", "s") for k, _ in v):
                                env[tg.id] = v
            for node in body_nodes:
                for sub in ast.walk(node):
                    self._read_ctx(sub, f, env, out)

        visit_scope(t.body, module_env)
        for fn in ast.walk(t):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit_scope(fn.body, dict(module_env))
        return out

    def _paths(self, node, f, env):
        return [v for k, v in self.eval(node, f, env) or () if k == "p"]

    def _read_ctx(self, node, f, env, out):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Call):
            name = dotted(node.func)
            if name in PATH_CTORS or name in SAME_VALUE or name in NOT_A_READ or (
                    isinstance(node.func, ast.Attribute) and node.func.attr in ("relative_to", "is_relative_to")):
                return
            if isinstance(node.func, ast.Attribute) and node.func.attr in READ_METHODS:
                pat = _glob_pattern(node)
                for p in self._paths(node.func.value, f, env):
                    if pat and pat[1]:
                        out.append((os.path.join(p, pat[1]), line, True, pat[0]))
                    else:
                        out.append((p, line, node.func.attr in WALK_METHODS, pat[0] if pat else ""))
            walk = name in WALK_FUNCS or name.rsplit(".", 1)[-1] in ("walk_packages", "iter_modules")
            for a in list(node.args) + [k.value for k in node.keywords]:
                for p in self._paths(a, f, env):
                    out.append((p, line, walk, ""))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            right = self.eval(node.right, f, env)
            if not right or any(k != "s" for k, _ in right):
                for p in self._paths(node.left, f, env):
                    out.append((p, line, False, ""))


def py_reads(pp: PyPaths, f: str):
    """Normalised, in-repo reads of a Python test-side file."""
    out = []
    for p, line, walk, pattern in pp.reads(f):
        n = _norm(p)
        if n is None or n == f:
            continue
        out.append((n, line, walk, pattern))
    return out


# ---------------------------------------------------------------- Python: rule kinds

def _call_names_and_strings(tree):
    """-> ({terminal or dotted call name: first line}, {string constant used as a call argument: first line}).
    Docstrings and comments never count: only call nodes and their arguments are read."""
    calls: dict = {}
    strings: dict = {}
    named: dict = {}  # NAME = "literal" anywhere in the file: the name passed to a call counts as the literal
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            for tg in n.targets:
                if isinstance(tg, ast.Name):
                    named[tg.id] = n.value.value
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            d = dotted(n.func) or (n.func.attr if isinstance(n.func, ast.Attribute) else "")
            if d:
                calls.setdefault(d, n.lineno)
            for a in list(n.args) + [k.value for k in n.keywords]:
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    strings.setdefault(a.value, n.lineno)
                elif isinstance(a, ast.Name) and a.id in named:
                    strings.setdefault(named[a.id], n.lineno)
    return calls, strings


def _match_call(spec: str, calls: dict):
    for d, line in calls.items():
        if spec == d or d.endswith("." + spec) or ("." not in spec and d.rsplit(".", 1)[-1] == spec):
            return line
    return None


def rule_matches(rules: dict, pp: PyPaths, f: str):
    """-> [(kind, line, detail)] of rule kinds this Python test-side file matches."""
    kinds = rules.get("kinds") or {}
    if not kinds:
        return []
    t = pp.tree(f)
    if t is None:
        return []
    calls, strings = _call_names_and_strings(t)
    out = []
    for name, k in kinds.items():
        if k.get("service") and not f.startswith(k["service"] + "/"):
            continue
        if any(ex["test"] == f for ex in k.get("exclude") or ()):
            continue
        hit = None
        for c in k.get("calls") or ():
            spec = c["name"]
            line = _match_call(spec, calls)
            if line is not None and (hit is None or line < hit[0]):
                hit = (line, f"call {spec}")
        for sv in k.get("strings") or ():
            s = sv["value"]
            if s in strings and (hit is None or strings[s] < hit[0]):
                hit = (strings[s], f"string {s!r}")
        if hit:
            out.append((name, hit[0], hit[1]))
    return out


# ---------------------------------------------------------------- TS: data modules imported by a reader

_TS_IMPORT = re.compile(r"""^\s*import\s+(?!type\b)[^'";]*?\s+from\s+['"](\.{1,2}/[^'"]+)['"]""", re.M)
DATA_EXT = ("", ".mjs", ".js", ".cjs", ".ts", ".json")


def ts_local_imports(src: str, f: str, files: set):
    """-> [(repo file, line)] for relative runtime imports of a TS/JS file."""
    out = []
    for m in _TS_IMPORT.finditer(src):
        base = os.path.normpath(os.path.join(os.path.dirname(f), m.group(1)))
        for e in DATA_EXT:
            if base + e in files:
                out.append((base + e, src.count("\n", 0, m.start()) + 1))
                break
    return out


def _glob_pattern(call: ast.Call):
    """`X.glob("*.py")` / `X.rglob("*.py")` with a constant pattern -> ("glob:*.py" | "rglob:*.py", subdir).
    The pattern narrows a directory edge to the files it can match (new files included); a pattern
    with a directory part moves the base down (`glob("a/*.py")` -> base X/a, "glob:*.py"); a "**"
    part makes it recursive. A runtime pattern (f-string) -> None: the whole directory."""
    meth = call.func.attr if isinstance(call.func, ast.Attribute) else ""
    if meth not in ("glob", "rglob") or not call.args:
        return None
    a = call.args[0]
    if not (isinstance(a, ast.Constant) and isinstance(a.value, str)) or not a.value:
        return None
    pat = a.value
    rec = meth == "rglob"
    sub = ""
    if "/" in pat:
        head, name = pat.rsplit("/", 1)
        parts = [x for x in head.split("/") if x]
        if "**" in parts:
            rec = True
            parts = parts[:parts.index("**")]
        if any(ch in x for x in parts for ch in "*?["):
            return None
        sub, pat = "/".join(parts), name
    if pat == "**":
        return ("", sub)
    return (("rglob:" if rec else "glob:") + pat, sub)


def pattern_matches(pattern: str, base: str, path: str) -> bool:
    """Does a changed `path` fall under a directory edge (`base`, `pattern`)? '' = everything below."""
    if not (path + "/").startswith(base.rstrip("/") + "/") and base not in (".", ""):
        return False
    if not pattern:
        return True
    name = os.path.basename(path)
    for alt in pattern.split("|"):
        kind, _, pat = alt.partition(":")
        if kind == "rglob" and fnmatch.fnmatchcase(name, pat):
            return True
        if kind == "glob" and os.path.dirname(path) == base and fnmatch.fnmatchcase(name, pat):
            return True
    return False


_JS_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_JS_LINE_COMMENT = re.compile(r"(^|[\s;,{}()\[\]])//[^\n]*")


def strip_js_comments(src: str) -> str:
    """Drop /* */ and // comments (a // right after ':' as in 'http://' is kept). Data modules are
    read for their literals; a path mentioned in a comment is prose, not something the test reads."""
    src = _JS_BLOCK_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), src)
    return _JS_LINE_COMMENT.sub(lambda m: m.group(1), src)
