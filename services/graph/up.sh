#!/bin/sh
# Start codeintel-graph (idempotent); builds the image if missing or changed. The graphs are produced by
# ./reindex.sh [--project <p>]; before the first reindex of a project its tools answer "no graph built yet".
# Projects: codeintel-projects.yaml of the private overlay. Invalid registry -> exit 1 naming the field,
# nothing is started. A new project: add its block, run this script (mounts the project's .git), then
# ./reindex.sh --project <name>.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
O="${CODEINTEL_DIR:-$(cd "$HERE/../.." && pwd)}"
export CODEINTEL_DIR="$O"
export CODEINTEL_PRIVATE_DIR="${CODEINTEL_PRIVATE_DIR:-$([ -d "$O/private" ] && echo "$O/private" || echo "$(cd "$O/.." && pwd)/codeintel-private")}"
if [ -z "${CODEINTEL_GENERATE_ONLY:-}" ] && [ -n "$(docker ps -aq --filter label=com.docker.compose.project=codeintel)" ]; then
  echo "[codeintel] the single compose project codeintel is active: use <core>/up.sh <service> (this script would start a second project with the same container names)" >&2; exit 1
fi
docker volume create codeintel-graph-db >/dev/null
mkdir -p "$O/.cache/graph-status"   # mounted :ro for freshness (<project>/status.json)
docker compose -p codeintel-graph -f "$HERE/compose.yaml" build -q
"$O/bin/projects.sh" check >&2              # validates; exit 1 with the field on error
OV="$O/.cache/graph-compose.projects.json"
"$O/bin/projects.sh" compose-override > "$OV.tmp" && mv "$OV.tmp" "$OV"
for p in $("$O/bin/projects.sh" names); do mkdir -p "$O/.cache/graph-status/$p"; done
[ -z "${CODEINTEL_GENERATE_ONLY:-}" ] || exit 0   # <core>/up.sh: override written, image built
docker compose -p codeintel-graph -f "$HERE/compose.yaml" -f "$OV" up -d
