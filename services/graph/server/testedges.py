#!/usr/bin/env python3
"""Static edges "test reads a file / directory as text".

SCIP sees symbol references only. A test that opens `frontend/src/**/*.tsx` as text, walks
`api/app` with `ast.parse`, or runs alembic over `api/alembic/versions` depends on those
files without referencing a single symbol in them. This module finds such reads statically
(nothing is executed) and yields edges for the graph:

    file  test -> repo file        (TEST_READS_FILE)
    dir   test -> repo directory   (TEST_READS_DIR: everything below it)
    gap   test -> literal that looks like a repo path but resolves to nothing (ReadGap)

Method
  1. A test-side file (Layout.test_side of the project: e.g. api/tests/**.py, web/**.test.ts(x),
     helpers under tests/, Go *_test.go) is a *reader* when it contains a read
     marker for its language (open/read_text/glob/os.walk/readFileSync/readdirSync/os.ReadFile/...).
  2. In a reader, every string literal that looks like a path is resolved:
       relative to the test's directory; '/repo/<x>' (api test container mount); the TS alias
       '@/' -> <service>/src/; then by suffix against the repository's file/dir list, also with
       .ts/.tsx/.py/index.* appended.
  3. Path expressions are folded, not just literals:
       Python  NAME = Path(__file__).resolve().parent.parent;  X = NAME / "app";  X / "a" / "b"
       TS      SRC = fileURLToPath(new URL('../src', import.meta.url)); join(import.meta.dir, '..', 'src');
               join(SRC, 'app', 'layout.tsx'); resolve(__dirname, ...)
       Go      filepath.Join("..", "..", "contracts", "x")
  4. Literals that are not repo paths are classified, not reported as blind spots:
     MIME types, CIDRs/IPs, Tailwind classes ('bg-brand/10'), time zones, package specifiers
     ('next/navigation', '@tanstack/react-query'), bare extensions ('.tsx'), bare file names that
     only pattern-match (page.tsx) or name a fixture created at run time ('sample.py').
     Their counts go to `ignored` so the classification stays inspectable.

Known holes (by construction): paths assembled from runtime data (JSON, parameters, loops)
resolve only up to the last folded base; comments/docstrings with paths add extra edges
(over-selection, safe).

CLI (in a container, repo mounted read-only):
    python -I testedges.py <repo_root> edges            -> TSV test, kind, target, line
    python -I testedges.py <repo_root> select <file>... -> tests selected by changed files
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field

import http_routes
import runtime_reads

SKIP_DIRS = {".claude", "node_modules", ".git", "__pycache__", ".next", "dist", "build", ".venv",
             "coverage", ".pytest_cache", ".mypy_cache"}


@dataclass(frozen=True)
class Layout:
    """Where a project keeps its tests (codeintel-projects.yaml, graph.test_layout; projects.Project.layout()).

    services     top-level directories indexed by the graph (a path's first segment)
    ts_services  TypeScript services whose '@/' import alias means '<service>/src/'
    test_side    regexes of test-side files: runnable tests plus helpers that live next to them
    """
    services: tuple = ()
    ts_services: tuple = ()
    test_side: tuple = ()
    _rx: object = field(default=None, compare=False, repr=False)

    def __post_init__(self):
        rx = re.compile("|".join(f"(?:{p})" for p in self.test_side)) if self.test_side else None
        object.__setattr__(self, "_rx", rx)

    @classmethod
    def from_dict(cls, d: dict | None) -> "Layout":
        d = d or {}
        return cls(tuple(d.get("services") or ()), tuple(d.get("ts_services") or ()), tuple(d.get("test_side") or ()))

    def is_test_side(self, path: str) -> bool:
        return bool(self._rx and self._rx.search(path))

    def is_runnable(self, path: str) -> bool:
        return self.is_test_side(path) and bool(RUNNABLE_RE.search(path))

    def service_of(self, path: str) -> str:
        head = path.split("/", 1)[0]
        return head if head in self.services else ""


# The layout of the project being indexed (one project per process: scip2kuzu, the CLI below); the graph
# server serves several projects and passes each project's Layout explicitly instead.
_LAYOUT = Layout()


def configure(layout) -> Layout:
    global _LAYOUT
    _LAYOUT = layout if isinstance(layout, Layout) else Layout.from_dict(layout)
    return _LAYOUT


# Runnable test files (what a test runner collects).
RUNNABLE_RE = re.compile(
    r"((^|/)test_[^/]*\.py$)"
    r"|(\.test\.tsx?$)"
    r"|(_test\.go$)"
)

MARKERS = {
    "py": re.compile(
        r"\bopen\(|read_text\(|read_bytes\(|\.glob\(|rglob\(|os\.walk\(|os\.listdir\(|iterdir\(|/repo/"
        r"|\bast\.parse\(|tokenize\.|alembic\.ini|ScriptDirectory|command\.upgrade\("
    ),
    "ts": re.compile(r"readFileSync|readdirSync|Bun\.file\(|globSync|new Glob\(|statSync|existsSync|readFile\("
                     r"|readdir\(|Bun\.spawn|spawnSync\("),
    "go": re.compile(r"os\.ReadFile|os\.Open|filepath\.Walk|WalkDir|filepath\.Glob|parser\.Parse|os\.ReadDir"
                     r"|go:embed|os\.Stat\("),
}

STR_RE = {
    "py": re.compile(r"""(?:[rbuf]{0,2})("((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)')"""),
    # template literals are matched whole (with ${...}); a dynamic one keeps its static prefix
    "ts": re.compile(r"""("((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)'|`((?:[^`\\]|\\.)*)`)"""),
    "go": re.compile(r"""("([^"\\\n]*)"|`([^`]*)`)"""),
}

