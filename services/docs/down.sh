#!/bin/sh
# Ідемпотентно зупиняє сервіс. Томи (індекс) лишаються.
# Повне видалення разом з індексом: PURGE=1 ./down.sh
set -eu
cd "$(dirname "$0")"
if [ "${PURGE:-0}" = 1 ]; then
  docker compose -p codeintel-docs down -v
else
  docker compose -p codeintel-docs down
fi
