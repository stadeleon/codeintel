#!/usr/bin/env bash
# Підняти codeintel-rules (ідемпотентно); збирає образ, якщо його немає або змінився код.
# Токен проксі — із secrets.env оверлею. compose.override.yaml (у .gitignore) генерується тут: монтує .git кожного
# проєкту реєстру в /repos/<key>/git (лише читання) і каталог правил з rules.yaml у /catalogue (лише читання).
# Для перевірок на іншому екземплярі: RULES_PROJECT (проєкт compose), RULES_CONTAINER, RULES_VOLUME, RULES_ALIAS, RULES_IMAGE.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export CODEINTEL_DIR="${CODEINTEL_DIR:-$(cd "$HERE/../.." && pwd)}"
. "$CODEINTEL_DIR/bin/lib.sh"
if [ -z "${CODEINTEL_GENERATE_ONLY:-}" ] && [ -n "$(docker ps -aq --filter label=com.docker.compose.project=codeintel)" ]; then
  echo "[codeintel] the single compose project codeintel is active: use <core>/up.sh <service> (this script would start a second project with the same container names)" >&2; exit 1
fi
load_secrets
[ -n "${CODEINTEL_PROXY_TOKEN:-}" ] || die "немає CODEINTEL_PROXY_TOKEN — спершу ./install.sh proxy"
export CODEINTEL_PROXY_TOKEN
ensure_owner_token
export CODEINTEL_OWNER_TOKEN
PROJ="${RULES_PROJECT:-codeintel-rules}"
export RULES_VOLUME="${RULES_VOLUME:-codeintel-rules-data}"
RULES_YAML="${RULES_CONFIG_FILE:-$PRIV/rules/rules.yaml}"   # private overlay (core: examples/private/rules/rules.yaml)
[ -f "$RULES_YAML" ] || die "немає $RULES_YAML (зразок — examples/private/rules/rules.yaml)"
cat_path="$(sed -n 's/^[[:space:]]*path:[[:space:]]*\([^[:space:]#]*\).*/\1/p' "$RULES_YAML" | head -1)"
[ -n "$cat_path" ] && [ -d "$cat_path" ] || die "каталог правил із rules.yaml (catalogue.path) не знайдено: ${cat_path:-<порожньо>}"
OVR="$HERE/compose.override.yaml"
{
  echo "services:"
  echo "  codeintel-rules:"
  echo "    volumes:"
  echo "      - $cat_path:/catalogue:ro"
  "$O/bin/projects.sh" watch | while IFS="$(printf '\t')" read -r name repo _rest; do
    if [ ! -d "$repo/.git" ]; then echo "[codeintel] УВАГА: у $repo немає каталогу .git (проєкт $name — робоче дерево чи не клон): rules його не бачить" >&2; continue; fi
    echo "      - $repo/.git:/repos/$name/git:ro"
  done
} > "$OVR"
[ -z "${CODEINTEL_GENERATE_ONLY:-}" ] || exit 0   # <core>/up.sh: override written (it creates the volume itself)
docker volume create "$RULES_VOLUME" >/dev/null
docker compose -p "$PROJ" -f "$HERE/compose.yaml" -f "$OVR" up -d --build --force-recreate
say "rules піднято (журнал: docker logs ${RULES_CONTAINER:-codeintel-rules})"
