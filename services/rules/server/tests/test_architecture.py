"""Architecture test of the rules service itself (DESIGN 8.4, PLAN Task 2).

The service follows the hexagonal profile it checks in other projects, so its own boundaries are enforced the same
way Sample enforces its own: a *closed world* checked on the AST.

Layers (path under ``server/``, ``tests/`` is outside the world):

    domain/            pure Python: stdlib + domain only; no time, randomness, sqlite3, urllib, subprocess,
                       os.environ, open()
    ports/             domain + ports + a small stdlib set (typing, abc, dataclasses, enum, datetime, ...)
    application/       domain + ports + application; never ``adapters``
    adapters/driving/  never ``adapters.driven``
    adapters/driven/   never ``adapters.driving``; never ``application`` (hexagonal table of the catalogue)
    main.py            composition root; the only file that may import both adapter sides
    __init__.py        only at server/ and adapters/ (namespace files): must carry no imports

Red cases (TEST rule: every gate has a red case): every rule below has at least one intentionally broken fixture in
``tests/fixtures/arch``.  The fixtures are read as text, never imported.  ``test_every_rule_has_a_red_fixture``
fails when a rule loses its fixture.
"""
from __future__ import annotations

import ast
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "arch"
# RULES_SERVER_DIR lets a reviewer point the real-tree test at another checkout.
SERVER_DIR = Path(os.environ.get("RULES_SERVER_DIR", HERE.parent)).resolve()

STDLIB = set(sys.stdlib_module_names)
LAYERS = ("domain", "ports", "application", "adapters/driving", "adapters/driven")
PORTS_STDLIB = {"typing", "abc", "dataclasses", "enum", "datetime", "collections", "__future__"}
DOMAIN_FORBIDDEN_MODULES = {"time", "random", "sqlite3", "urllib", "subprocess", "socket", "http", "shutil",
                            "tempfile"}

RULES = {
    "unknown-file": "every .py under server/ belongs to exactly one layer or is main.py",
    "namespace-not-empty": "__init__.py at server/ and adapters/ carry no imports",
    "domain-third-party-import": "domain imports only stdlib and domain",
    "domain-forbidden-module": "domain does not import time, random, sqlite3, urllib, subprocess, ...",
    "domain-forbidden-call": "domain does not call datetime.now/utcnow/today, open(), os.environ/getenv",
    "ports-import": "ports import only domain, ports and a small stdlib set",
    "application-imports-adapters": "application never imports adapters",
    "driving-imports-driven": "adapters/driving never imports adapters/driven",
    "driven-imports-driving": "adapters/driven never imports adapters/driving",
    "driven-imports-application": "adapters/driven never imports application",
    "layer-imports-main": "nothing but main.py imports main",
}

# fixture file -> (path it pretends to live at, relative to server/, rule it must trigger)
RED = {
    "bad_unknown_file.py": ("helpers/stray.py", "unknown-file"),
    "bad_namespace_not_empty.py": ("adapters/__init__.py", "namespace-not-empty"),
    "bad_domain_third_party.py": ("domain/x.py", "domain-third-party-import"),
    "bad_domain_imports_ports.py": ("domain/x.py", "domain-third-party-import"),
    "bad_domain_imports_application.py": ("domain/x.py", "domain-third-party-import"),
    "bad_domain_time.py": ("domain/x.py", "domain-forbidden-module"),
    "bad_domain_time_from.py": ("domain/x.py", "domain-forbidden-module"),
    "bad_domain_random.py": ("domain/x.py", "domain-forbidden-module"),
    "bad_domain_sqlite.py": ("domain/x.py", "domain-forbidden-module"),
    "bad_domain_urllib.py": ("domain/x.py", "domain-forbidden-module"),
    "bad_domain_subprocess.py": ("domain/x.py", "domain-forbidden-module"),
    "bad_domain_datetime_now.py": ("domain/x.py", "domain-forbidden-call"),
    "bad_domain_datetime_utcnow.py": ("domain/x.py", "domain-forbidden-call"),
    "bad_domain_date_today.py": ("domain/x.py", "domain-forbidden-call"),
    "bad_domain_open.py": ("domain/x.py", "domain-forbidden-call"),
    "bad_domain_os_environ.py": ("domain/x.py", "domain-forbidden-call"),
    "bad_domain_os_getenv.py": ("domain/x.py", "domain-forbidden-call"),
    "bad_ports_third_party.py": ("ports/x.py", "ports-import"),
    "bad_ports_imports_application.py": ("ports/x.py", "ports-import"),
    "bad_ports_imports_adapters.py": ("ports/x.py", "ports-import"),
    "bad_ports_stdlib_io.py": ("ports/x.py", "ports-import"),
    "bad_application_imports_driven.py": ("application/x.py", "application-imports-adapters"),
    "bad_application_imports_driving.py": ("application/x.py", "application-imports-adapters"),
    "bad_application_imports_adapters_relative.py": ("application/x.py", "application-imports-adapters"),
    "bad_driving_imports_driven.py": ("adapters/driving/x.py", "driving-imports-driven"),
    "bad_driving_imports_driven_relative.py": ("adapters/driving/x.py", "driving-imports-driven"),
    "bad_driven_imports_driving.py": ("adapters/driven/x.py", "driven-imports-driving"),
    "bad_driven_imports_application.py": ("adapters/driven/x.py", "driven-imports-application"),
    "bad_layer_imports_main.py": ("domain/x.py", "layer-imports-main"),
}