PATHISH = re.compile(r"^[\w@().\-/\[\]]+$")
EXT = re.compile(r"\.(py|ts|tsx|js|mjs|cjs|go|ya?ml|json|sql|md|toml|txt|ini|cfg|css|html|lock|mod|sum|sh|conf"
                 r"|env|caddy|proto|csv|tsv|svg|woff2?|ttf)$")
BARE_NAMES = {"Dockerfile", "Makefile", "docker-compose.yml", "requirements.txt", "package.json", "bun.lock",
              "go.mod", "go.sum", "alembic.ini", "tsconfig.json"}
TRY_EXT = ("", ".ts", ".tsx", "/index.ts", "/index.tsx", ".py", ".go", ".js", ".mjs")

# Literal classes that are never repo paths.
_IGNORE = [
    ("bare-extension", re.compile(r"^[._]?[\w-]*\.(?:[a-z]{1,5}\.)?[a-z]{1,5}$")),  # judged below: only when no slash
    ("mime", re.compile(r"^(application|text|image|audio|video|multipart|font)/[\w.+-]+$")),
    ("cidr-or-ip", re.compile(r"^\d{1,3}(\.\d{1,3}){1,3}(/\S*)?$")),
    ("css-class", re.compile(r"^-?[a-z][a-z0-9]*(-[a-z0-9]+)*/\d+$")),
    ("time-zone", re.compile(r"^[A-Z][a-z]+/[A-Z][A-Za-z_]+$")),
]


def lang_of(path: str) -> str:
    if path.endswith(".py"):
        return "py"
    if path.endswith(".go"):
        return "go"
    return "ts"


def is_test_side(path: str, layout: Layout | None = None) -> bool:
    return (layout or _LAYOUT).is_test_side(path)


def is_runnable(path: str, layout: Layout | None = None) -> bool:
    return (layout or _LAYOUT).is_runnable(path)


def service_of(path: str, layout: Layout | None = None) -> str:
    return (layout or _LAYOUT).service_of(path)


@dataclass
class Repo:
    files: set
    dirs: set
    fidx: dict
    didx: dict
    names: set = field(default_factory=set)       # basenames of files
    dirnames: set = field(default_factory=set)    # basenames of dirs


def _suffix_index(paths) -> dict:
    idx: dict[str, list[str]] = {}
    for p in paths:
        parts = p.split("/")
        for i in range(len(parts)):
            idx.setdefault("/".join(parts[i:]), []).append(p)
    return idx


