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
# default — the sibling directory `codeintel-private` next to the core. See README.md, "Private overlay".
CODEINTEL_PRIVATE_DIR="${CODEINTEL_PRIVATE_DIR:-$(cd "$O/.." && pwd)/codeintel-private}"; export CODEINTEL_PRIVATE_DIR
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