CLEAN = {
    "clean_domain.py": "domain/x.py",
    "clean_ports.py": "ports/x.py",
    "clean_application.py": "application/x.py",
    "clean_driving.py": "adapters/driving/x.py",
    "clean_driven.py": "adapters/driven/x.py",
    "clean_main.py": "main.py",
}


# ---------------------------------------------------------------- the checker (AST, no imports of server code)

def layer_of(rel: str) -> str | None:
    """Layer of a path relative to server/, or None when it belongs to no layer."""
    parts = rel.split("/")
    if rel == "main.py":
        return "main"
    if rel in ("__init__.py", "adapters/__init__.py"):
        return "namespace"
    for layer in LAYERS:
        prefix = layer + "/"
        if rel.startswith(prefix) and rel.endswith(".py"):
            return layer
    return None


def _package_parts(rel: str) -> list[str]:
    return rel.split("/")[:-1]


def imported_modules(rel: str, tree: ast.AST) -> list[str]:
    """Absolute dotted names imported by the module (relative imports are resolved against ``rel``)."""
    out: list[str] = []
    pkg = _package_parts(rel)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[: len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                name = ".".join(base + ([node.module] if node.module else []))
                if not node.module:
                    out.extend(f"{name}.{a.name}" if name else a.name for a in node.names)
                    continue
            else:
                name = node.module or ""
            out.append(name)
    return out


def _top(name: str) -> str:
    return name.split(".")[0]


def _is_adapters(name: str, side: str | None = None) -> bool:
    parts = name.split(".")
    if parts[0] != "adapters":
        return False
    return side is None or (len(parts) > 1 and parts[1] == side)


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _forbidden_calls(tree: ast.AST) -> list[str]:
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name == "open":
                bad.append("open()")
            elif name.rsplit(".", 1)[-1] in ("now", "utcnow", "today") and _dotted(node.func).split(".")[0] in (
                    "datetime", "date"):
                bad.append(name + "()")
            elif name in ("os.getenv", "os.putenv"):
                bad.append(name + "()")
        elif isinstance(node, ast.Attribute) and _dotted(node) == "os.environ":
            bad.append("os.environ")
    return bad


def check_source(rel: str, source: str) -> list[tuple[str, str, str]]:
    """Violations ``(rule, rel, detail)`` of one file."""
    layer = layer_of(rel)
    if layer is None:
        return [("unknown-file", rel, "belongs to no layer")]
    tree = ast.parse(source, filename=rel)
    mods = imported_modules(rel, tree)
    v: list[tuple[str, str, str]] = []

    if layer != "main":
        v += [("layer-imports-main", rel, m) for m in mods if _top(m) == "main"]

    if layer == "namespace":
        v += [("namespace-not-empty", rel, m) for m in mods]
    elif layer == "domain":
        for m in mods:
            top = _top(m)
            if top in DOMAIN_FORBIDDEN_MODULES:
                v.append(("domain-forbidden-module", rel, m))
            elif top == "main":
                continue
            elif top != "domain" and top not in STDLIB:
                v.append(("domain-third-party-import", rel, m))
        v += [("domain-forbidden-call", rel, c) for c in _forbidden_calls(tree)]
    elif layer == "ports":
        for m in mods:
            top = _top(m)
            if top == "main":
                continue
            if top in ("domain", "ports"):
                continue
            if top in PORTS_STDLIB:
                continue
            v.append(("ports-import", rel, m))
    elif layer == "application":
        v += [("application-imports-adapters", rel, m) for m in mods if _top(m) == "adapters"]
    elif layer == "adapters/driving":
        v += [("driving-imports-driven", rel, m) for m in mods if _is_adapters(m, "driven")]
    elif layer == "adapters/driven":
        v += [("driven-imports-driving", rel, m) for m in mods if _is_adapters(m, "driving")]
        v += [("driven-imports-application", rel, m) for m in mods if _top(m) == "application"]
    return v


def scan_tree(root: Path) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel.startswith("tests/") or "/__pycache__/" in f"/{rel}" or rel.startswith("."):
            continue
        found += check_source(rel, path.read_text(encoding="utf-8"))
    return found


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------- tests

class RealTreeTest(unittest.TestCase):
    def test_composition_root_exists(self):
        self.assertTrue((SERVER_DIR / "main.py").is_file(), f"{SERVER_DIR}/main.py is the composition root")

    def test_every_layer_package_exists(self):
        for layer in LAYERS:
            self.assertTrue((SERVER_DIR / layer / "__init__.py").is_file(), f"{layer}/__init__.py")

    def test_real_tree_has_no_violations(self):
        violations = scan_tree(SERVER_DIR)
        self.assertEqual(violations, [], "\n".join(f"[{r}] {f}: {d}" for r, f, d in violations))


class CheckerRedCasesTest(unittest.TestCase):
    """Every rule must catch its intentionally broken sample, naming the rule and the file."""

    def test_every_rule_has_a_red_fixture(self):
        covered = {rule for _, rule in RED.values()}
        self.assertEqual(covered, set(RULES), "rules without a red fixture or fixtures for unknown rules")

    def test_every_fixture_file_is_registered(self):
        on_disk = {p.name for p in FIXTURES.glob("*.py")}
        self.assertEqual(on_disk, set(RED) | set(CLEAN))

    def test_each_red_fixture_triggers_its_rule_and_names_the_file(self):
        for name, (rel, rule) in RED.items():
            with self.subTest(fixture=name):
                found = check_source(rel, _fixture(name))
                self.assertIn(rule, {r for r, _, _ in found}, f"{name} not caught as {rule}: {found}")
                self.assertTrue(all(f == rel for _, f, _ in found), "violation must name the offending file")

    def test_each_clean_fixture_passes(self):
        for name, rel in CLEAN.items():
            with self.subTest(fixture=name):
                self.assertEqual(check_source(rel, _fixture(name)), [])

    def test_red_fixture_breaks_a_whole_tree_not_only_the_unit(self):
        """End to end: a tree of clean files is clean; adding one red file turns the scan red."""
        for name, (rel, rule) in RED.items():
            with self.subTest(fixture=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for clean, crel in CLEAN.items():
                    target = root / crel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(FIXTURES / clean, target)
                self.assertEqual(scan_tree(root), [], "baseline tree must be clean")
                bad = root / rel
                bad.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(FIXTURES / name, bad)
                self.assertIn(rule, {r for r, _, _ in scan_tree(root)})

    def test_tests_directory_is_outside_the_world(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests").mkdir()
            (root / "tests" / "helper.py").write_text("import yaml\nimport adapters.driven.x\n")
            self.assertEqual(scan_tree(root), [])

    def test_only_main_may_import_both_adapter_sides(self):
        both = "from adapters.driving import a\nfrom adapters.driven import b\n"
        self.assertEqual(check_source("main.py", both), [])
        for rel in ("adapters/driving/x.py", "adapters/driven/x.py", "application/x.py"):
            with self.subTest(rel=rel):
                self.assertTrue(check_source(rel, both))


if __name__ == "__main__":
    unittest.main()
