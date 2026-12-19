#!/usr/bin/env bash
# Стан сервісів «Код-інтелекту»: контейнери, MCP initialize через dev-proxy, свіжість графа КОЖНОГО проєкту.
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"
load_secrets
docker ps -a --filter name=codeintel- --format '{{.Names}}\t{{.Status}}'
for h in $HOSTS; do
  printf '%-28s initialize: %s\n' "$h.codeintel.localhost" "$(mcp_probe "$h" 1)"
done
printf '%-28s portal /healthz: %s, a browser on worklog without login: %s (want 302)\n' "codeintel.localhost" \
  "$(portal_probe http://codeintel.localhost/healthz)" "$(portal_probe http://worklog.codeintel.localhost/ text/html)"
# the proxy's logs keep the agent key out only with the log filter of examples/dev-proxy (read-only check)
pst=0; proxy_log_filter_state || pst=$?
case $pst in
  0) echo "dev-proxy log filter: present" ;;
  1) echo "WARNING: dev-proxy ($DEV_PROXY_DIR/Caddyfile) has no log filter for X-Codeintel-Token: Caddy writes the agent key into its error entries"
     proxy_log_filter_advice ;;
  *) echo "dev-proxy log filter: not checked (no $DEV_PROXY_DIR/Caddyfile)" ;;
esac
# свіжість (пише bin/reindex-if-changed.sh після кожного запуску; її ж читає graph_info(project=…))
found=0
for f in "$O"/.cache/graph-status/*/status.json; do
  [ -f "$f" ] || continue; found=1
  p="$(basename "$(dirname "$f")")"
  [ -f "$O/.cache/graph-status/$p/graph-last-built" ] && echo "граф [$p]: зібрано $(cut -c1-12 "$O/.cache/graph-status/$p/graph-last-built")"
  echo "свіжість графа [$p] ($f):"
  grep -E '"(branch|updated_at|local_sha|graph_sha|stale|behind_commits|lag_since|last_success_at|consecutive_failures|last_error|alert_active)"' \
    "$f" | sed 's/^ */  /' || true   # a status without these fields must not end the script (set -e, pipefail)
done
[ "$found" = 1 ] || echo "свіжість графа: стану немає (вотчер ще не запускався після встановлення)"
# watcher_alive as graph_info computes it: a status file written within CGC_WATCHER_MAX_AGE (1200 s). When it is false,
# say why from launchd's side: the job's last exit code (126 + "Operation not permitted" = macOS privacy protection, see
# README) and the last line of its log.
max_age="${CGC_WATCHER_MAX_AGE:-1200}"
if [ -n "$(find "$O/.cache/graph-status" -name status.json -mmin "-$(( (max_age + 59) / 60 ))" 2>/dev/null | head -1)" ]; then
  echo "watcher_alive: true"
else
  echo "watcher_alive: false — no status written in the last $max_age s"
  lc="${CODEINTEL_LAUNCHCTL:-launchctl}"
  if command -v "$lc" >/dev/null 2>&1; then
    job="$("$lc" print "gui/$(id -u)/local.codeintel.reindex" 2>&1)" || job=""
    if [ -z "$job" ]; then
      echo "  launchd: job local.codeintel.reindex is not loaded (./install.sh watcher)"
    else
      printf '%s\n' "$job" | grep -m1 -E 'last exit code' | sed 's/^[[:space:]]*/  launchd: /'
    fi
  fi
  if [ -s "$O/.cache/reindex.log" ]; then
    echo "  last log line: $(tail -n 1 "$O/.cache/reindex.log" | cut -c1-300)"
    if grep -q "Operation not permitted" "$O/.cache/reindex.log"; then
      echo "  → macOS privacy protection (TCC) blocks the watcher: move the core and checkouts out of ~/Desktop, ~/Documents,"
      echo "    ~/Downloads, iCloud Drive (README, Deployment), then ./install.sh watcher"
    fi
  else
    echo "  log: $O/.cache/reindex.log is empty or missing"
  fi
fi