def scan_repo(root: str) -> Repo:
    files, dirs = [], set()
    for d, subdirs, names in os.walk(root):
        subdirs[:] = sorted(s for s in subdirs if s not in SKIP_DIRS)
        rel_d = os.path.relpath(d, root)
        if rel_d != ".":
            dirs.add(rel_d)
        for n in names:
            files.append(os.path.normpath(os.path.join(rel_d, n)))
    return Repo(set(files), dirs, _suffix_index(files), _suffix_index(sorted(dirs)),
                {os.path.basename(f) for f in files}, {os.path.basename(d) for d in dirs})


def _norm(p: str) -> str | None:
    p = os.path.normpath(p)
    if p.startswith("..") or p.startswith("/") or p == ".":
        return None
    return p


def classify(path: str, repo: Repo):
    """Exact repo path -> ('file'|'dir', [path]) or None."""
    for e in TRY_EXT:
        c = path + e
        if c in repo.files:
            return ("file", [c])
        if not e and c in repo.dirs:
            return ("dir", [c])
    return None


def resolve_literal(lit: str, test: str, repo: Repo):
    """-> (kind, [targets]) with kind in file|dir|gap|ignored:<reason>, or None (not path-like)."""
    lit = lit.strip()
    if not lit or len(lit) > 200 or not PATHISH.match(lit):
        return None
    svc = service_of(test)
    if lit.startswith("/repo/"):
        lit = lit[len("/repo/"):]
    elif lit.startswith("@/") and svc in _LAYOUT.ts_services:
        if lit == "@/":
            return ("ignored:alias-prefix", [lit])
        r = classify(f"{svc}/src/{lit[2:]}", repo)
        return r or ("gap", [lit])
    elif lit.startswith("/"):
        return None  # URL paths (/api/...), absolute container paths
    if lit.startswith("github.com/"):
        return None
    if test.endswith(".go") and not lit.startswith(".") and "." not in lit.split("/")[0] and not EXT.search(lit):
        return None  # Go standard-library import paths
    stripped = lit.strip("/")
    has_slash = "/" in stripped
    if not has_slash and not EXT.search(lit) and lit not in BARE_NAMES:
        return None
    cands = []
    if lit.startswith("."):
        # relative to the test's directory, then to its service root (bun/pytest cwd)
        for base in (os.path.dirname(test), svc):
            n = _norm(os.path.join(base, lit)) if base else None
            if n:
                cands.append(n)
    n = _norm(stripped)
    if n:
        cands.append(n)
    for c in cands:
        r = classify(c, repo)
        if r:
            return r
    key = os.path.normpath(lit.lstrip("./").strip("/")) if not lit.startswith("..") else None
    if key and (key.count("/") >= 1 or (EXT.search(key) and key not in ("index.ts", "index.tsx", "__init__.py"))):
        for e in TRY_EXT:
            hits = repo.fidx.get(key + e)
            if hits and len(hits) <= 5:
                return ("file", hits)
        hits = repo.didx.get(key)
        if hits and len(hits) <= 5:
            return ("dir", hits)
    # Not resolved: decide between "blind spot" and "never was a repo path".
    if not has_slash:
        if lit.startswith(".") and lit.count(".") == 1 or re.fullmatch(r"_?[\w-]*\.\w+", lit) and lit.startswith("_"):
            return ("ignored:bare-extension", [lit])
        if os.path.basename(lit) in repo.names:
            return ("ignored:name-pattern", [lit])
        return ("ignored:fixture-name", [lit])
    for reason, rx in _IGNORE[1:]:
        if rx.match(stripped):
            return (f"ignored:{reason}", [lit])
    first = stripped.split("/", 1)[0]
    if not EXT.search(stripped) and first not in repo.dirnames and not lit.startswith("."):
        return ("ignored:package-or-word", [lit])  # next/navigation, @tanstack/react-query, oven/bun
    return ("gap", [lit])


# ---------------------------------------------------------------- Python path variables
_PY_FILE = re.compile(r"Path\(__file__\)(?:\.resolve\(\))?((?:\.parent)+|\.parents\[(\d+)\])")
_PY_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]+)?=\s*(.+)$", re.M)
_PY_SEGS = re.compile(r"""\s*/\s*["']([^"']+)["']""")


