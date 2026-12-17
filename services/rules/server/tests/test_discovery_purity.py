"""The discovery domain is a pure layer (PLAN Task D4): ``domain/discovery/**`` imports nothing that does I/O, reads the
clock or serialises (``subprocess``, ``os``, ``time``, ``tomllib``, ``json``, ``sqlite3``, ...).  ``test_architecture.py``
guards the whole ``domain/``; this adds the stricter list the discovery plan asks for, with a red case per forbidden module.
"""
import ast
import unittest
from pathlib import Path

import os

SERVER_DIR = Path(os.environ.get("RULES_SERVER_DIR", Path(__file__).resolve().parent.parent)).resolve()

FORBIDDEN = {"subprocess", "os", "time", "tomllib", "json", "sqlite3", "yaml", "pathlib", "shutil", "tempfile", "socket", "http",
             "urllib", "random", "datetime", "threading", "asyncio", "logging", "sys", "io"}
FORBIDDEN_CALLS = {"open", "print", "input", "exec", "eval", "__import__"}


def violations(source: str) -> list[str]:
    out = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names if a.name.split(".")[0] in FORBIDDEN]
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in FORBIDDEN and node.level == 0:
            out.append(node.module)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
            out.append(node.func.id + "()")
    return out


class DiscoveryDomainPurityTest(unittest.TestCase):
    def test_no_file_of_domain_discovery_imports_io_time_or_serialisation(self):
        root = SERVER_DIR / "domain" / "discovery"
        files = sorted(root.rglob("*.py"))
        self.assertTrue(files, "domain/discovery/ must exist")
        found = {str(p.relative_to(SERVER_DIR)): violations(p.read_text(encoding="utf-8")) for p in files}
        self.assertEqual({k: v for k, v in found.items() if v}, {})

    def test_the_domain_does_not_reach_into_ports_application_or_adapters(self):
        root = SERVER_DIR / "domain" / "discovery"
        bad = []
        for p in root.rglob("*.py"):
            for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
                bad += [f"{p.name}: {m}" for m in mods if m.split(".")[0] in ("ports", "application", "adapters", "main")]
        self.assertEqual(bad, [])


class RedCasesTest(unittest.TestCase):
    """The checker above is not vacuous: each forbidden module and call is caught."""

    def test_each_forbidden_import_form_is_caught(self):
        for mod in sorted(FORBIDDEN):
            self.assertEqual(violations(f"import {mod}\n"), [mod], mod)
            self.assertEqual(violations(f"from {mod} import x\n"), [mod], mod)
        self.assertEqual(violations("import os.path\n"), ["os.path"])

    def test_each_forbidden_call_is_caught(self):
        for call in sorted(FORBIDDEN_CALLS):
            self.assertEqual(violations(f"{call}('x')\n"), [call + "()"], call)

    def test_a_pure_module_passes(self):
        self.assertEqual(violations("import re\nimport typing as t\nfrom dataclasses import dataclass\nfrom domain.x import y\n"), [])


if __name__ == "__main__":
    unittest.main()
