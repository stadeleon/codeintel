# Спільне для скриптів оверлею codeintel. Підключати: . "$O/bin/lib.sh"
# Секрети НІКОЛИ не друкуються: secrets.env лише підвантажується в змінні.
set -euo pipefail
# Каталог оверлею: CODEINTEL_DIR; скрипти його задають самі (від свого розташування) до підключення цього файла.
# Без нього — від розташування lib.sh (bash); інакше помилка: типового шляху немає. Жодного шляху проєкту тут немає:
# репозиторії проєктів — лише з реєстру codeintel-projects.yaml (project_repos / project_repo нижче).
if [ -n "${CODEINTEL_DIR:-}" ]; then O="$CODEINTEL_DIR"
elif [ -n "${BASH_SOURCE[0]:-}" ]; then O="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
else echo "codeintel: CODEINTEL_DIR is not set and lib.sh location is unknown" >&2; exit 2; fi
# Private overlay (project registry, project rules, worklog projects, agent layers): CODEINTEL_PRIVATE_DIR,
# default — <core>/private when it exists, else the sibling directory `codeintel-private`. See README.md, "Private overlay".
CODEINTEL_PRIVATE_DIR="${CODEINTEL_PRIVATE_DIR:-$([ -d "$O/private" ] && echo "$O/private" || echo "$(cd "$O/.." && pwd)/codeintel-private")}"; export CODEINTEL_PRIVATE_DIR
PRIV="$CODEINTEL_PRIVATE_DIR"
DEV_PROXY_DIR="${CODEINTEL_DEV_PROXY_DIR:-$HOME/Projects/dev-proxy}"
SITE_FILE="$DEV_PROXY_DIR/sites/codeintel.caddy"
SECRETS="$O/secrets.env"
HOSTS="docs serena graph worklog rules"
# сервіс → контейнер:порт за dev-proxy
upstream() { case "$1" in
  docs) echo codeintel-docs:6280 ;; serena) echo codeintel-serena:9121 ;; graph) echo codeintel-graph:8811 ;; worklog) echo codeintel-worklog:8813 ;; rules) echo codeintel-rules:8814 ;;
esac; }
mcp_name() { echo "codeintel-$1"; }
mcp_url()  { echo "http://$1.codeintel.localhost/mcp"; }

say()  { printf '[codeintel] %s\n' "$*"; }
die()  { printf '[codeintel] ПОМИЛКА: %s\n' "$*" >&2; exit 1; }

load_secrets() {
  [ -f "$SECRETS" ] || die "немає $SECRETS"
  chmod 600 "$SECRETS"
  set -a; . "$SECRETS"; set +a
  # the owner key stays a shell variable: it is not in the environment of child processes (ps eww, a curl of mcp-call.sh)
  export -n CODEINTEL_OWNER_TOKEN 2>/dev/null || true
  # the portal password, likewise: compose reads it from secrets.env itself (env_file of compose.yaml)
  export -n CODEINTEL_PORTAL_PASSWORD 2>/dev/null || true
}

# A fresh install may have no secrets.env yet: the ensure_* steps create it empty (mode 600) before generating keys.
ensure_secrets_file() {
  [ -f "$SECRETS" ] || { (umask 077; : > "$SECRETS"); say "створено $SECRETS (600)"; }
}

# Токен проксі: генерується один раз і дописується в secrets.env (не друкується).
ensure_proxy_token() {
  ensure_secrets_file
  load_secrets
  if [ -z "${CODEINTEL_PROXY_TOKEN:-}" ]; then
    local t; t="$(openssl rand -hex 24)"
    printf '\nCODEINTEL_PROXY_TOKEN=%s\n' "$t" >> "$SECRETS"
    chmod 600 "$SECRETS"
    CODEINTEL_PROXY_TOKEN="$t"
    say "токен проксі згенеровано й дописано в secrets.env"
  fi
}

# Ключ власника (сторінки rules): окремий від токена агента; не потрапляє в конфігурації MCP і в rules-report.sh.
ensure_owner_token() {
  ensure_secrets_file
  load_secrets
  if [ -z "${CODEINTEL_OWNER_TOKEN:-}" ]; then
    local t; t="$(openssl rand -hex 24)"
    printf '\nCODEINTEL_OWNER_TOKEN=%s\n' "$t" >> "$SECRETS"
    chmod 600 "$SECRETS"
    CODEINTEL_OWNER_TOKEN="$t"
    say "ключ власника згенеровано й дописано в secrets.env"
  fi
}