def _py_base(expr: str, test: str, env: dict):
    m = _PY_FILE.match(expr)
    if m:
        ups = m.group(1).count(".parent") if m.group(2) is None else int(m.group(2)) + 1
        base = os.path.dirname(test)
        for _ in range(ups - 1):
            base = os.path.dirname(base)
        rest = expr[m.end():]
    else:
        m = re.match(r"Path\(\s*[\"']/repo/?([^\"']*)[\"']\s*\)", expr)
        if m:
            base, rest = m.group(1).strip("/") or ".", expr[m.end():]
        else:
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)((?:\.parent)*)", expr)
            if not m or m.group(1) not in env:
                return None
            base = env[m.group(1)]
            for _ in range(m.group(2).count(".parent")):
                base = os.path.dirname(base)
            rest = expr[m.end():]
    segs, pos = [], 0
    for s in _PY_SEGS.finditer(rest):
        if s.start() != pos:
            break
        segs.append(s.group(1))
        pos = s.end()
    return os.path.normpath(os.path.join(base, *segs)) if segs else os.path.normpath(base)


def py_path_exprs(src: str, test: str):
    """-> {(repo_path, line)} for module-level Path variables that are read through."""
    env: dict = {}
    for m in _PY_ASSIGN.finditer(src):
        val = _py_base(m.group(2).strip(), test, env)
        if val is not None and not val.startswith(".."):
            env[m.group(1)] = val
    out = set()
    for name, base in env.items():
        defs = [m.start() for m in re.finditer(r"^" + re.escape(name) + r"\s*(?::[^=\n]+)?=", src, re.M)]
        # The variable itself counts only when something reads through it (not just joins on it).
        used = re.compile(
            r"\b" + re.escape(name) + r"\.(?:r?glob|iterdir|read_text|read_bytes|open|walk)\("
            r"|(?:os\.walk|os\.listdir|open|glob\.glob|parse|Config|ScriptDirectory\w*)\(\s*(?:str\()?\s*"
            + re.escape(name) + r"\b(?!\s*/)"
            r"|\bfor\s+\w+\s+in\s+" + re.escape(name) + r"\b"
            r"|\b" + re.escape(name) + r"\s*/\s*(?:f[\"']|[A-Za-z_])"  # NAME / f"{x}.py", NAME / name
        )
        u = used.search(src)
        if u:
            out.add((base, src.count("\n", 0, u.start()) + 1))
        for m in re.finditer(r"\b" + re.escape(name) + r"((?:\s*/\s*[\"'][^\"']+[\"'])+)", src):
            line_start = src.rfind("\n", 0, m.start()) + 1
            if line_start in defs or _PY_ASSIGN.match(src[line_start:m.end()]) and src[line_start] not in " \t":
                continue  # `X = NAME / "a"` at module level: a definition, X is judged on its own
            out.add((os.path.normpath(os.path.join(base, *re.findall(r"[\"']([^\"']+)[\"']", m.group(1)))),
                     src.count("\n", 0, m.start()) + 1))
    return out


# ---------------------------------------------------------------- TS / Go path expressions
_TS_HERE = re.compile(r"^(?:import\.meta\.dir(?:name)?|__dirname)$")
_TS_URL = re.compile(r"""^(?:fileURLToPath\(\s*)?new URL\(\s*(['"`])([^'"`]+)\1\s*,\s*import\.meta\.url\s*\)\s*\)?$""")
_TS_CALL = re.compile(r"\b(?:path\.)?(join|resolve)\(")
_GO_CALL = re.compile(r"\b(?:filepath|path)\.Join\(")
_TS_ASSIGN = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::\s*[\w<>\[\]| ]+)?=\s*")
_GO_ASSIGN = re.compile(r"\b([A-Za-z_]\w*)\s*:?=\s*")


def _split_args(s: str) -> list[str]:
    out, depth, cur, q = [], 0, [], None
    for ch in s:
        if q:
            cur.append(ch)
            if ch == q:
                q = None
            continue
        if ch in "'\"`":
            q = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return out


