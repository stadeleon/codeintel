#!/bin/sh
# Ідемпотентно: піднімає codeintel-docs (мережі codeintel-net і dev-proxy_default мають існувати).
set -eu
cd "$(dirname "$0")"
for n in codeintel-net dev-proxy_default; do
  docker network inspect "$n" >/dev/null 2>&1 || { echo "немає мережі $n" >&2; exit 1; }
done
docker compose -p codeintel-docs up -d
