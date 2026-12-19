#!/bin/sh
# Stop codeintel-graph (idempotent). Volumes are kept; to delete everything:
#   ./down.sh --purge   (removes the four codeintel-graph-* volumes, all projects, and the three images)
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
O="${CODEINTEL_DIR:-$(cd "$HERE/../.." && pwd)}"
OV="$O/.cache/graph-compose.projects.json"
export CODEINTEL_PRIVATE_DIR="${CODEINTEL_PRIVATE_DIR:-$([ -d "$O/private" ] && echo "$O/private" || echo "$(cd "$O/.." && pwd)/codeintel-private")}"   # compose interpolation only
if [ -f "$OV" ]; then docker compose -p codeintel-graph -f "$HERE/compose.yaml" -f "$OV" down
else docker compose -p codeintel-graph -f "$HERE/compose.yaml" down; fi
if [ "${1:-}" = "--purge" ]; then
  docker volume rm -f codeintel-graph-src codeintel-graph-scip codeintel-graph-db codeintel-graph-cache
  docker image rm -f codeintel-graph:scip2kuzu-2 codeintel-graph-indexer:py0.6.8-ts0.5.2 codeintel-graph-indexer-go:0.2.9
fi
