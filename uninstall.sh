#!/usr/bin/env bash
# Відкат оверлею «Код-інтелект». Ідемпотентний.
#
#   ./uninstall.sh            зняти все підключене: watcher, посилання в репо, MCP (local scope),
#                             (контейнери одного compose-проєкту codeintel теж зупиняються й прибираються),
#                             сніппет dev-proxy (+ reload без перезапуску), зупинити сервіси.
#                             Томи з індексами й образи ЛИШАЮТЬСЯ (повторне install.sh — швидке).
#   ./uninstall.sh --purge    те саме + видалити томи codeintel-* і образи codeintel-* (rules — з копією тому в .cache).
#   ./uninstall.sh watcher    зняти лише launchd-агент автопереіндексації.
#
# Каталог оверлею, його git і secrets.env не видаляються ніколи: це робить людина руками.
# Репозиторій після відкату працює як без оверлею: Makefile має -include з дефісом,
# а codeintel.mk лежить тут, тож щоб вимкнути гейт оверлею, не видаляючи його, —
# CODEINTEL_DIR=/nonexistent make ship-dev ...
O="$(cd "$(dirname "$0")" && pwd)"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"
purge=0; [ "${1:-}" = "--purge" ] && purge=1

launchctl bootout "gui/$(id -u)/local.codeintel.reindex" >/dev/null 2>&1 || true
rm -f "$HOME/Library/LaunchAgents/local.codeintel.reindex.plist"
say "watcher знято"
# ./uninstall.sh watcher — зняти лише автопереіндексацію, решту не чіпати
[ "${1:-}" = "watcher" ] && exit 0

REPOS="$(project_repos 2>/dev/null)" || REPOS=""   # реєстр не прочитано (docker?) — посилань і MCP не чіпаємо
for r in $REPOS; do
  for f in AGENTS.local.md CLAUDE.local.md; do   # лише посилання, що ведуть у цей оверлей
    if [ -L "$r/$f" ]; then case "$(readlink "$r/$f")" in "$O/AGENTS.local.md"|"$O"/projects/*/AGENTS.local.md|"$O"/.cache/agents/*/AGENTS.local.md) rm -f "$r/$f";; esac; fi
  done
done
say "посилання в репозиторії знято (лише ті, що вели в оверлей)"

if command -v claude >/dev/null 2>&1; then
  for p in ${MCP_PROJECTS:-$REPOS}; do
    [ -d "$p" ] || continue
    for n in codeintel-docs codeintel-serena codeintel-graph codeintel-worklog codeintel-rules context7; do
      (cd "$p" && claude mcp remove -s local "$n" >/dev/null 2>&1) || true
    done
  done
  say "MCP (local scope) знято"
fi

if [ -f "$SITE_FILE" ]; then
  rm -f "$SITE_FILE"
  if docker exec dev-proxy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1; then
    docker exec dev-proxy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 \
      && say "сніппет dev-proxy знято, reload зроблено" || say "reload dev-proxy не вдався — перевір руками"
  else
    say "caddy validate після зняття сніппета не пройшов — reload НЕ робив, перевір конфіг dev-proxy"
  fi
fi

# The single compose project `codeintel` (./up.sh): stop and remove its containers — like `docker compose down` WITHOUT
# -v, but by label, so it needs neither compose.yaml nor the generated files. Volumes and networks stay (the volumes are
# `external` there anyway); they go only with --purge, below, as before.
single="$(docker ps -aq --filter label=com.docker.compose.project=codeintel)"
if [ -n "$single" ]; then
  # shellcheck disable=SC2086
  docker stop $single >/dev/null && docker rm $single >/dev/null \
    && say "один compose-проєкт codeintel: контейнери зупинено й прибрано (томи лишаються)" \
    || say "УВАГА: контейнери проєкту codeintel не прибрано — перевір docker ps -a"
fi

if [ $purge = 1 ]; then
  "$O/services/graph/down.sh" --purge || true          # томи + три образи graph
  "$O/services/worklog/down.sh" --purge || true    # том із базою worklog і образ
  "$O/services/rules/down.sh" --purge || true      # копія тому в .cache/rules-<час>, потім том і образ rules
  "$O/services/serena/down.sh" --volumes || true
  PURGE=1 "$O/services/docs/down.sh" || true
else
  for s in rules worklog graph serena docs; do "$O/services/$s/down.sh" || true; done
fi
if [ $purge = 1 ]; then
  docker image rm codeintel-serena:2.1.0-local >/dev/null 2>&1 || true
  docker image rm codeintel-portal:0.2.0 >/dev/null 2>&1 || true   # no volume: sessions are signed cookies
  docker image rm codeintel-guard-py:importlinter-2.15 codeintel-guard-ts:depcruise-18.7.0 >/dev/null 2>&1 || true
  docker volume rm codeintel-gomod >/dev/null 2>&1 || true
  docker network rm codeintel-net >/dev/null 2>&1 || true
  say "томи, образи й мережа codeintel-* видалені"
fi
say "готово"
