import json
import pkgutil

import _mig as m
from app import routers as routers_pkg
from app.help import FAQ_FILE


def test_one_revision_file():
    assert len(list(m.VERSIONS.glob("001*.py"))) == 1


def test_faq_parses():
    assert json.loads(FAQ_FILE.read_text())


def test_router_modules():
    assert [i.name for i in pkgutil.iter_modules(routers_pkg.__path__)]