def _call_args(src: str, open_paren: int) -> tuple[str, int] | None:
    depth, q = 0, None
    for i in range(open_paren, min(len(src), open_paren + 600)):
        ch = src[i]
        if q:
            if ch == q:
                q = None
            continue
        if ch in "'\"`":
            q = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return src[open_paren + 1:i], i + 1
    return None


def _eval_path(expr: str, test: str, env: dict, lang: str):
    """Fold a TS/Go path expression into a repo path (or its longest known prefix)."""
    expr = expr.strip().rstrip(";").strip()
    here = os.path.dirname(test)
    if lang == "ts":
        if _TS_HERE.match(expr):
            return here
        m = _TS_URL.match(expr)
        if m:
            return os.path.normpath(os.path.join(here, m.group(2)))
    lit = re.fullmatch(r"""(['"`])([^'"`$]*)\1""", expr)
    if lit:
        return None  # a bare literal is handled by the literal pass
    if expr in env:
        return env[expr]
    m = (_TS_CALL if lang == "ts" else _GO_CALL).match(expr)
    if not m:
        return None
    got = _call_args(expr, m.end() - 1)
    if not got or got[1] != len(expr):
        return None
    args = _split_args(got[0])
    if not args:
        return None
    first = args[0]
    lm = re.fullmatch(r"""(['"`])([^'"`$]*)\1""", first)
    if lm:
        if lang == "go":
            base, segs_from = here, 0  # Go tests run in their package directory
        else:
            return None  # join('app', '(dashboard)'): relative to an unknown base
    else:
        base = _eval_path(first, test, env, lang)
        if base is None:
            return None
        segs_from = 1
    out = base
    for a in args[segs_from:]:
        lm = re.fullmatch(r"""(['"`])([^'"`$]*)\1""", a)
        if not lm:
            # runtime part: keep the folded prefix (over-selection, safe) -- but never a whole
            # service or the repo root: join(FRONTEND_ROOT, dir) says nothing about frontend/.
            if os.path.normpath(out) in _LAYOUT.services or os.path.normpath(out) == ".":
                return None
            break
        out = os.path.join(out, lm.group(2))
    return os.path.normpath(out)


def expr_paths(src: str, test: str, lang: str):
    """-> {(repo_path, line)} from folded join/resolve/URL expressions (TS, Go)."""
    env: dict = {}
    assign_rx = _TS_ASSIGN if lang == "ts" else _GO_ASSIGN
    rhs_spans = []
    for m in assign_rx.finditer(src):
        start = m.end()
        end = src.find("\n", start)
        end = len(src) if end < 0 else end
        rhs = src[start:end].strip().rstrip(";")
        # multi-line call on the RHS
        cm = (_TS_CALL if lang == "ts" else _GO_CALL).match(rhs) or re.match(r"fileURLToPath\(", rhs)
        if cm:
            got = _call_args(src, start + src[start:].index("("))
            if got:
                rhs = src[start:got[1]]
                end = got[1]
        v = _eval_path(rhs, test, env, lang)
        if v is not None and not v.startswith(".."):
            env[m.group(1)] = v
            rhs_spans.append((start, end, m.group(1)))
    out = set()
    # variables used other than as the first argument of another join/resolve
    def_pos = {m.start(1) for m in assign_rx.finditer(src)}
    for name, base in env.items():
        for u in re.finditer(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])", src):
            if u.start() in def_pos:
                continue  # its own definition
            before = src[max(0, u.start() - 20):u.start()]
            if re.search(r"(?:path\.)?(?:join|resolve|Join)\(\s*$", before):
                continue  # base of another join: that join is judged on its own
            out.add((base, src.count("\n", 0, u.start()) + 1))
            break
    # inline join/resolve calls (not RHS of a recorded variable)
    call_rx = _TS_CALL if lang == "ts" else _GO_CALL
    for m in call_rx.finditer(src):
        if any(s <= m.start() < e for s, e, _ in rhs_spans):
            continue
        before = src[max(0, m.start() - 20):m.start()]
        if re.search(r"(?:path\.)?(?:join|resolve|Join)\(\s*$", before):
            continue
        got = _call_args(src, m.end() - 1)
        if not got:
            continue
        v = _eval_path(src[m.start():got[1]], test, env, lang)
        if v is not None and not v.startswith("..") and v != ".":
            out.add((v, src.count("\n", 0, m.start()) + 1))
    return out


