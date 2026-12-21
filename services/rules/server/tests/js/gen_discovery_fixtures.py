"""Regenerates the JSON fixtures of the Discovery page tests from the REAL service (see gen_page_fixtures.py for the call):

  docker run --rm --network none -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/opt/rules/tests:/opt/rules \
    -v "$PWD/server:/opt/rules" -v "$PWD/../../examples/private/rules/rules.yaml:/rules.yaml:ro" -v "$PWD/discovery:/discovery:ro" -w /opt/rules --entrypoint python \
    codeintel-rules:0.2.0 tests/js/gen_discovery_fixtures.py

Scenario: a Sample-shaped repository, the first discovery sets the settings; the owner saves; a new commit finds a facet
(``pending``).  Not named ``test*.py``: unittest discovery must not run it.
"""
from __future__ import annotations

import json
from pathlib import Path

from discovery_support import DiscoEnv, sample_shaped, commit_as
from support import Env

OUT = Path(__file__).resolve().parent / "fixtures" / "discovery"
AVA = "sample"


def dump(name: str, data) -> None:
    (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def main() -> None:
    d = DiscoEnv()
    try:
        sample_shaped(d.sample)
        c = d.start()
        d.discovery.join()
        version = d.import_catalogue()["version_id"]
        d.discovery.join()
        first = c.get(f"/api/projects/{AVA}/discoveries", headers=Env.H).json()["discoveries"][0]["id"]
        dump("detail", c.get(f"/api/projects/{AVA}/discoveries/{first}", headers=Env.H).json())
        dump("settings-auto", c.get(f"/api/projects/{AVA}/settings", headers=Env.H).json())
        r = c.put(f"/api/projects/{AVA}/settings", headers=d.HO, json={
            "profile": "modular-monolith", "approaches": ["ddd", "hexagonal"], "facets": ["containers"], "dims": {"process": ["spec-driven"]},
            "level": "standard", "catalogue_version": version})
        assert r.status_code == 200, r.text
        commit_as(d.sample, {"web/src/locales/en/a.json": "{}", "web/src/locales/uk/a.json": "{}"}, "a@x.test")
        d.discovery.run(AVA, "mcp")
        dump("settings-pending", c.get(f"/api/projects/{AVA}/settings", headers=Env.H).json())
        dump("history", c.get(f"/api/projects/{AVA}/discoveries", headers=Env.H).json())
    finally:
        d.close()


if __name__ == "__main__":
    main()
