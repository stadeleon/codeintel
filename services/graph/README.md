# codeintel-graph

SCIP indexes (scip-python 0.6.8, scip-go 0.2.9, scip-typescript 0.5.2) of one commit of each registry
project, imported into a Kuzu 0.11.3 graph and served over MCP (`project_list`, `project_show`,
`graph_info`, `find_symbol`, `who_calls`, `callees`, `file_outline`, `cypher`, `tests_for_change`,
`cleanup_registry_for`).

- `up.sh` — builds the server image, validates the registry, mounts each project's `.git` (refs only) via a
  generated override, starts the server. Recreates the container: avoid during a gate that reads the graph.
- `reindex.sh --project <p> [--force] [<ref>]` — `git archive` → SCIP per service (sequential, memory from
  the registry) → graph → `<project>/CURRENT`. One reindex at a time for all projects.
- `server/testedges.py` — test layer: text reads, runtime readers (`runtime_reads.py`), HTTP route calls
  (`http_routes.py`), cleanup registry (`cleanup_registry.py`); the project's `Layout` comes from the
  registry (`graph.test_layout` or the convention in `projects.py`).

Tests: `docker run --rm --network none -e PYTHONPATH=/opt/graph -v "$PWD/server:/srv:ro" --entrypoint python
codeintel-graph:scip2kuzu-2 -m unittest discover -s /srv/tests`
