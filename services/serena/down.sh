#!/bin/sh
# Ідемпотентно: зупиняє codeintel-serena, -caddy, -sync. З аргументом --volumes видаляє й томи
# codeintel-serena-data (project.yml, кеші Serena, кеш модулів Go) і томи дзеркал (з override, який генерує up.sh);
# образи лишаються.
set -eu
cd "$(dirname "$0")"
OV="$(cd ../.. && pwd)/.cache/serena-compose.roots.json"
F="-f compose.yaml"; [ ! -f "$OV" ] || F="$F -f $OV"
if [ "${1:-}" = "--volumes" ]; then
  docker compose -p codeintel-serena $F down --volumes
else
  docker compose -p codeintel-serena $F down
fi
