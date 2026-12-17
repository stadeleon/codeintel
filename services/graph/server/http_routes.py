#!/usr/bin/env python3
"""HTTP edges: a test calls a route -> the file that declares the route (2026-11-19).

A test that does `api.post(f"/api/orders/{oid}/items")` depends on the router declaring
`POST /orders/{order_id}/items` without referencing a single symbol of it, so neither SCIP
nor a text read shows the dependency. This module (static, nothing is executed):

1. builds the ROUTE TABLE of an app the way Starlette assembles it: the app module's
   `app.include_router(<module>.<router>, prefix=...)` in source order (conditional ones included),
   routes declared on the app itself (`@app.get(...)`), and in every included module
   `<router> = APIRouter(prefix=...)`, `@<router>.<method>(path)`, `<router>.api_route(...)`,
   `<router>.add_api_route(path, ..., methods=[...])` and nested `<router>.include_router(...)`.
   Paths and prefixes may be literals or module-level string constants (`@app.get(OPENAPI_URL)`).
2. finds URL TEMPLATES in test-side Python: every string literal or f-string that IS a path
   (no whitespace, starts with "/" after an optional scheme+host or a leading `{BASE}`), with a
   placeholder for every formatted value whose value is not a known string constant; the query
   string is cut. The HTTP method comes from the call it is passed to (`.get/.post/...`,
   `request("POST", url)`), else "*".
3. MATCHES exactly, as Starlette would: the template is matched against each route's compiled
   path (a `{param}` takes one segment, `{p:path}` the rest), a placeholder of the test matches a
   route parameter only, never a literal segment, and no prefix matching ("/api/orders" does
   not match "/api/orders/{id}"). The FIRST route in registration order whose path and method
   match wins; if none matches the method, the first path match (that request gets 405 from it);
   method "*" takes the first path match. A trailing-slash variant is tried only when nothing
   matches (redirect_slashes).

Edges: TEST_CALLS_ROUTE(test File -> router File, line, method, template, route, endpoint).
"""
from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
CALL_METHODS = HTTP_METHODS | {"websocket_connect", "stream", "request"}
PLACEHOLDER = "\x00"
_PARAM = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::([a-z]+))?\}")


@dataclass
class Route:
    order: int
    methods: frozenset      # upper-case; {"WS"} for websocket routes
    template: str           # full path with prefixes, FastAPI syntax
    regex: re.Pattern
    file: str               # repo path of the module that declares it
    endpoint: str
    line: int


def compile_template(template: str) -> re.Pattern:
    out, pos = [], 0
    for m in _PARAM.finditer(template):
        out.append(re.escape(template[pos:m.start()]))
        conv = m.group(2) or "str"
        if conv == "path":
            out.append(".*")
        elif conv in ("int",):
            out.append(f"(?:[0-9]+|{PLACEHOLDER})")
        elif conv == "float":
            out.append(f"(?:[0-9.]+|{PLACEHOLDER})")
        else:
            out.append("[^/]+")
        pos = m.end()
    out.append(re.escape(template[pos:]))
    return re.compile("^" + "".join(out) + "$")


def _str_consts(tree, base: dict | None = None) -> dict:
    """Module-level NAME = "literal" (and NAME = OTHER + "literal", f"{OTHER}/x"); `base` = names
    imported from other modules, resolved first."""
    env: dict = dict(base or {})
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            v = _const_str(node.value, env)
            if v is not None:
                env[node.targets[0].id] = v
    return env


def _const_str(node, env):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _const_str(node.left, env), _const_str(node.right, env)
        return a + b if a is not None and b is not None else None
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(str(v.value))
            elif isinstance(v, ast.FormattedValue):
                s = _const_str(v.value, env)
                if s is None:
                    return None
                parts.append(s)
        return "".join(parts)
    return None


def _kw(call: ast.Call, name: str):
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


def _dotted(node) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def imported_str_consts(pp, file: str, imports: dict, depth: int = 0) -> dict:
    """`from app.x import ACTION_ID` -> {"ACTION_ID": "..."} (string constants of the source module,
    themselves resolved through ITS imports, two levels)."""
    out = {}
    for alias, imp in imports.items():
        if imp[0] != "name":
            continue
        t = pp.tree(imp[1])
        if t is None:
            continue
        base = imported_str_consts(pp, imp[1], pp.imports(imp[1]), depth + 1) if depth < 2 else {}
        v = _str_consts(t, base).get(imp[2])
        if v is not None:
            out[alias] = v
    return out


