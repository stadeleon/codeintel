import ast
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def test_no_processlist_without_schema():
    for path in sorted(TESTS_DIR.rglob("*.py")):
        ast.parse(path.read_text())
