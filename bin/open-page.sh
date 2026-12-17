#!/usr/bin/env bash
# Відкрити сторінку сервісу в Chrome і увійти (cookie ставить сам сервіс після /login).
#   bin/open-page.sh <worklog|rules> [--owner] [--http] [--profile <каталог профілю Chrome>]
# --owner      (лише rules) вхід власника: лише з ним сторінка дозволяє міняти налаштування й винятки; без нього — ключ
#              агента: перегляд. Ключ власника НЕ потрапляє ні в URL, ні в аргументи, ні в історію браузера: скрипт читає
#              його з secrets.env, передає ЗАГОЛОВКОМ Authorization: Bearer (curl -H @файл із правами 600, який одразу видаляється) на
#              POST /api/owner-ticket, отримує одноразовий квиток на 60 с і відкриває /login#ticket=<квиток> (фрагмент не йде на сервер; сторінка входу обмінює його через POST /api/owner-login).
# --http       відкрити сторінку по звичайному HTTP (типово — https://<сервіс>.codeintel.localhost: Chrome і так підміняє http://
#              на https:// для .localhost, а cookie з Secure ставиться лише через HTTPS).
# --profile    назва каталогу профілю Chrome ("Default", "Profile 1"…): cookie живе в одному профілі, тож у кожному
#              профілі, де відкриваєш сторінку, вхід робиться окремо. Назву дивись у chrome://version → «Шлях профілю»
#              (останній каталог шляху).
# Ключ агента береться з secrets.env і НЕ друкується (він лише в аргументі запуску Chrome: /login?token=…).
# RULES_URL — інша адреса сторінки (типово https://<сервіс>.codeintel.localhost, з --http — http://…).
# POST /api/owner-ticket іде завжди по loopback HTTP (RULES_TICKET_URL, інакше RULES_URL, — інша адреса): TLS-перевірку не вимикаємо, а довіряти
# кореню Caddy для curl не треба — квиток не виходить за межі цього ПК.
set -euo pipefail
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"
svc="${1:-}"; shift || true
owner=0; profile=""; scheme=https
while [ $# -gt 0 ]; do
  case "$1" in
    --owner) owner=1; shift ;;
    --http) scheme=http; shift ;;
    --profile) profile="${2:?--profile потребує назви каталогу профілю}"; shift 2 ;;
    *) die "невідомий прапорець: $1" ;;
  esac
done
case "$svc" in worklog|rules) ;; *) die "використання: open-page.sh <worklog|rules> [--owner] [--http] [--profile <каталог>]" ;; esac
[ "$owner" = 0 ] || [ "$svc" = rules ] || die "--owner є лише в rules"
load_secrets
base="${RULES_URL:-$scheme://$svc.codeintel.localhost}"
ticket_base="${RULES_TICKET_URL:-${RULES_URL:-http://$svc.codeintel.localhost}}"  # loopback HTTP: TLS verification is never disabled, no CA needed
if [ "$owner" = 1 ]; then
  [ -n "${CODEINTEL_OWNER_TOKEN:-}" ] || die "немає CODEINTEL_OWNER_TOKEN — спершу ./services/rules/up.sh (він генерує ключ власника)"
  command -v jq >/dev/null 2>&1 || die "потрібен jq"
  hdr="$(mktemp -t codeintel-owner.XXXXXX)"; chmod 600 "$hdr"; out="$(mktemp -t codeintel-ticket.XXXXXX)"; chmod 600 "$out"
  trap 'rm -f "$hdr" "$out"' EXIT
  printf 'Authorization: Bearer %s\n' "$CODEINTEL_OWNER_TOKEN" > "$hdr"   # Caddy redacts Authorization in its error log
  code="$(curl -s -o "$out" -w '%{http_code}' --max-time 20 -X POST -H @"$hdr" "$ticket_base/api/owner-ticket" || true)"
  rm -f "$hdr"
  [ "$code" = 200 ] || die "сервіс не видав квиток (HTTP $code): ключ власника в secrets.env збігається з тим, з яким піднято rules? перезапусти services/rules/up.sh"
  ticket="$(jq -r '.ticket // empty' "$out")"; rm -f "$out"
  [ -n "$ticket" ] || die "у відповіді сервісу немає квитка"
  url="$base/login#ticket=$ticket"   # fragment: never sent to the server, so not in the access log or Referer
else
  [ -n "${CODEINTEL_PROXY_TOKEN:-}" ] || die "немає CODEINTEL_PROXY_TOKEN — спершу ./install.sh proxy"
  url="$base/login?token=$CODEINTEL_PROXY_TOKEN"
fi
args=()
[ -z "$profile" ] || args+=("--profile-directory=$profile")
if [ ${#args[@]} -gt 0 ]; then
  open -na "Google Chrome" --args "${args[@]}" "$url"
else
  open -na "Google Chrome" --args "$url"
fi
say "відкрито $scheme://$svc.codeintel.localhost у Chrome${profile:+ (профіль $profile)}$([ "$owner" = 1 ] && echo ', вхід власника')"
