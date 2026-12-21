"""Regenerates the fixtures of the structure blocks of the Discovery and Settings pages from the REAL service (PLAN 2B, B10):

  docker run --rm --network none -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/opt/rules/tests:/opt/rules \
    -v "$PWD/server:/opt/rules" -v "$PWD/../../examples/private/rules/rules.yaml:/rules.yaml:ro" -v "$PWD/discovery:/discovery:ro" -v <guards dir with go/golangci.yml>:/guards:ro -v <semgrep rules dir>:/semgrep:ro \
    -w /opt/rules --entrypoint python codeintel-rules:0.2.0 tests/js/gen_structure_fixtures.py

Two scenarios, both through the real routes (no stand-ins except the code graph, a double that answers like codeintel-graph):

* sample: a tree with planted violations and a stack; the graph describes another commit (a mismatch) and has a re-export-like
  weight (uses far above imports); the owner confirms one component and marks another wrong; the host part arrives with a run of
  the suite ``discovery-semgrep``.
* demo: the demo mapping fixture and the anonymized guard reports (import-linter, dependency-cruiser x2, golangci, Semgrep) on a Demo-shaped
  tree; the graph does not answer. The baselines of the guards are the overlay's files (empty), so the findings are not excepted;
  a second scenario step lists one known violation in the baseline to produce an excepted finding.
Not named ``test*.py``: unittest discovery must not run it.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import yaml

from discovery_support import DiscoEnv, demo_shaped
from graph_double import GraphDouble
from support import Env, TESTDATA
from test_structure_api import stack_files

OUT = Path(__file__).resolve().parent / "fixtures" / "structure"
AVA, CLK = "sample", "demo"
REPORTS = TESTDATA / "reports" / "demo"
GRAPH = GraphDouble(18824)


def dump(name: str, data) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def get(c, path):
    r = c.get(path, headers=Env.H)
    assert r.status_code == 200, (path, r.text)
    return r.json()


def sample() -> None:
    GRAPH.reset()
    GRAPH.state["info"] = {"sha": "a" * 40, "stale": False}
    GRAPH.state["refs"] = [{"src": "server/contexts/live/", "dst": "server/contexts/emotion/", "n": 7},
                           {"src": "server/contexts/emotion/", "dst": "server/contexts/live/", "n": 150},
                           {"src": "web/src/m0.ts", "dst": "web/src/m1.ts", "n": 0}][:2]
    d = DiscoEnv(discovery={"structure": {"enabled": True, "bindings_file": "/discovery/bindings.yaml", "graph_url": GRAPH.url,
                                         "graph_limit": 2000}})
    try:
        head = d.sample.commit(stack_files(), "sample with a stack and planted violations")
        c = d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        out = d.discovery.run(AVA, "mcp")
        did = out["discovery_id"]
        for key, body in (("web:npm:react", {"status": "confirmed"}), ("web:npm:vite", {"status": "rejected", "reason": "a dev tool, not a framework of the product"})):
            r = c.post(f"/api/projects/{AVA}/stack/{key}/decision", headers=d.HO, json=body)
            assert r.status_code == 200, r.text
        sarif = (TESTDATA / "reports" / "semgrep" / "findings.sarif").read_bytes()
        meta = {"suite": "discovery-semgrep", "tool": "semgrep", "format": "sarif", "branch": "dev", "commit": head, "dirty": False,
                "trigger": "agent", "tool_version": "1.183.0"}
        r = c.post(f"/api/projects/{AVA}/runs", headers=Env.H, data={"meta": json.dumps(meta)}, files={"report": ("r.sarif", sarif, "application/octet-stream")})
        assert r.status_code == 200, r.text
        sg_run = r.json()["run_id"]
        structure_run = next(x for x in get(c, f"/api/projects/{AVA}/runs")["runs"] if x["suite"] == "discovery-structure")["id"]
        r = c.put(f"/api/projects/{AVA}/discoveries/{did}", headers=Env.H, json={
            "commit": head, "status": "ok", "runs": [structure_run, sg_run], "tools": {"semgrep": "1.183.0"}, "duration_ms": 4321})
        assert r.status_code == 200, r.text
        dump("sample-detail", get(c, f"/api/projects/{AVA}/discoveries/{did}"))
        dump("sample-history", get(c, f"/api/projects/{AVA}/discoveries?limit=30"))
        dump("sample-summary", get(c, f"/api/projects/{AVA}/summary"))
        dump("sample-run-structure", get(c, f"/api/projects/{AVA}/runs/{structure_run}"))
        dump("sample-run-semgrep", get(c, f"/api/projects/{AVA}/runs/{sg_run}"))
    finally:
        d.close()


def demo() -> None:
    guards = Path(tempfile.mkdtemp())
    (guards / "ts").mkdir()
    (guards / "go").mkdir()
    # the real depguard config and the real Semgrep rules of the overlay (read-only mounts /guards and /semgrep of the generator run)
    (guards / "go" / "golangci.yml").write_text(Path("/guards/go/golangci.yml").read_text(encoding="utf-8"), encoding="utf-8")
    os.environ["RULES_SEMGREP_DIR"] = "/semgrep"
    (guards / "py").mkdir()
    (guards / "py" / "importlinter.ini").write_text((TESTDATA / "guards" / "importlinter.ini").read_text(encoding="utf-8"), encoding="utf-8")
    violation = {"type": "dependency", "from": "src/lib/zz_viol.ts", "to": "src/components/ui/alert-dialog.tsx", "rule": {"name": "lib-not-ui", "severity": "error"}}
    (guards / "ts" / "known-violations-frontend.json").write_text(json.dumps([violation]), encoding="utf-8")  # ONE known violation
    (guards / "ts" / "known-violations-worker.json").write_text("[]", encoding="utf-8")
    os.environ["RULES_GUARDS_DIR"] = str(guards)
    os.environ["RULES_GRAPH_URL"] = "http://127.0.0.1:1/mcp"  # the graph does not answer
    d = DiscoEnv(discovery={"structure": {"enabled": True, "bindings_file": "/discovery/bindings.yaml", "graph_url": "http://127.0.0.1:1/mcp", "graph_limit": 2000}})
    try:
        (d.env.mappings_dir / "demo.yaml").write_text((TESTDATA / "mappings" / "demo.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        head = demo_shaped(d.demo)
        c = d.start()
        d.discovery.join()
        d.import_catalogue()
        d.discovery.join()
        d.discovery.run(CLK, "mcp")
        sel = c.get(f"/api/projects/{CLK}/settings", headers=Env.H).json()
        r = c.put(f"/api/projects/{CLK}/settings", headers=d.HO, json={**{k: sel[k] for k in ("profile", "approaches", "facets", "dims", "level")},
                                                                         "approaches": ["layered"], "catalogue_version": sel["catalogue"]["version"] if isinstance(sel.get("catalogue"), dict) else sel["catalogue_version"]})
        assert r.status_code == 200, r.text
        for suite, tool, fmt, name in (("py-architecture", "import-linter", "import-linter-text", "importlinter-broken.log"),
                                       ("go-architecture", "golangci-lint", "sarif", "golangci-green.sarif"),
                                       ("ts-frontend", "dependency-cruiser", "depcruise-json", "depcruise-frontend-violation.json"),
                                       ("ts-worker", "dependency-cruiser", "depcruise-json", "depcruise-worker-green.json"),
                                       ("semgrep", "semgrep", "sarif", "semgrep-local.sarif")):
            meta = {"suite": suite, "tool": tool, "format": fmt, "branch": "local", "commit": head, "dirty": False, "trigger": "agent"}
            r = c.post(f"/api/projects/{CLK}/runs", headers=Env.H, data={"meta": json.dumps(meta)},
                       files={"report": (name, (REPORTS / name).read_bytes(), "application/octet-stream")})
            assert r.status_code == 200, (suite, r.text)
        did = get(c, f"/api/projects/{CLK}/discoveries?limit=30")["discoveries"][0]["id"]
        dump("demo-detail", get(c, f"/api/projects/{CLK}/discoveries/{did}"))
        dump("demo-summary", get(c, f"/api/projects/{CLK}/summary"))
        dump("demo-settings", get(c, f"/api/projects/{CLK}/settings"))
        dump("demo-project", get(c, f"/api/projects/{CLK}"))
        dump("demo-history", get(c, f"/api/projects/{CLK}/discoveries?limit=30"))
        structure_run = next(x for x in get(c, f"/api/projects/{CLK}/runs")["runs"] if x["suite"] == "discovery-structure")["id"]
        dump("demo-run-structure", get(c, f"/api/projects/{CLK}/runs/{structure_run}"))
    finally:
        d.close()


def main() -> None:
    GRAPH.start()
    try:
        sample()
    finally:
        GRAPH.stop()
    demo()


if __name__ == "__main__":
    main()
