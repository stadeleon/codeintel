#!/usr/bin/env python3
"""Import SCIP indexes into a Kuzu graph database.

usage: scip2kuzu.py [--src <export dir>] [--cleanup-registry <json>] [--runtime-readers <json>] [--layout-file <json>] <db_file> <sha> <ref>
                    <service>=<path/to/index.scip> [...]

--src               the source export of <sha>: adds the "test reads a file/dir as text" edges
                    (testedges.py) and File rows for files outside the SCIP indexes
--cleanup-registry  api test cleanup registry (cleanup_registry.py); absent file = no edges, noted in Meta
--runtime-readers   declarative runtime readers (runtime_reads.py, ../runtime-readers.json); absent = AST
                    and data-module passes only, noted in Meta
--layout-file       the project test layout (projects.Project.layout(): services, ts_services, test_side);
                    absent = no test-side files, i.e. no test layer edges

The .scip files are the source of truth; this graph is a derived, disposable view.

Graph model (Kuzu):
  File(path PK = "<service>/<relpath>", service, relpath, language)
  Symbol(key PK, id = SCIP symbol string, name, kind, service, file, line, end_line,
         callable, external, display, signature, doc)
  Meta(key PK, value)                       -- sha, ref, built_at, tool versions
  DEFINES(File -> Symbol, line)             -- definition occurrence
  CONTAINS(Symbol -> Symbol)                -- innermost enclosing definition of a definition
  REFERENCES(Symbol -> Symbol, file, line, col, is_import)
      occurrence of the target inside the body of the source definition
      (innermost enclosing function/method/class, from SCIP enclosing ranges)
  FILE_REFERENCES(File -> Symbol, line, col, is_import)
      occurrence at module level (no enclosing definition)
  IMPLEMENTS(Symbol -> Symbol)              -- SCIP relationship is_implementation

Test-selection layer (not from SCIP; schema version GRAPH_SCHEMA):
  File.indexed                              -- false: the file is in the export but in no SCIP index
                                               (yaml/json/md targets, Go tests behind build tags)
  Dir(path PK)                              -- repo directory
  TEST_READS_FILE(File -> File, line, via)  -- a test-side file reads that file as text
  TEST_READS_DIR(File -> Dir, line, via, pattern)  -- ... reads/walks below that directory; pattern
                                               "glob:*.py|rglob:x" narrows it ("" = everything below)
  TEST_CALLS_ROUTE(File -> File, line, method, template, route, endpoint)  -- the test calls a route
      declared in that file over HTTP (http_routes.py; exact template match in Starlette order)
      via: text (literal / folded regex) | ast-path (runtime_reads AST evaluator) |
           data-module:<file> | rule:<kind> | declared (runtime-readers.json)
  ReadGap(key PK, test, literal, line)      -- a path-like literal in a reader that resolves to nothing
  CleanupMode(name PK, description)         -- cleanup registry (cleanup_registry.py)
  CleanupTable(name PK, mode, reason, triggers)
  ConnSite(qualname PK, module, opens, resolved, tests) -[SITE_IS]-> Symbol
  TEST_CLEANUP(File -> CleanupMode, test_id, reason, tables)        -- registry `tests` entries
  TEST_DEPENDS_ON_CONNECTION(File -> Symbol, depth, via, site, opens, mode)
      the test reaches an own-connection site symbol through REFERENCES (reverse walk over
      non-test code, <= CONN_MAX_DEPTH hops; depth 1 = the test references it directly)
  RegistryGap(key PK, kind, ref, file, detail)   -- registry qualnames not resolved to a Symbol

SCIP has no "call" role: REFERENCES to a callable is a call *or* any other use
(passing it as a value, inspect.signature(f), ...). Import occurrences are flagged
is_import and excluded from "who calls" by default.
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import tempfile
import time
from bisect import insort
from collections import Counter
from datetime import datetime, timezone

import kuzu

import cleanup_registry
import runtime_reads
import scip_pb2  # generated at image build from scip.proto (scip-code/scip v0.10.0)
import testedges

GRAPH_SCHEMA = "5"  # bump when the graph model changes: reindex.sh rebuilds graphs of older schemas

ROLE_DEFINITION = 0x1
ROLE_IMPORT = 0x2

KIND_NAMES = {v.number: v.name for v in scip_pb2.SymbolInformation.Kind.DESCRIPTOR.values}


def occ_range(o) -> tuple[int, int, int, int] | None:
    """(start_line, start_char, end_line, end_char) from typed or legacy encoding."""
    which = o.WhichOneof("typed_range")
    if which == "single_line_range":
        r = o.single_line_range
        return (r.line, r.start_character, r.line, r.end_character)
    if which == "multi_line_range":
        r = o.multi_line_range
        return (r.start_line, r.start_character, r.end_line, r.end_character)
    r = list(o.range)
    if len(r) == 3:
        return (r[0], r[1], r[0], r[2])
    if len(r) == 4:
        return (r[0], r[1], r[2], r[3])
    return None


def occ_enclosing(o) -> tuple[int, int, int, int] | None:
    which = o.WhichOneof("typed_enclosing_range")
    if which == "single_line_enclosing_range":
        r = o.single_line_enclosing_range
        return (r.line, r.start_character, r.line, r.end_character)
    if which == "multi_line_enclosing_range":
        r = o.multi_line_enclosing_range
        return (r.start_line, r.start_character, r.end_line, r.end_character)
    r = list(o.enclosing_range)
    if len(r) == 3:
        return (r[0], r[1], r[0], r[2])
    if len(r) == 4:
        return (r[0], r[1], r[2], r[3])
    return None


# SCIP symbol: "<scheme> <manager> <package> <version> <descriptors>"; descriptors use
# backtick-escaped names and suffixes: "/" namespace, "#" type, "." term, "()." method,
# "[..]" type parameter, "(..)" parameter, ":" meta, "!" macro.
_DESC_RE = re.compile(r"(`(?:[^`]|``)+`|[^/#.():!\[\]`]+)(\(\w*\)\.|[/#.:!]|\[|\()?")


def descriptors(symbol: str) -> str:
    parts = symbol.split(" ", 4)
    return parts[4] if len(parts) == 5 else symbol


def name_and_kind(symbol: str, info_kind: int) -> tuple[str, str, bool]:
    d = descriptors(symbol)
    callable_ = d.endswith(").")
    toks = [(m.group(1).strip("`").replace("``", "`"), m.group(2) or "") for m in _DESC_RE.finditer(d)]
    toks = [t for t in toks if t[0]]
    name = toks[-1][0] if toks else d
    if info_kind:
        kind = KIND_NAMES.get(info_kind, str(info_kind))
    elif callable_:
        parent_suffix = toks[-2][1] if len(toks) >= 2 else ""
        kind = "Method" if parent_suffix == "#" else "Function"
    elif d.endswith("#"):
        kind = "Type"
    elif d.endswith("/"):
        kind = "Namespace"
    elif d.endswith(")"):
        kind = "Parameter"
    else:
        kind = "Term"
    if info_kind and KIND_NAMES.get(info_kind) in ("Function", "Method", "Constructor", "StaticMethod",
                                                     "AbstractMethod", "Macro", "Getter", "Setter"):
        callable_ = True
    return name, kind, callable_


def _csv(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return v


def one_line(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s[:n]


_SYMBOL_COLS = {"defines": (1,), "contains": (0, 1), "references": (0, 1), "file_references": (1,),
                "implements": (0, 1)}


class Writer:
    def __init__(self, tmpdir: str):
        self.tmp = tmpdir
        self.files: dict[str, tuple] = {}
        self.symbols: dict[str, list] = {}
        self.keys: dict[str, int] = {}
        self.handles = {}
        self.writers = {}
        for t in ("defines", "contains", "references", "file_references", "implements"):
            f = open(os.path.join(tmpdir, f"{t}.csv"), "w", newline="", encoding="utf-8")
            self.handles[t] = f
            self.writers[t] = csv.writer(f, quoting=csv.QUOTE_MINIMAL)
        self.counts = {k: 0 for k in self.handles}
        # reverse adjacency for the cleanup-registry walk (test -> ... -> own-connection site)
        self.rev: dict[int, list] = {}
        self.rev_file: dict[int, list] = {}

    @property
    def key_names(self) -> list[str]:
        names = [""] * len(self.keys)
        for sid, k in self.keys.items():
            names[k] = self.symbols[sid][1]
        return names

    def row(self, table: str, *values):
        # Symbol ids (SCIP strings, may contain quotes) are replaced by integer keys in edge files.
        values = list(values)
        for i in _SYMBOL_COLS[table]:
            values[i] = self.keys[values[i]]
        self.writers[table].writerow([_csv(v) for v in values])
        self.counts[table] += 1
        if table == "references":
            self.rev.setdefault(values[1], []).append((values[0], values[2]))
        elif table == "file_references":
            self.rev_file.setdefault(values[1], []).append(values[0])

    def symbol(self, sid: str, service: str, info_kind: int = 0, **kw) -> None:
        s = self.symbols.get(sid)
        if s is None:
            name, kind, callable_ = name_and_kind(sid, info_kind)
            # id, name, kind, service, file, line, end_line, callable, external, display, signature, doc
            s = [sid, name, kind, service, "", -1, -1, callable_, True, "", "", ""]
            self.symbols[sid] = s
            self.keys[sid] = len(self.keys)
        elif info_kind and s[2] in ("Term", "Function", "Method", "Type"):
            name, kind, callable_ = name_and_kind(sid, info_kind)
            s[2], s[7] = kind, s[7] or callable_
        for k, v in kw.items():
            idx = {"file": 4, "line": 5, "end_line": 6, "external": 8, "display": 9, "signature": 10, "doc": 11}[k]
            if v not in (None, "", -1):
                s[idx] = v

    def close(self):
        for f in self.handles.values():
            f.close()
        with open(os.path.join(self.tmp, "files.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            for row in self.files.values():
                w.writerow([_csv(v) for v in row])
        with open(os.path.join(self.tmp, "symbols.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            for sid, row in self.symbols.items():
                w.writerow([self.keys[sid]] + [_csv(v) for v in row])


def import_index(w: Writer, service: str, path: str) -> dict:
    t0 = time.time()
    ix = scip_pb2.Index()
    with open(path, "rb") as fh:
        ix.ParseFromString(fh.read())
    tool = f"{ix.metadata.tool_info.name} {ix.metadata.tool_info.version}"
    infos: dict[str, scip_pb2.SymbolInformation] = {}
    for d in ix.documents:
        for si in d.symbols:
            infos[si.symbol] = si
    for si in ix.external_symbols:
        infos.setdefault(si.symbol, si)

    def ensure(sid: str):
        si = infos.get(sid)
        w.symbol(sid, service, si.kind if si else 0,
                 display=one_line(si.display_name, 200) if si else "",
                 signature=one_line(si.signature_documentation.text, 300) if si and si.HasField("signature_documentation") else "",
                 doc=one_line("\n".join(si.documentation), 400) if si else "")

    n_occ = 0
    for d in ix.documents:
        fpath = f"{service}/{d.relative_path}"
        w.files[fpath] = (fpath, service, d.relative_path, d.language, True)
        defs = []   # (start, end, symbol) for definitions that have a scope
        refs = []   # (pos, symbol, line, col, roles)
        callable_defs_without_scope = []
        for o in d.occurrences:
            n_occ += 1
            sym = o.symbol
            if not sym or sym.startswith("local "):
                continue
            r = occ_range(o)
            if r is None:
                continue
            if o.symbol_roles & ROLE_DEFINITION:
                ensure(sym)
                enc = occ_enclosing(o)
                end_line = enc[2] if enc else -1
                w.symbol(sym, service, file=fpath, line=r[0] + 1, end_line=(end_line + 1) if enc else -1, external=False)
                w.row("defines", fpath, sym, r[0] + 1)
                if enc:
                    defs.append(((enc[0], enc[1]), (enc[2], enc[3]), sym))
                elif w.symbols[sym][7]:
                    callable_defs_without_scope.append((r[0], r[1], sym))
            else:
                ensure(sym)
                refs.append(((r[0], r[1]), sym, r[0] + 1, r[1] + 1, o.symbol_roles))
        # Indexers that emit no enclosing range (scip-go 0.2.9): a callable's scope is
        # approximated as "from its definition to the next callable definition" in the file.
        if callable_defs_without_scope:
            callable_defs_without_scope.sort()
            for i, (ln, ch, sym) in enumerate(callable_defs_without_scope):
                nxt = callable_defs_without_scope[i + 1][0] - 1 if i + 1 < len(callable_defs_without_scope) else 10**9
                defs.append(((ln, 0), (max(nxt, ln), 10**9), sym))
                w.symbols[sym][6] = (nxt + 1) if nxt < 10**9 else -1
        for si in d.symbols:
            for rel in si.relationships:
                if rel.is_implementation and rel.symbol and not rel.symbol.startswith("local "):
                    ensure(si.symbol)
                    ensure(rel.symbol)
                    w.row("implements", si.symbol, rel.symbol)
        # Sweep: events sorted by position; a stack of open definition scopes.
        defs.sort(key=lambda x: (x[0], (-x[1][0], -x[1][1])))
        # nesting of definitions -> CONTAINS
        stack: list = []
        for start, end, sym in defs:
            while stack and stack[-1][1] < start:
                stack.pop()
            if stack and stack[-1][2] != sym:
                w.row("contains", stack[-1][2], sym)
            stack.append((start, end, sym))
        refs.sort(key=lambda x: x[0])
        stack = []
        di = 0
        for pos, sym, line, col, roles in refs:
            while di < len(defs) and defs[di][0] <= pos:
                while stack and stack[-1][1] < defs[di][0]:
                    stack.pop()
                stack.append(defs[di])
                di += 1
            while stack and stack[-1][1] < pos:
                stack.pop()
            is_import = bool(roles & ROLE_IMPORT)
            if stack:
                src = stack[-1][2]
                if src != sym:
                    w.row("references", src, sym, fpath, line, col, is_import)
            else:
                w.row("file_references", fpath, sym, line, col, is_import)
    del ix
    return {"service": service, "tool": tool, "documents": len(w.files), "occurrences": n_occ,
            "seconds": round(time.time() - t0, 1)}


SCHEMA = [
    "CREATE NODE TABLE File(path STRING, service STRING, relpath STRING, language STRING, indexed BOOLEAN,"
    " PRIMARY KEY(path))",
    "CREATE NODE TABLE Symbol(key INT64, id STRING, name STRING, kind STRING, service STRING, file STRING, line INT64,"
    " end_line INT64, callable BOOLEAN, external BOOLEAN, display STRING, signature STRING, doc STRING, PRIMARY KEY(key))",
    "CREATE NODE TABLE Meta(key STRING, value STRING, PRIMARY KEY(key))",
    "CREATE REL TABLE DEFINES(FROM File TO Symbol, line INT64)",
    "CREATE REL TABLE CONTAINS(FROM Symbol TO Symbol)",
    "CREATE REL TABLE REFERENCES(FROM Symbol TO Symbol, file STRING, line INT64, col INT64, is_import BOOLEAN)",
    "CREATE REL TABLE FILE_REFERENCES(FROM File TO Symbol, line INT64, col INT64, is_import BOOLEAN)",
    "CREATE REL TABLE IMPLEMENTS(FROM Symbol TO Symbol)",
    "CREATE NODE TABLE Dir(path STRING, PRIMARY KEY(path))",
    "CREATE NODE TABLE ReadGap(key INT64, test STRING, literal STRING, line INT64, PRIMARY KEY(key))",
    "CREATE NODE TABLE CleanupMode(name STRING, description STRING, PRIMARY KEY(name))",
    "CREATE NODE TABLE CleanupTable(name STRING, mode STRING, reason STRING, triggers STRING, PRIMARY KEY(name))",
    "CREATE NODE TABLE ConnSite(qualname STRING, module STRING, opens STRING, resolved BOOLEAN, tests INT64,"
    " PRIMARY KEY(qualname))",
    "CREATE NODE TABLE RegistryGap(key INT64, kind STRING, ref STRING, file STRING, detail STRING, PRIMARY KEY(key))",
    "CREATE REL TABLE TEST_READS_FILE(FROM File TO File, line INT64, via STRING)",
    "CREATE REL TABLE TEST_READS_DIR(FROM File TO Dir, line INT64, via STRING, pattern STRING)",
    "CREATE REL TABLE TEST_CALLS_ROUTE(FROM File TO File, line INT64, method STRING, template STRING, route STRING,"
    " endpoint STRING)",
    "CREATE REL TABLE TEST_CLEANUP(FROM File TO CleanupMode, test_id STRING, reason STRING, tables STRING)",
    "CREATE REL TABLE SITE_IS(FROM ConnSite TO Symbol)",
    "CREATE REL TABLE TEST_DEPENDS_ON_CONNECTION(FROM File TO Symbol, depth INT64, via STRING, site STRING,"
    " opens STRING, mode STRING)",
]

CONN_MAX_DEPTH = 6  # REFERENCES hops from a test to an own-connection site through non-test code


def _ensure_file(w: Writer, path: str) -> None:
    if path not in w.files:
        svc = testedges.service_of(path)
        rel = path[len(svc) + 1:] if svc else path
        w.files[path] = (path, svc, rel, "", False)


def _resolve_qualname(w: Writer, qualname: str, module: str, by_file_name: dict) -> tuple[list, str]:
    """-> (symbol ids, file of the module if it exists)"""
    mod_file = ""
    for f, parts in cleanup_registry.symbol_candidates(qualname, module):
        if f in w.files and not mod_file:
            mod_file = f
        sids = [s for s in by_file_name.get((f, parts[-1]), [])
                if all(f"{p}#" in s or f"{p}()" in s or f"/{p}" in s or f"`{p}`" in s for p in parts)]
        if sids:
            return sids, f
    return [], mod_file


def _reach_tests(w: Writer, start_key: int, max_depth: int) -> dict[str, tuple[int, str]]:
    """Reverse BFS over REFERENCES/FILE_REFERENCES from a symbol: {test file: (depth, via chain)}.
    Walks only through non-test code; depth 1 = the test references the site symbol itself."""
    names = w.key_names
    out: dict[str, tuple[int, str]] = {}
    seen = {start_key}
    frontier = [(start_key, names[start_key])]
    for depth in range(1, max_depth + 1):
        nxt = []
        for k, chain in frontier:
            for f in w.rev_file.get(k, ()):
                if testedges.is_test_side(f) and f not in out:
                    out[f] = (depth, chain)
            for src, f in w.rev.get(k, ()):
                if testedges.is_test_side(f):
                    if f not in out:
                        out[f] = (depth, chain)
                elif src not in seen:
                    seen.add(src)
                    nxt.append((src, f"{names[src]} -> {chain}"))
        if not nxt:
            break
        frontier = nxt
    return out


def test_layer(w: Writer, tmp: str, src: str | None, registry: str | None, rules_path: str | None = None) -> dict:
    """Write CSVs of the test-selection layer; returns counts + notes for Meta."""
    t: dict = {"dirs": set(), "reads_file": [], "reads_dir": [], "gaps": [], "modes": [], "tables": [],
               "sites": [], "site_is": [], "cleanup": [], "conn": [], "reg_gaps": []}
    info: dict = {}
    if src:
        rules = runtime_reads.load_rules(rules_path)
        res = testedges.extract(src, rules=rules)
        by_via: Counter = Counter()
        for test, kind, target, line in res.edges:
            _ensure_file(w, test)
            via = res.via.get((test, kind, target), "text")
            if kind in ("file", "dir"):
                by_via[via.split(":", 1)[0] if not via.startswith("rule:") else via] += 1
            if kind == "file":
                _ensure_file(w, target)
                t["reads_file"].append((test, target, line, via))
            elif kind == "dir":
                t["dirs"].add(target)
                t["reads_dir"].append((test, target, line, via, res.pattern.get((test, kind, target), "")))
            else:
                t["gaps"].append((len(t["gaps"]), test, target, line))
        info["text_readers"] = str(res.readers)
        info["text_readers_without_edge"] = str(len(res.no_literal))
        info["text_ignored"] = " ".join(f"{k}={v}" for k, v in sorted(res.ignored.items()))
        info["text_edges_by_via"] = " ".join(f"{k}={v}" for k, v in sorted(by_via.items()))
        info["runtime_readers"] = (
            f"{rules['path'] or 'absent'}: sha256={rules['sha256'][:12] or '-'} kinds={','.join(sorted(rules['kinds'])) or '-'} "
            f"declared_tests={len(rules['tests'])} rule_hits={len(res.rule_hits)} "
            f"rule_hit_tests={len({h[0] for h in res.rule_hits})} unresolved={len(res.unresolved)}")
        info["runtime_passes"] = " ".join(f"{k}={v}" for k, v in sorted(res.runtime.items()))
        t["calls"] = []
        for test, rfile, line, method, tpl, route, endpoint in res.route_calls:
            _ensure_file(w, test)
            _ensure_file(w, rfile)
            t["calls"].append((test, rfile, line, method, tpl, route, endpoint))
        info["http_routes"] = "; ".join(
            f"{app}: routes={v['routes']} route_files={v['route_files']} calling_tests={v['calling_tests']} "
            f"edges={len(res.route_calls)} problems={len(v['problems'])}" + (f" ({', '.join(v['problems'][:5])})" if v["problems"] else "")
            for app, v in res.http_info.items()) or "absent: no http_apps in runtime-readers"
        if res.unresolved:
            info["runtime_readers_unresolved"] = "; ".join(f"{a} {b}" for a, b, _ in res.unresolved)
    else:
        info["text_edges"] = "absent: no --src"
    if registry and os.path.exists(registry):
        reg = cleanup_registry.load(registry)
        by_file_name: dict = {}
        for sid, row in w.symbols.items():
            if not row[8] and row[2] != "Parameter" and row[3] == "api":
                by_file_name.setdefault((row[4], row[1]), []).append(sid)
        test_mode = {}
        modes = dict(reg.modes)
        for e in reg.tests:
            _ensure_file(w, e.test_file)
            modes.setdefault(e.mode, "")
            test_mode.setdefault(e.test_file, e.mode)
            reason = f"{e.reason_symbol}" if e.reason_symbol else e.reason_module
            t["cleanup"].append((e.test_file, e.mode, e.test, reason, ",".join(e.tables)))
            if e.reason_symbol:
                sids, _ = _resolve_qualname(w, e.reason_symbol, e.reason_module, by_file_name)
                for sid in sids:
                    t["conn"].append((e.test_file, sid, 0, "registry tests[] reason", e.reason_symbol, "", e.mode))
                if not sids:
                    t["reg_gaps"].append((len(t["reg_gaps"]), "test-reason", e.reason_symbol, e.test_file, e.test))
        if reg.default_mode:
            modes.setdefault(reg.default_mode, "")
        t["modes"] = [(m, str(d)) for m, d in sorted(modes.items())]
        for name, v in sorted(reg.tables.items()):
            t["tables"].append((name, str(v.get("mode") or ""), str(v.get("reason") or ""),
                                ",".join(map(str, v.get("triggers") or []))))
        n_res, n_edges = 0, 0
        for s in reg.sites:
            sids, mod_file = _resolve_qualname(w, s.symbol, s.module, by_file_name)
            reached: dict = {}
            for sid in sids:
                t["site_is"].append((s.symbol, sid))
                for f, (depth, via) in _reach_tests(w, w.keys[sid], CONN_MAX_DEPTH).items():
                    if f not in reached or depth < reached[f][0]:
                        reached[f] = (depth, via, sid)
            for f, (depth, via, sid) in sorted(reached.items()):
                t["conn"].append((f, sid, depth, via, s.symbol, s.opens, test_mode.get(f, reg.default_mode)))
            n_edges += len(reached)
            if sids:
                n_res += 1
            else:
                t["reg_gaps"].append((len(t["reg_gaps"]), "site", s.symbol, mod_file, s.opens))
            t["sites"].append((s.symbol, s.module, s.opens, bool(sids), len(reached)))
        info["cleanup_registry"] = (f"{registry}: version={reg.version} default_mode={reg.default_mode} "
                                    f"sites={len(reg.sites)} sites_resolved={n_res} tests_listed={len(reg.tests)} "
                                    f"tables={len(reg.tables)} max_depth={CONN_MAX_DEPTH}")
    else:
        info["cleanup_registry"] = f"absent: {registry or 'no --cleanup-registry'}"

    def dump(name, rows):
        with open(os.path.join(tmp, f"{name}.csv"), "w", newline="", encoding="utf-8") as f:
            wr = csv.writer(f)
            for r in rows:
                wr.writerow([_csv(v) for v in r])
        return len(rows)
    counts = {
        "test_reads_file": dump("t_reads_file", t["reads_file"]),
        "test_reads_dir": dump("t_reads_dir", t["reads_dir"]),
        "test_calls_route": dump("t_calls", t.get("calls", [])),
        "read_gaps": dump("t_gaps", t["gaps"]),
        "test_cleanup": dump("t_cleanup", t["cleanup"]),
        "conn_sites": dump("t_sites", t["sites"]),
        "test_depends_on_connection": dump("t_conn", [(a, w.keys[b], *rest) for a, b, *rest in t["conn"]]),
        "registry_gaps": dump("t_reg_gaps", t["reg_gaps"]),
    }
    dump("t_site_is", [(q, w.keys[s]) for q, s in t["site_is"]])
    dump("t_dirs", [(d,) for d in sorted(t["dirs"])])
    dump("t_modes", t["modes"])
    dump("t_tables", t["tables"])
    return {"counts": counts, "info": info}


def main(argv: list[str]) -> int:
    if len(argv) < 5:
        print(__doc__, file=sys.stderr)
        return 2
    argv = list(argv)
    opts_kv = {}
    for flag in ("--src", "--cleanup-registry", "--runtime-readers", "--layout-file"):
        if flag in argv:
            i = argv.index(flag)
            opts_kv[flag] = argv[i + 1]
            del argv[i:i + 2]
    if len(argv) < 5:
        print(__doc__, file=sys.stderr)
        return 2
    if "--layout-file" in opts_kv:   # the project test layout (bin/projects.sh layout <project>), a JSON file
        with open(opts_kv["--layout-file"], encoding="utf-8") as fh:
            testedges.configure(json.load(fh))
    db_file, sha, ref = argv[1], argv[2], argv[3]
    pairs = [a.split("=", 1) for a in argv[4:]]
    if os.path.exists(db_file):
        print(f"refusing to overwrite existing {db_file}", file=sys.stderr)
        return 2
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="scip2kuzu_") as tmp:
        w = Writer(tmp)
        stats = []
        for service, path in pairs:
            before = len(w.files)
            st = import_index(w, service, path)
            st["documents"] = len(w.files) - before
            stats.append(st)
            print(f"scip2kuzu: {st}", file=sys.stderr)
        layer = test_layer(w, tmp, opts_kv.get("--src"), opts_kv.get("--cleanup-registry"), opts_kv.get("--runtime-readers"))
        print(f"scip2kuzu: test layer {layer}", file=sys.stderr)
        w.close()
        db = kuzu.Database(db_file, buffer_pool_size=512 * 1024**2, max_num_threads=2)
        con = kuzu.Connection(db)
        for q in SCHEMA:
            con.execute(q)
        opts = "(HEADER=false, PARALLEL=false, QUOTE='\"', ESCAPE='\"')"
        con.execute(f"COPY File FROM '{tmp}/files.csv' {opts}")
        con.execute(f"COPY Symbol FROM '{tmp}/symbols.csv' {opts}")
        for table, fname in (("DEFINES", "defines"), ("CONTAINS", "contains"), ("REFERENCES", "references"),
                             ("FILE_REFERENCES", "file_references"), ("IMPLEMENTS", "implements")):
            if w.counts[fname]:
                con.execute(f"COPY {table} FROM '{tmp}/{fname}.csv' {opts}")
        for table, fname, key in (("Dir", "t_dirs", None), ("CleanupMode", "t_modes", None),
                                  ("CleanupTable", "t_tables", None), ("ConnSite", "t_sites", None),
                                  ("SITE_IS", "t_site_is", None),
                                  ("ReadGap", "t_gaps", "read_gaps"), ("RegistryGap", "t_reg_gaps", "registry_gaps"),
                                  ("TEST_READS_FILE", "t_reads_file", "test_reads_file"),
                                  ("TEST_READS_DIR", "t_reads_dir", "test_reads_dir"),
                                  ("TEST_CALLS_ROUTE", "t_calls", "test_calls_route"),
                                  ("TEST_CLEANUP", "t_cleanup", "test_cleanup"),
                                  ("TEST_DEPENDS_ON_CONNECTION", "t_conn", "test_depends_on_connection")):
            if os.path.getsize(f"{tmp}/{fname}.csv"):
                con.execute(f"COPY {table} FROM '{tmp}/{fname}.csv' {opts}")
        meta = {
            "sha": sha, "ref": ref,
            "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "indexers": "; ".join(f"{s['service']}: {s['tool']}" for s in stats),
            "importer": "scip2kuzu (codeintel overlay); kuzu " + kuzu.__version__,
            "counts": f"files={len(w.files)} symbols={len(w.symbols)} " + " ".join(f"{k}={v}" for k, v in w.counts.items()),
            "graph_schema": GRAPH_SCHEMA,
            "test_edges": " ".join(f"{k}={v}" for k, v in layer["counts"].items()),
            **layer["info"],
        }
        for k, v in meta.items():
            con.execute("CREATE (:Meta {key: $k, value: $v})", {"k": k, "v": v})
        con.close()
        db.close()
    print(f"scip2kuzu: done in {time.time() - t0:.1f}s; {meta['counts']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
