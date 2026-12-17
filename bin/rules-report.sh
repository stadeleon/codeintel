#!/usr/bin/env bash
# Надіслати звіт перевірки в сервіс rules (на хості: лише git і curl).
#   bin/rules-report.sh <project> <suite> <файл> [--format F] [--tool-error N] [--dir <каталог проєкту>] [--commit SHA --branch B --dirty true|false]
# commit, branch і dirty беруться з дерева, де запущено скрипт (або з --dir). --tool-error N — інструмент упав з кодом N
# і звіту немає (файл не потрібен: передай -). Токен — лише у файлі заголовків (600), не в argv і не у виводі.
# RULES_URL — інша адреса сервісу (типово через dev-proxy).
set -euo pipefail
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"
load_secrets
unset CODEINTEL_OWNER_TOKEN   # the owner key never travels with a report
[ -n "${CODEINTEL_PROXY_TOKEN:-}" ] || die "немає CODEINTEL_PROXY_TOKEN — спершу ./install.sh proxy"
[ $# -ge 3 ] || die "використання: rules-report.sh <project> <suite> <файл|-> [--format F] [--tool-error N] [--dir D]"
project="$1"; suite="$2"; file="$3"; shift 3
format=""; tool_error=""; dir="$PWD"; o_commit=""; o_branch=""; o_dirty=""
while [ $# -gt 0 ]; do
  case "$1" in
    --format) format="$2"; shift 2 ;;
    --tool-error) tool_error="$2"; shift 2 ;;
    --dir) dir="$2"; shift 2 ;;
    --commit) o_commit="$2"; shift 2 ;;      # звіт зібрано на іншому коміті, ніж зараз у дереві (--from-existing)
    --branch) o_branch="$2"; shift 2 ;;
    --dirty) o_dirty="$2"; shift 2 ;;        # true | false
    *) die "невідомий прапорець: $1" ;;
  esac
done
if [ -z "$format" ]; then
  case "$file" in
    *.sarif|*.sarif.json) format=sarif ;; *.jsonl) format=go-test-json ;; *.json) format=canonical-json ;; *) format=junit ;;
  esac
fi
if [ -n "$o_commit$o_branch$o_dirty" ] && { [ -z "$o_commit" ] || [ -z "$o_branch" ] || [ -z "$o_dirty" ]; }; then
  die "--commit, --branch і --dirty задаються разом (частковий набір дав би звіт з перемішаними джерелами)"
fi
commit="${o_commit:-$(git -C "$dir" rev-parse HEAD)}"
branch="${o_branch:-$(git -C "$dir" rev-parse --abbrev-ref HEAD)}"
[ "$branch" != HEAD ] || die "відділена голова (detached HEAD): гілку не визначити — перейди на гілку"
dirty=false; [ -z "$(git --no-optional-locks -C "$dir" status --porcelain)" ] || dirty=true
[ -z "$o_dirty" ] || dirty="$o_dirty"
tool="${RULES_TOOL:-$suite}"
command -v jq >/dev/null 2>&1 || die "потрібен jq (метадані звіту будуються з екрануванням)"
meta="$(jq -nc --arg suite "$suite" --arg tool "$tool" --arg format "$format" --arg branch "$branch" --arg commit "$commit" \
  --arg trigger "${RULES_TRIGGER:-manual}" --argjson dirty "$dirty" --arg tool_error "$tool_error" \
  '{suite:$suite,tool:$tool,format:$format,branch:$branch,commit:$commit,dirty:$dirty,trigger:$trigger}
    + (if $tool_error == "" then {} else {tool_error:($tool_error|tonumber)} end)')"
url="${RULES_URL:-http://rules.codeintel.localhost}"
hdr="$(mktemp -t codeintel-hdr.XXXXXX)"; out="$(mktemp -t codeintel-out.XXXXXX)"
trap 'rm -f "$hdr" "$out"' EXIT
chmod 600 "$hdr"
printf 'X-Codeintel-Token: %s\n' "$CODEINTEL_PROXY_TOKEN" > "$hdr"
args=(-s -o "$out" -w '%{http_code}' --max-time 300 -H @"$hdr" --form-string "meta=$meta" )
[ "$file" = "-" ] || { [ -f "$file" ] || die "немає файла звіту: $file"; args+=(-F "report=@$file"); }
code="$(curl "${args[@]}" "$url/api/projects/$project/runs" || true)"
cat "$out"; echo
[ "$code" = 200 ] || die "звіт відхилено: HTTP $code"
