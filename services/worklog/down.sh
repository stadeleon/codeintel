#!/bin/sh
# Зупинити codeintel-worklog (ідемпотентно). Том із базою лишається.
#   ./down.sh --purge   спершу копія бази (з -wal і -shm) у ../../.cache/worklog-<час>.db*, потім том і образ видаляються
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
O="$(cd "$HERE/../.." && pwd)"
CODEINTEL_PROXY_TOKEN=x WORKLOG_PROJECTS_FILE=/dev/null WORKLOG_SEED_DIR=/dev/null docker compose -p codeintel-worklog -f "$HERE/compose.yaml" down
if [ "${1:-}" = "--purge" ]; then
  if docker volume inspect codeintel-worklog-data >/dev/null 2>&1; then
    mkdir -p "$O/.cache"
    ts="$(date -u +%Y%m%dT%H%M%SZ)"
    docker run --rm -v codeintel-worklog-data:/d:ro -v "$O/.cache:/out" --entrypoint sh alpine/git:v2.47.2 \
      -c "[ ! -f /d/worklog.db ] || for f in /d/worklog.db /d/worklog.db-wal /d/worklog.db-shm; do [ ! -f \$f ] || cp \$f /out/\$(basename \$f | sed s/worklog.db/worklog-$ts.db/); done"
    echo "[codeintel] копія бази worklog: $O/.cache/worklog-$ts.db (якщо база була)"
  fi
  docker volume rm -f codeintel-worklog-data
  docker image rm -f codeintel-worklog:0.1.0
fi
