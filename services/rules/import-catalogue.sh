#!/usr/bin/env bash
# Імпорт каталогу dev-rules у сервіс rules (версія каталогу = SHA коміту). Запускається на хості.
#   ./import-catalogue.sh            імпортувати HEAD каталогу з rules.yaml (catalogue.path)
# rules.yaml — той самий, що монтує up.sh: RULES_CONFIG_FILE, інакше $CODEINTEL_PRIVATE_DIR/rules/rules.yaml (приватний
# оверлей, типово сусідня тека codeintel-private). До 17.12.2026 скрипт читав services/rules/rules.yaml ядра, якого після
# переїзду конфігурації в оверлей немає.
# Дерево каталогу має бути чистим: інакше SHA не описує того, що лежить на диску. git — у контейнері (alpine/git, лише
# читання; CODEINTEL_GIT у тестах). Токен — лише у файлі заголовків (600), не в argv і не у виводі. RULES_URL — інша
# адреса сервісу (типово через dev-proxy).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export CODEINTEL_DIR="${CODEINTEL_DIR:-$(cd "$HERE/../.." && pwd)}"
. "$CODEINTEL_DIR/bin/lib.sh"
. "$CODEINTEL_DIR/bin/transfer-lib.sh"   # gitc: git in a container
load_secrets
[ -n "${CODEINTEL_PROXY_TOKEN:-}" ] || die "немає CODEINTEL_PROXY_TOKEN — спершу ./install.sh proxy"
RULES_YAML="${RULES_CONFIG_FILE:-$PRIV/rules/rules.yaml}"
[ -f "$RULES_YAML" ] || die "немає $RULES_YAML (зразок — examples/private/rules/rules.yaml)"
cat_path="$(sed -n 's/^[[:space:]]*path:[[:space:]]*\([^[:space:]#]*\).*/\1/p' "$RULES_YAML" | head -1)"
[ -n "$cat_path" ] && [ -e "$cat_path/.git" ] || die "каталог правил із $RULES_YAML (catalogue.path) не є git-деревом: ${cat_path:-<порожньо>}"
dirty="$(gitc "$cat_path" status --porcelain)"
if [ -n "$dirty" ]; then
  printf '%s\n' "$dirty" >&2
  die "дерево $cat_path не чисте (список вище) — закоміть або прибери зміни"
fi
sha="$(gitc "$cat_path" rev-parse HEAD)"
url="${RULES_URL:-http://rules.codeintel.localhost}"
hdr="$(mktemp -t codeintel-hdr.XXXXXX)"; out="$(mktemp -t codeintel-out.XXXXXX)"
trap 'rm -f "$hdr" "$out"' EXIT
chmod 600 "$hdr"
printf 'Content-Type: application/json\nX-Codeintel-Token: %s\n' "$CODEINTEL_PROXY_TOKEN" > "$hdr"
code="$(curl -s -o "$out" -w '%{http_code}' --max-time 120 -H @"$hdr" \
  --data "{\"sha\":\"$sha\",\"dirty\":false}" "$url/api/catalogue/import" || true)"
cat "$out"; echo
[ "$code" = 200 ] || die "імпорт відхилено: HTTP $code"
say "каталог $sha імпортовано"
