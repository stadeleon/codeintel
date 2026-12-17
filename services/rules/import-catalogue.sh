#!/usr/bin/env bash
# Імпорт каталогу dev-rules у сервіс rules (версія каталогу = SHA коміту). Запускається на хості.
#   ./import-catalogue.sh            імпортувати HEAD каталогу з rules.yaml (catalogue.path)
# Дерево каталогу має бути чистим: інакше SHA не описує того, що лежить на диску. Токен — лише у файлі
# заголовків (600), не в argv і не у виводі. RULES_URL — інша адреса сервісу (типово через dev-proxy).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export CODEINTEL_DIR="${CODEINTEL_DIR:-$(cd "$HERE/../.." && pwd)}"
. "$CODEINTEL_DIR/bin/lib.sh"
load_secrets
[ -n "${CODEINTEL_PROXY_TOKEN:-}" ] || die "немає CODEINTEL_PROXY_TOKEN — спершу ./install.sh proxy"
cat_path="$(sed -n 's/^[[:space:]]*path:[[:space:]]*\([^[:space:]#]*\).*/\1/p' "$HERE/rules.yaml" | head -1)"
[ -n "$cat_path" ] && [ -d "$cat_path/.git" ] || die "каталог правил із rules.yaml (catalogue.path) не є git-деревом: ${cat_path:-<порожньо>}"
dirty="$(git -C "$cat_path" status --porcelain)"
if [ -n "$dirty" ]; then
  printf '%s\n' "$dirty" >&2
  die "дерево $cat_path не чисте (список вище) — закоміть або прибери зміни"
fi
sha="$(git -C "$cat_path" rev-parse HEAD)"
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
