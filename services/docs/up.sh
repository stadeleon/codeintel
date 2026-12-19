#!/bin/sh
# Ідемпотентно: піднімає codeintel-docs (мережі codeintel-net і dev-proxy_default мають існувати).
set -eu
cd "$(dirname "$0")"
if [ -z "${CODEINTEL_GENERATE_ONLY:-}" ] && [ -n "$(docker ps -aq --filter label=com.docker.compose.project=codeintel)" ]; then
  echo "[codeintel] the single compose project codeintel is active: use <core>/up.sh <service> (this script would start a second project with the same container names)" >&2; exit 1
fi
for n in codeintel-net dev-proxy_default; do
  docker network inspect "$n" >/dev/null 2>&1 || { echo "немає мережі $n" >&2; exit 1; }
done
docker compose -p codeintel-docs up -d