# ---------------------------------------------------------------- driver
@dataclass
class Result:
    edges: list            # (test, kind, target, line) kind in file|dir|gap
    readers: int
    ignored: Counter
    no_literal: list       # readers with no resolved edge at all
    via: dict = field(default_factory=dict)        # (test, kind, target) -> text | ast-path | data-module:<f> | rule:<k> | declared
    runtime: Counter = field(default_factory=Counter)  # counts of the runtime passes (runtime_reads.py)
    rules: dict = field(default_factory=dict)      # loaded runtime-readers.json (sha256, path, kinds, tests)
    rule_hits: list = field(default_factory=list)  # (test, kind, line, detail)
    unresolved: list = field(default_factory=list)  # rule / declared read targets that are not in the repo
    pattern: dict = field(default_factory=dict)    # (test, "dir", target) -> "glob:*.py|rglob:x" (absent = everything below)
    route_calls: list = field(default_factory=list)  # (test, router file, line, method, template, route, endpoint)
    http_info: dict = field(default_factory=dict)    # app -> {"routes": n, "problems": [...]}


def _closest_existing(path: str, repo: Repo, test: str):
    """A folded path that does not exist: fall back to its deepest existing directory below the
    service root (join(SRC, 'app', name) with a runtime name -> SRC/app)."""
    r = classify(path, repo)
    if r:
        return r
    p = path
    while p and p != "." and "/" in p:
        p = os.path.dirname(p)
        if p in repo.dirs and p not in _LAYOUT.services and p != os.path.dirname(test):
            return ("dir", [p])
    return None