# Password of the portal login (https://codeintel.localhost/login): a human secret, separate from the agent token. When
# absent, a random one (24 letters and digits) is appended to secrets.env; only WHERE it is gets printed, never the value.
# To choose your own, put CODEINTEL_PORTAL_PASSWORD=<value> into secrets.env (letters, digits, - and _ are safe in both
# shell and compose env files; avoid $, quotes and spaces) and run ./up.sh portal. Changing it logs every browser out.
ensure_portal_password() {
  ensure_secrets_file
  load_secrets
  if [ -z "${CODEINTEL_PORTAL_PASSWORD:-}" ]; then
    local t; t="$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | cut -c1-24)"
    [ "${#t}" -eq 24 ] || die "could not generate the portal password"
    printf '\nCODEINTEL_PORTAL_PASSWORD=%s\n' "$t" >> "$SECRETS"
    chmod 600 "$SECRETS"
    CODEINTEL_PORTAL_PASSWORD="$t"
    say "portal password generated: $SECRETS, variable CODEINTEL_PORTAL_PASSWORD (not printed; read it there)"
  fi
}

# HTTP status of a request to the portal or a browser page through dev-proxy (no token): portal_probe <url> [accept]
portal_probe() {
  curl -s -o /dev/null -w '%{http_code}' --max-time 20 -H "Accept: ${2:-*/*}" "$1" || true
}

# Does the dev-proxy Caddyfile keep the agent key out of its logs (examples/dev-proxy: the global `log default` filter
# `request>headers>X-Codeintel-Token delete`)? 0 present, 1 missing, 2 no Caddyfile to read. Read-only: the proxy file is
# the user's and is never edited here. A commented-out line does not count.
proxy_log_filter_state() {
  local f="$DEV_PROXY_DIR/Caddyfile"
  [ -f "$f" ] || return 2
  grep -Eq '^[^#]*request>headers>X-Codeintel-Token[[:space:]]+delete' "$f"
}

# The global options block of examples/dev-proxy/Caddyfile (the lines to add), and how to apply it.
proxy_log_filter_advice() {
  echo "  add this to the global options (the first block) of $DEV_PROXY_DIR/Caddyfile:"
  awk 'f==0 && /^\{$/ {f=1} f==1 {print "    " $0} f==1 && /^\}$/ {exit}' "$O/examples/dev-proxy/Caddyfile"
  echo "  (if the file already has a global block, put only its \`log default { ... }\` part inside it)"
  echo "  then: docker exec dev-proxy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile"
  echo "        docker exec dev-proxy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile"
  echo "  write the file in place (e.g. cat new > Caddyfile): it is mounted into the container as a single file, and an"
  echo "  editor that replaces the file leaves the container on the old one."
}

# HTTP-код MCP initialize через dev-proxy (заголовок із токеном — через файл, не argv).
mcp_probe() { # mcp_probe <host> [with-token:1|0] → друкує HTTP-код
  local h="$1" tok="${2:-1}" hdr; hdr="$(mktemp -t codeintel-hdr.XXXXXX)"
  chmod 600 "$hdr"
  printf 'Content-Type: application/json\nAccept: application/json, text/event-stream\n' > "$hdr"
  [ "$tok" = 1 ] && printf 'X-Codeintel-Token: %s\n' "$CODEINTEL_PROXY_TOKEN" >> "$hdr"
  curl -s -o /dev/null -w '%{http_code}' --max-time 20 -H @"$hdr" \
    --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"codeintel-status","version":"1"}}}' \
    "$(mcp_url "$h")" || true
  rm -f "$hdr"
}

# Проєкти реєстру (codeintel-projects.yaml; читає bin/projects.sh у контейнері). Кожен виклик — один docker run.
project_repos() { "$O/bin/projects.sh" watch | cut -f2; }                       # repo_path кожного проєкту
project_repo()  { "$O/bin/projects.sh" watch | awk -F'\t' -v n="$1" '$1==n{print $2; f=1} END{exit !f}'; }   # repo_path за іменем; 1 — немає
