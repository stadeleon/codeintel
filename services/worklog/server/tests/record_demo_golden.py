"""Record the Demo golden responses.  Run ONLY against the unchanged code (commit 0b5c083), see README of testdata.

    docker run --rm --network none -e PYTHONPATH=/opt/worklog:/opt/worklog/tests:/rec \
      -v <worktree@0b5c083>/services/worklog/server:/opt/worklog:ro -v <tests>:/rec:ro -v <outdir>:/out \
      -v <worklog>/projects.yaml:/projects.yaml:ro -w /opt/worklog --entrypoint python <image> /rec/record_demo_golden.py
"""
import json

import demo_scenario as sc

first, second = sc.run(), sc.run()
assert first == second, "scenario is not deterministic"
with open("/out/demo-golden.json", "w", encoding="utf-8") as f:
    json.dump(first, f, ensure_ascii=False, indent=1, sort_keys=True)
    f.write("\n")
print("recorded", sorted(first))