class RouteTable:
    """Route table of one app module (e.g. api/app/main.py, variable `app`)."""

    def __init__(self, pp, app_file: str, app_var: str = "app"):
        self.pp = pp            # runtime_reads.PyPaths: module resolution and parsed trees
        self.routes: list[Route] = []
        self.problems: list[str] = []
        self._order = 0
        tree = pp.tree(app_file)
        if tree is None:
            self.problems.append(f"{app_file}: not parsed")
            return
        self._router(app_file, app_var, "", depth=0)

    def _add(self, methods, path, file, endpoint, line):
        self._order += 1
        self.routes.append(Route(self._order, frozenset(m.upper() for m in methods), path,
                                 compile_template(path), file, endpoint, line))

    def _router(self, file: str, var: str, prefix: str, depth: int):
        """Register the routes of router variable `var` declared in module `file`, in source order."""
        if depth > 4:
            self.problems.append(f"{file}:{var}: include depth > 4")
            return
        tree = self.pp.tree(file)
        if tree is None:
            self.problems.append(f"{file}: not parsed")
            return
        imports = self.pp.imports(file)
        consts = _str_consts(tree, imported_str_consts(self.pp, file, imports))
        own_prefix = ""
        stmts = sorted((n for n in ast.walk(tree) if isinstance(n, (ast.stmt,))), key=lambda n: (n.lineno, n.col_offset))
        for node in stmts:
            # var = APIRouter(prefix=...)
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == var for t in node.targets) \
                    and isinstance(node.value, ast.Call) and _dotted(node.value.func).endswith("APIRouter"):
                p = _kw(node.value, "prefix")
                own_prefix = (_const_str(p, consts) or "") if p is not None else ""
            # @var.get("/x") def f(): ...
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                            and _dotted(dec.func.value) == var):
                        continue
                    meth = dec.func.attr
                    path_node = dec.args[0] if dec.args else _kw(dec, "path")
                    path = _const_str(path_node, consts) if path_node is not None else None
                    if meth in HTTP_METHODS or meth in ("websocket", "api_route"):
                        if path is None:
                            self.problems.append(f"{file}:{dec.lineno}: route path not a constant")
                            continue
                        if meth == "websocket":
                            methods = ["WS"]
                        elif meth == "api_route":
                            ms = _kw(dec, "methods")
                            methods = [e.value for e in getattr(ms, "elts", []) if isinstance(e, ast.Constant)] or ["GET"]
                        else:
                            methods = [meth]
                        self._add(methods, prefix + own_prefix + path, file, node.name, dec.lineno)
            # var.add_api_route(path, endpoint, methods=[...]) / var.include_router(x, prefix=...)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) \
                    and isinstance(node.value.func, ast.Attribute) and _dotted(node.value.func.value) == var:
                call, attr = node.value, node.value.func.attr
                if attr == "add_api_route" and call.args:
                    path = _const_str(call.args[0], consts)
                    ms = _kw(call, "methods")
                    methods = [e.value for e in getattr(ms, "elts", []) if isinstance(e, ast.Constant)] or ["GET"]
                    ep = _dotted(call.args[1]) if len(call.args) > 1 else ""
                    if path is None:
                        self.problems.append(f"{file}:{call.lineno}: add_api_route path not a constant")
                    else:
                        self._add(methods, prefix + own_prefix + path, file, ep, call.lineno)
                elif attr == "include_router" and call.args:
                    target = call.args[0]
                    p = _kw(call, "prefix")
                    sub_prefix = (_const_str(p, consts) or "") if p is not None else ""
                    sub = self._resolve_router(file, target, imports)
                    if sub is None:
                        self.problems.append(f"{file}:{call.lineno}: include_router target not resolved")
                        continue
                    self._router(sub[0], sub[1], prefix + own_prefix + sub_prefix, depth + 1)

    def _resolve_router(self, file, node, imports):
        """`billing_router.router` / `acl.roles_router` / `router` (same module) / imported name."""
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            imp = imports.get(node.value.id)
            if imp and imp[0] == "mod":
                return (imp[1], node.attr)
            return None
        if isinstance(node, ast.Name):
            imp = imports.get(node.id)
            if imp and imp[0] == "name":
                return (imp[1], imp[2])
            return (file, node.id)
        return None

    def match(self, path: str, method: str):
        """-> Route or None, Starlette order (see module doc)."""
        method = method.upper()
        for candidate in (path, path[:-1] if path.endswith("/") and len(path) > 1 else path + "/"):
            hits = [r for r in self.routes if r.regex.match(candidate)]
            if not hits:
                continue
            if method in ("*", ""):
                return hits[0]
            full = [r for r in hits if method in r.methods or (method == "HEAD" and "GET" in r.methods)]
            return full[0] if full else hits[0]
        return None


