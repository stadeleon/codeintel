"""Regenerates the JSON fixtures of the page-logic tests (tests/js/*.test.js) from the REAL service.

Run (from services/rules):
  docker run --rm --network none -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/opt/rules/tests:/opt/rules \
    -v "$PWD/server:/opt/rules" -v "$PWD/../../examples/private/rules/rules.yaml:/rules.yaml:ro" -w /opt/rules --entrypoint python \
    codeintel-rules:0.1.0 tests/js/gen_page_fixtures.py

The fixtures are API responses as the pages read them, so the JS tests run on real shapes.
``test_page_fixtures.py`` fails when a fixture drifts from what the service answers now.
The file is not named ``test*.py``: unittest discovery must not run it.
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from domain.applicability import Override, Selection, applicable
from domain.catalogue import parse_catalogue
from support import CATALOGUE_FIXTURE
from world import BASE_CASES, World, junit

OUT = Path(__file__).resolve().parent / "fixtures"


def seed(w: World) -> dict[str, object]:
    """The scenario behind the fixtures and the screenshot instance: suites ok / stale / invalid / error, a branch."""
    c1 = w.repo.head()
    # the suite "stale" is checked on c1, then the branch moves on: it becomes stale
    w.post_run(junit([("m", "ghost one", "pass")]), suite="stale", commit=c1)
    w.repo.commit({"web/src/b.ts": "2\n"}, "c2")
    first = w.post_run(junit([("m", "probe A", "fail"), ("m", "stable s", "pass")] + BASE_CASES)).json()
    w.post_run(junit([("m", "probe A", "fail"), ("web/src/a.ts", "probe B", "fail"), ("m", "stable x", "fail"),
                      ("m", "double d", "fail"), ("m", "outside z", "fail"), ("m", "unknown thing", "fail"),
                      ("m", "human q", "fail"),
                      ("m", "stable skipped", "skip"), ("m", "probe skipped", "skip")] + BASE_CASES))
    w.post_run(junit([("m", "probe A", "fail")] + BASE_CASES), branch="feat/x")
    w.post_run(junit([]), suite="quiet", format="junit")  # 0 tests -> invalid
    w.post_run(b"", suite="semgrep", format="sarif", tool="semgrep", tool_error=2,
               with_report=False)  # the tool failed without a report -> error
    w.override("TEST-018", "disable", reason="legacy suite is being replaced", paths=["server/**"])
    w.override("SEC-008", "enable", reason="models are pinned on purpose")
    return {"first_run": first}


def build() -> dict[str, object]:
    w = World(level="strict")
    first = seed(w)["first_run"]

    def get(path):
        r = w.client.get(path, headers=w.H)
        assert r.status_code == 200, (path, r.text)
        return r.json()

    runs = get("/api/projects/sample/runs")["runs"]
    by = {(r["suite"], r["status"]): r["id"] for r in runs}
    index = yaml.safe_load((CATALOGUE_FIXTURE / "rules" / "index.yaml").read_text(encoding="utf-8"))
    catalogue, _ = parse_catalogue(index, lambda _ref: True)
    taxonomy = {
        "levels": list(catalogue.levels),
        "profiles": [{"id": p.id, "title": p.title, "extends": p.extends} for p in catalogue.profiles],
        "approaches": [{"id": a.id, "title": a.title} for a in catalogue.approaches],
        "approach_semantics": catalogue.approach_semantics,
        "facets": [{"id": f.id, "title": f.title} for f in catalogue.facets],
        "facet_semantics": catalogue.facet_semantics,
        "dimensions": [{"id": d.id, "semantics": d.semantics, "values": [{"id": v.id, "title": v.title}
                                                                          for v in d.values]} for d in catalogue.dimensions],
    }
    selections = [
        dict(profile="none", approaches=[], facets=[], process=[], level="baseline"),
        dict(profile="none", approaches=[], facets=[], process=[], level="standard"),
        dict(profile="monolith", approaches=["layered"], facets=["server"], process=[], level="standard"),
        dict(profile="modular-monolith", approaches=["ddd", "hexagonal"], facets=["ui", "server"],
             process=["spec-driven", "agent-team"], level="strict"),
        dict(profile="microservices-ready", approaches=["event-driven"], facets=["ui"], process=["spec-driven"],
             level="strict"),
    ]
    cases = []
    for s in selections:
        sel = Selection(profile=s["profile"], approaches=frozenset(s["approaches"]), facets=frozenset(s["facets"]),
                        dims={"process": frozenset(s["process"])} if s["process"] else {}, level=s["level"])
        # optional rules apply only with an `enable` override: the page filter is about the rule filters themselves
        ids = [v.id for v in applicable(catalogue, sel, []) ]
        cases.append({"filters": s, "expected_ids": ids})
    listing = get("/api/catalogue")
    assert listing["taxonomy"] == taxonomy, "the API taxonomy must equal the one built from the domain"
    out = {
        "projects": get("/api/projects"),
        "project": get("/api/projects/sample"),
        "summary": get("/api/projects/sample/summary"),
        "summary-branch": get("/api/projects/sample/summary?branch=feat/x"),
        "findings": get("/api/projects/sample/findings"),
        "findings-new": get("/api/projects/sample/findings?new_only=true"),
        "runs": {"runs": runs},
        "run-ok": get(f"/api/projects/sample/runs/{by[('unit', 'ok')]}"),
        "run-invalid": get(f"/api/projects/sample/runs/{by[('quiet', 'invalid')]}"),
        "run-error": get(f"/api/projects/sample/runs/{by[('semgrep', 'error')]}"),
        "settings": get("/api/projects/sample/settings"),
        "preview": w.client.post("/api/projects/sample/settings/preview", headers=w.H, json={
            "profile": "modular-monolith", "approaches": ["ddd"], "facets": [], "dims": {"process": []},
            "level": "strict"}).json(),
        "catalogue": listing,
        "rule": get("/api/catalogue/rules/TEST-004"),
        "rule-optional": get("/api/catalogue/rules/SEC-008"),
        "filter-parity": {"taxonomy": taxonomy, "rules": listing["rules"], "cases": cases},
    }
    out["_first_run_id"] = first["run_id"]
    w.close()
    return out


if __name__ == "__main__":
    for name, data in build().items():
        if name.startswith("_"):
            continue
        (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                                          encoding="utf-8")
        print("wrote", name)
