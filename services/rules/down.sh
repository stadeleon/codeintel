#!/bin/sh
# Зупинити codeintel-rules (ідемпотентно). Том із даними лишається.
#   ./down.sh --purge   спершу копія тому /data у ../../.cache/rules-<час>/, потім том і образ видаляються
# Для іншого екземпляра: RULES_PROJECT, RULES_VOLUME, RULES_IMAGE (як в up.sh).
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
O="$(cd "$HERE/../.." && pwd)"
PROJ="${RULES_PROJECT:-codeintel-rules}"
VOL="${RULES_VOLUME:-codeintel-rules-data}"
IMG="${RULES_IMAGE:-codeintel-rules:0.2.0}"
export RULES_VOLUME="$VOL"
OVR=""
[ ! -f "$HERE/compose.override.yaml" ] || OVR="-f $HERE/compose.override.yaml"
# shellcheck disable=SC2086
CODEINTEL_PROXY_TOKEN=x CODEINTEL_PRIVATE_DIR="${CODEINTEL_PRIVATE_DIR:-/nonexistent}" docker compose -p "$PROJ" -f "$HERE/compose.yaml" $OVR down
if [ "${1:-}" = "--purge" ]; then
  if docker volume inspect "$VOL" >/dev/null 2>&1; then
    ts="$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir -p "$O/.cache/rules-$ts"
    docker run --rm -v "$VOL:/d:ro" -v "$O/.cache/rules-$ts:/out" --entrypoint sh alpine/git:v2.47.2 \
      -c 'cp -a /d/. /out/'
    echo "[codeintel] копія тому rules: $O/.cache/rules-$ts"
  fi
  docker volume rm -f "$VOL"
  docker image rm -f "$IMG"
fi
