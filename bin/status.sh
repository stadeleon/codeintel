#!/usr/bin/env bash
# Стан сервісів «Код-інтелекту»: контейнери, MCP initialize через dev-proxy, свіжість графа КОЖНОГО проєкту.
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"
load_secrets
docker ps -a --filter name=codeintel- --format '{{.Names}}\t{{.Status}}'
for h in $HOSTS; do
  printf '%-28s initialize: %s\n' "$h.codeintel.localhost" "$(mcp_probe "$h" 1)"
done
# свіжість (пише bin/reindex-if-changed.sh після кожного запуску; її ж читає graph_info(project=…))
found=0
for f in "$O"/.cache/graph-status/*/status.json; do
  [ -f "$f" ] || continue; found=1
  p="$(basename "$(dirname "$f")")"
  [ -f "$O/.cache/graph-status/$p/graph-last-built" ] && echo "граф [$p]: зібрано $(cut -c1-12 "$O/.cache/graph-status/$p/graph-last-built")"
  echo "свіжість графа [$p] ($f):"
  grep -E '"(branch|updated_at|local_sha|graph_sha|stale|behind_commits|lag_since|last_success_at|consecutive_failures|last_error|alert_active)"' \
    "$f" | sed 's/^ */  /'
done
[ "$found" = 1 ] || echo "свіжість графа: стану немає (вотчер ще не запускався після встановлення)"
