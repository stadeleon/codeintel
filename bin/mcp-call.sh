#!/usr/bin/env bash
# Виклик MCP через dev-proxy (для перевірок і демонстрацій): initialize → initialized → <method>.
# Токен — лише у файлі заголовків (600), не в argv і не у виводі.
# Використання: mcp-call.sh <docs|serena|graph|rules|worklog> <method> '<params-json>' [ще пари method params ...]
# Serena 2.x: інструмент, у схемі якого є `session`, без нього відповідає «session Field required». Для такого
# tools/call без `session` скрипт у тій самій MCP-сесії бере id із initial_instructions і дописує його в arguments
# (переданий викликачем `session` лишається). Допоміжні виклики (tools/list, initial_instructions) не друкуються.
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

# One JSON-RPC request; prints the JSON answer once (an SSE `data:` line or a plain JSON body).
rpc() { # rpc <id> <method> <params-json>
  curl -s --max-time 300 -H @"$hdr" --data "{\"jsonrpc\":\"2.0\",\"id\":$1,\"method\":\"$2\",\"params\":$3}" "$url" \
    | sed -n 's/^data: //; /^{/p'
}

# Serena only: the tools whose input schema has `session` (one tools/list per run) and the Serena session id of this
# MCP session (one initial_instructions per run), both looked up on first need.
session_tools="" serena_session="" helper_id=0
needs_session() { # needs_session <method> <params-json> → 0 when the call must get a session injected
  [ "$h" = serena ] && [ "$1" = tools/call ] || return 1
  local name; name="$(jq -r 'if (.arguments|type)=="object" and (.arguments|has("session")) then "" else (.name // "") end' <<<"$2")"
  [ -n "$name" ] || return 1
  if [ -z "$session_tools" ]; then
    helper_id=$((helper_id-1))
    local answer; answer="$(rpc "$helper_id" tools/list '{}')" || true
    [ -n "$answer" ] || die "Serena дала порожню відповідь на tools/list: не видно, чи потрібен session; виклик не надіслано; повторіть"
    session_tools="$(jq -r '.result.tools[]? | select(.inputSchema.properties.session != null) | .name' <<<"$answer" | sort -u)" || true
    session_tools="${session_tools:- }"
  fi
  grep -qxF -- "$name" <<<"$session_tools"
}
serena_session_id() { # sets serena_session (no subshell: the lookup is cached for the run)
  if [ -z "$serena_session" ]; then
    helper_id=$((helper_id-1))
    local answer; answer="$(rpc "$helper_id" tools/call '{"name":"initial_instructions","arguments":{}}')" || true
    # Serena 2.1.0 now and then answers a tools/call with 200 and an empty event stream (measured 2026-12-19, also
    # without the proxy): named as such, not retried here, and the call that needs the id is not sent.
    [ -n "$answer" ] || die "Serena дала порожню відповідь на initial_instructions (без session id): виклик, що потребує session, не надіслано; повторіть"
    serena_session="$(jq -r '[.result.content[]?.text // empty | capture("session id is `(?<s>[A-Za-z0-9_-]+)`").s][0] // empty' <<<"$answer")" || true
    [ -n "$serena_session" ] || die "Serena не назвала session id в initial_instructions: виклик, що потребує session, не надіслано"
  fi
}

id=1
while [ $# -ge 2 ]; do
  params="$2"
  if needs_session "$1" "$params"; then
    serena_session_id
    params="$(jq -c --arg s "$serena_session" '.arguments = ((if (.arguments|type)=="object" then .arguments else {} end) + {session: $s})' <<<"$params")"
  fi
  rpc "$id" "$1" "$params"
  echo; id=$((id+1)); shift 2
done
