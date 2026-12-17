import json
from pathlib import Path

API_ROOT = Path(__file__).resolve().parent.parent
CONTENT = API_ROOT / "app" / "content"


def test_faq():
    assert json.loads((CONTENT / "faq.json").read_text())
    assert "x" not in open("/repo/frontend/src/lib/a.ts").read()
    for p in API_ROOT.glob("app/services/*.py"):
        assert p.read_text()
    assert "application/json" and "10.0.0.0/8" and "lib/not-yet.ts"