# ---------------------------------------------------------------- URL templates in tests

_SCHEME_HOST = re.compile(r"^[a-z]+://[^/]+")


def _template(node, env) -> str | None:
    """A string node -> URL template with PLACEHOLDER for unknown formatted values, or None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        s = node.value
    elif isinstance(node, ast.JoinedStr):
        parts = []
        for i, v in enumerate(node.values):
            if isinstance(v, ast.Constant):
                parts.append(str(v.value))
            elif isinstance(v, ast.FormattedValue):
                known = _const_str(v.value, env)
                if known is not None:
                    parts.append(known)
                elif i == 0 and len(node.values) > 1 and isinstance(node.values[1], ast.Constant) \
                        and str(node.values[1].value).startswith("/"):
                    parts.append("")        # f"{BASE}/api/x": the base URL is not part of the path
                else:
                    parts.append(PLACEHOLDER)
        s = "".join(parts)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _template(node.left, env), _template(node.right, env)
        if a is None and b is not None and b.startswith("/"):
            return b                        # BASE_URL + "/api/x"
        return a + b if a is not None and b is not None else None
    elif isinstance(node, ast.Name) and node.id in env:
        s = env[node.id]
    else:
        return None
    s = _SCHEME_HOST.sub("", s)
    s = s.split("?", 1)[0].split("#", 1)[0]
    if not s.startswith("/") or len(s) < 2 or any(ch.isspace() for ch in s):
        return None
    if s.startswith("//") or not re.match(r"^/[A-Za-z0-9_\-{" + PLACEHOLDER + "]", s):
        return None
    return s


def _call_method(call: ast.Call, arg) -> str | None:
    if not isinstance(call.func, ast.Attribute):
        return None
    attr = call.func.attr
    if attr in HTTP_METHODS:
        return attr.upper()
    if attr == "websocket_connect":
        return "WS"
    if attr in ("request", "stream") and call.args and arg is not call.args[0]:
        m = call.args[0]
        if isinstance(m, ast.Constant) and isinstance(m.value, str) and m.value.lower() in HTTP_METHODS:
            return m.value.upper()
    return None


def test_calls(pp, file: str, table: RouteTable):
    """-> [(Route, line, method, template)] for URL templates in a test-side Python file that match a
    route of the table. One row per (route, method) - the first line where it occurs."""
    tree = pp.tree(file)
    if tree is None:
        return []
    env = _str_consts(tree)
    for node in ast.walk(tree):     # function-local NAME = "/api/..." too (flow-insensitive)
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            v = _const_str(node.value, env)
            if v is not None and node.targets[0].id not in env:
                env[node.targets[0].id] = v
    method_of: dict = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for a in list(node.args) + [k.value for k in node.keywords if k.arg in ("url", "path")]:
                m = _call_method(node, a)
                if m:
                    method_of[id(a)] = m
    seen: dict = {}
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                  and n.body and isinstance(n.body[0], ast.Expr)}
    inner = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    for node in ast.walk(tree):
        if id(node) in docstrings or id(node) in inner:
            continue
        if not isinstance(node, (ast.Constant, ast.JoinedStr, ast.Name, ast.BinOp)):
            continue
        if isinstance(node, (ast.Name, ast.BinOp)) and id(node) not in method_of:
            continue                    # names / concatenations count only where passed to a call
        tpl = _template(node, env)
        if tpl is None:
            continue
        method = method_of.get(id(node), "*")
        r = table.match(tpl, method)
        if r is None:
            continue
        key = (r.order, method)
        if key not in seen:
            seen[key] = (r, getattr(node, "lineno", 0), method, tpl.replace(PLACEHOLDER, "{}"))
    return list(seen.values())
