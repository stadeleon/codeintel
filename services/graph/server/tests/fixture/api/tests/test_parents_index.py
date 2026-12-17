import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"


def test_app_parses():
    for path in APP.rglob("*.py"):
        ast.parse(path.read_text())