def extract(root: str, repo: Repo | None = None, rules: dict | None = None) -> Result:
    """rules = runtime_reads.load_rules(...) (None = no declarative rules; the AST and data-module
    passes run regardless)."""
    repo = repo or scan_repo(root)
    rules = rules or runtime_reads.load_rules(None)
    pp = runtime_reads.PyPaths(root, repo.files)
    out, ignored, no_lit, readers = [], Counter(), [], 0
    via_all: dict = {}
    pat_all: dict = {}
    runtime: Counter = Counter()
    rule_hits, unresolved = [], []
    declared = {}
    for d in rules.get("tests") or ():
        declared.setdefault(d["test"], []).append(d)
        if d["test"] not in repo.files:
            unresolved.append(("declared-test", d["test"], d["reason"]))

    def rule_target(path: str, where: str):
        r = classify(os.path.normpath(path.rstrip("/")), repo)
        if not r:
            unresolved.append((where, path, ""))
        return r

    for t in sorted(repo.files):
        if not is_test_side(t):
            continue
        lang = lang_of(t)
        try:
            with open(os.path.join(root, t), encoding="utf-8", errors="replace") as fh:
                src = fh.read()
        except OSError:
            continue
        is_reader = bool(MARKERS[lang].search(src))
        if not is_reader and lang != "py" and t not in declared:
            continue
        readers += int(is_reader)
        seen: dict = {}

        def add(kind, tgt, line, via="text", own_dir_ok=False, pattern=""):
            if tgt == t or (kind == "dir" and tgt == os.path.dirname(t) and lang != "go" and not own_dir_ok):
                return False
            if (kind, tgt) not in seen:
                seen[(kind, tgt)] = [line, via, pattern]
                return True
            cur = seen[(kind, tgt)]
            if cur[2] and pattern != cur[2]:  # widen a narrowed directory edge: "" = everything below
                cur[2] = "" if not pattern else "|".join(sorted(set(cur[2].split("|")) | {pattern}))
            return False
        if is_reader:
            for m in STR_RE[lang].finditer(src):
                before = src[max(0, m.start() - 12):m.start()]
                if re.search(r"(from\s*|import\(\s*|require\(\s*|import\s+|mock\.module\(\s*)$", before):
                    continue  # import specifiers: the SCIP graph already has them
                lit = next((g for g in m.groups()[1:] if g is not None), None)
                if lit is None:
                    continue
                cut = lit.find("${") if lang == "ts" else lit.find("{") if lang == "py" else -1
                if cut >= 0:
                    # `../src/${rel}`, f"{API}/x/{name}.py": only the static prefix is a path, and only
                    # up to its last "/" (a directory everything below which may be read)
                    lit = lit[:cut]
                    lit = lit[:lit.rfind("/")] if "/" in lit else ""
                    if not lit or lit in (".", ".."):
                        continue
                r = resolve_literal(lit, t, repo)
                if not r:
                    continue
                kind, targets = r
                line = src.count("\n", 0, m.start()) + 1
                if kind.startswith("ignored:"):
                    ignored[kind[8:]] += 1
                    continue
                for tgt in targets:
                    add(kind, tgt, line)
            folded = py_path_exprs(src, t) if lang == "py" else expr_paths(src, t, lang)
            for path, line in folded:
                r = _closest_existing(path, repo, t)
                if r:
                    add(r[0], r[1][0], line)
        # --- runtime passes (runtime_reads.py)
        if lang == "py":
            for path, line, walk, pattern in runtime_reads.py_reads(pp, t):
                if path in _LAYOUT.services or path == ".":
                    if not walk:
                        runtime["ast_dropped_service_root"] += 1
                        continue
                r = classify(path, repo) or (None if walk else _closest_existing(path, repo, t))
                if r and add(r[0], r[1][0], line, "ast-path", own_dir_ok=walk and r[0] == "dir",
                             pattern=pattern if r[0] == "dir" and r[1][0] == path else ""):
                    runtime["ast_path"] += 1
            for kind_name, line, detail in runtime_reads.rule_matches(rules, pp, t):
                rule_hits.append((t, kind_name, line, detail))
                for rd in rules["kinds"][kind_name]["reads"]:
                    r = rule_target(rd["path"], f"kind:{kind_name}")
                    if r and add(r[0], r[1][0], line, f"rule:{kind_name}", own_dir_ok=True):
                        runtime[f"rule:{kind_name}"] += 1
        elif lang == "ts" and is_reader:
            svc = service_of(t)
            todo = runtime_reads.ts_local_imports(src, t, repo.files)
            done = set()
            while todo:
                dm, line = todo.pop(0)
                if dm in done or is_runnable(dm) or len(done) >= 8 or not dm.startswith(f"{svc}/tests/"):
                    continue
                done.add(dm)
                # the module itself is read at import time (.mjs and .json are in no SCIP index)
                if add("file", dm, line, f"data-module:{dm}"):
                    runtime["data_module"] += 1
                try:
                    with open(os.path.join(root, dm), encoding="utf-8", errors="replace") as fh:
                        dsrc = fh.read()
                except OSError:
                    continue
                todo += [(x, line) for x, _ in runtime_reads.ts_local_imports(dsrc, dm, repo.files)]
                dsrc = runtime_reads.strip_js_comments(dsrc)  # prose in comments is not data
                for m in STR_RE["ts"].finditer(dsrc):
                    before = dsrc[max(0, m.start() - 12):m.start()]
                    if re.search(r"(from\s*|import\(\s*|require\(\s*|import\s+)$", before):
                        continue
                    lit = next((g for g in m.groups()[1:] if g is not None), None)
                    if not lit or "${" in lit or not PATHISH.match(lit.strip()):
                        continue
                    lit = lit.strip()
                    r = None
                    if svc and not lit.startswith((".", "/", "@")):
                        r = classify(os.path.normpath(f"{svc}/{lit}"), repo)
                    if not r:
                        r = resolve_literal(lit, dm, repo)
                    if not r or r[0].startswith("ignored:") or r[0] == "gap":
                        continue
                    for tgt in r[1]:
                        if tgt != dm and add(r[0], tgt, line, f"data-module:{dm}"):
                            runtime["data_module"] += 1
        for d in declared.get(t, ()):
            for rd in d["reads"]:
                r = rule_target(rd["path"], f"declared:{t}")
                if r and add(r[0], r[1][0], 0, "declared", own_dir_ok=True):
                    runtime["declared"] += 1
        if not seen and not is_reader:
            continue
        if is_reader and not any(k in ("file", "dir") for k, _ in seen):
            no_lit.append(t)
        for (kind, tgt), (line, via, pattern) in sorted(seen.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            out.append((t, kind, tgt, line))
            via_all[(t, kind, tgt)] = via
            if pattern:
                pat_all[(t, kind, tgt)] = pattern
    route_calls, http_info = http_edges(pp, repo, rules)
    return Result(out, readers, ignored, no_lit, via_all, runtime, rules, rule_hits, unresolved, pat_all,
                  route_calls, http_info)


def http_edges(pp, repo: Repo, rules: dict):
    """TEST_CALLS_ROUTE rows for every app of rules["http_apps"] (http_routes.py)."""
    rows, info = [], {}
    for app in rules.get("http_apps") or ():
        table = http_routes.RouteTable(pp, app["app"], app["var"])
        n_tests = 0
        for t in sorted(repo.files):
            if not (t.endswith(".py") and is_test_side(t) and any(t.startswith(c) for c in app["callers"])):
                continue
            calls = http_routes.test_calls(pp, t, table)
            n_tests += bool(calls)
            for r, line, method, tpl in calls:
                rows.append((t, r.file, line, method, tpl, r.template, r.endpoint))
        info[app["app"]] = {"routes": len(table.routes), "route_files": len({r.file for r in table.routes}),
                            "calling_tests": n_tests, "problems": table.problems}
    return rows, info

def select(edge_rows, changed, patterns=None):
    sel: dict = {}
    patterns = patterns or {}
    for t, kind, tgt, _line in edge_rows:
        for f in changed:
            if (kind == "file" and f == tgt) \
                    or (kind == "dir" and runtime_reads.pattern_matches(patterns.get((t, kind, tgt), ""), tgt, f)) \
                    or (kind == "gap" and (f == tgt or f.endswith("/" + tgt.lstrip("./")))):
                sel.setdefault(t, set()).add(f"{kind}:{tgt}")
    return sel


def main():
    args = sys.argv[1:]
    rules_path = None
    if "--rules" in args:
        i = args.index("--rules")
        rules_path = args[i + 1]
        del args[i:i + 2]
    if "--layout" in args:   # JSON of projects.Project.layout() (bin/projects.sh layout <project>)
        i = args.index("--layout")
        configure(json.loads(args[i + 1]))
        del args[i:i + 2]
    root, cmd = args[0], args[1]
    res = extract(root, rules=runtime_reads.load_rules(rules_path))
    if cmd == "edges":
        for r in res.edges:
            print("\t".join(map(str, r)) + "\t" + res.via.get((r[0], r[1], r[2]), "text")
                  + "\t" + res.pattern.get((r[0], r[1], r[2]), ""))
        kinds = Counter(r[1] for r in res.edges)
        print(f"# readers={res.readers} no_literal={len(res.no_literal)} {dict(kinds)} ignored={dict(res.ignored)} "
              f"runtime={dict(res.runtime)} unresolved={res.unresolved}", file=sys.stderr)
    elif cmd == "select":
        sel = select(res.edges, args[2:], res.pattern)
        for t in sorted(sel):
            print(t, "<-", ", ".join(sorted(sel[t])))
        print(f"# selected {len(sel)}", file=sys.stderr)
    elif cmd == "no-edge":
        for t in res.no_literal:
            print(t)
    elif cmd == "routes":
        for app in res.rules.get("http_apps") or ():
            for r in http_routes.RouteTable(runtime_reads.PyPaths(root, scan_repo(root).files), app["app"], app["var"]).routes:
                print(r.order, ",".join(sorted(r.methods)), r.template, r.file, r.endpoint, sep="\t")
        print(f"# {res.http_info}", file=sys.stderr)
    elif cmd == "calls":
        for row in res.route_calls:
            print("\t".join(map(str, row)))
    elif cmd == "rule-hits":
        for h in res.rule_hits:
            print("\t".join(map(str, h)))


if __name__ == "__main__":
    main()
