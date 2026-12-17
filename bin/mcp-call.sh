#!/usr/bin/env bash
# Виклик MCP через dev-proxy (для перевірок і демонстрацій): initialize → initialized → <method>.
# Токен — лише у файлі заголовків (600), не в argv і не у виводі.
# Використання: mcp-call.sh <docs|serena|graph> <method> '<params-json>' [ще пари method params ...]
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"
load_secrets
h="$1"; shift
hdr="$(mktemp -t codeintel-hdr.XXXXXX)"; resp="$(mktemp -t codeintel-resp.XXXXXX)"
trap 'rm -f "$hdr" "$resp"' EXIT
chmod 600 "$hdr"
printf 'Content-Type: application/json\nAccept: application/json, text/event-stream\nX-Codeintel-Token: %s\n' "$CODEINTEL_PROXY_TOKEN" > "$hdr"
url="$(mcp_url "$h")"
curl -s -D "$resp" -o /dev/null --max-time 60 -H @"$hdr" --data \
  '{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"codeintel-mcp-call","version":"1"}}}' "$url"
sid="$(grep -i '^mcp-session-id:' "$resp" | awk '{print $2}' | tr -d '\r' || true)"
if [ -n "$sid" ]; then printf 'Mcp-Session-Id: %s\n' "$sid" >> "$hdr"; fi
curl -s -o /dev/null --max-time 20 -H @"$hdr" --data '{"jsonrpc":"2.0","method":"notifications/initialized"}' "$url"
id=1
while [ $# -ge 2 ]; do
  curl -s --max-time 300 -H @"$hdr" --data "{\"jsonrpc\":\"2.0\",\"id\":$id,\"method\":\"$1\",\"params\":$2}" "$url" \
    | sed -n 's/^data: //p; /^{/p'
  echo; id=$((id+1)); shift 2
done
