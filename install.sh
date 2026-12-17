#!/usr/bin/env bash
# Встановлення оверлею «Код-інтелект» (проєкти — з codeintel-projects.yaml). Ідемпотентний: повторний запуск
# приводить до того самого стану. Секрети не друкує.
#
#   ./install.sh                 усе: images services proxy mcp links watcher
#   ./install.sh <крок> [...]    лише названі кроки
#
# Кроки:
#   images    образи сторожів (import-linter, dependency-cruiser)
#   services  docs, serena, graph (docker compose -p codeintel-*), граф — переіндексувати кожен проєкт codeintel-projects.yaml
#   proxy     сніппет dev-proxy (hostname → контейнер), validate + reload БЕЗ перезапуску
#   mcp       MCP у ЛОКАЛЬНОМУ scope Claude Code для проєктів з MCP_PROJECTS
#             (типово repo_path кожного проєкту реєстру); Context7 — з ключем із secrets.env заголовком.
#             Проєкт лише з частиною сервісів (напр. лише worklog):
#             MCP_PROJECTS=<шлях> MCP_HOSTS=worklog MCP_CONTEXT7=0 ./install.sh mcp
#   links     AGENTS.local.md і CLAUDE.local.md у корені репозиторію → згенерований самодостатній файл
#             .cache/agents/<проєкт>/AGENTS.local.md (загальний шар + projects/<проєкт>/AGENTS.local.md приватного
#             оверлею; загальний шар — AGENTS.local.md приватного оверлею, якщо він є, інакше AGENTS.local.md ядра; для
#             проєктів реєстру, що мають такий файл)
#   agents    лише зібрати й перевірити ці файли, нічого не лінкуючи
#   watcher   launchd-агент: переіндексація графа кожного проєкту після зміни його гілки (`branch` реєстру)
#
# Змінні: MCP_PROJECTS (шляхи через пробіл),
#         MCP_HOSTS (які codeintel-* додати, типово всі: docs serena graph worklog rules; інші codeintel-*
#         у проєкті не чіпаються), MCP_CONTEXT7 (0 — не додавати й не міняти context7),
#         CODEINTEL_DEV_PROXY_DIR (каталог dev-proxy).
O="$(cd "$(dirname "$0")" && pwd)"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"

step_images() {
  docker image inspect codeintel-guard-py:importlinter-2.15 >/dev/null 2>&1 \
    || docker build -q -t codeintel-guard-py:importlinter-2.15 "$O/guards/py" >/dev/null
  docker image inspect codeintel-guard-ts:depcruise-18.7.0 >/dev/null 2>&1 \
    || docker build -q -t codeintel-guard-ts:depcruise-18.7.0 "$O/guards/ts" >/dev/null
  say "образи сторожів є"
}

step_services() {
  # worklog and rules need the proxy token, rules also the owner key: make them here, so that `services` works before
  # `proxy` (the default order) on a fresh install. The up.sh scripts stay strict when run alone.
  ensure_proxy_token
  ensure_owner_token
  docker network inspect codeintel-net >/dev/null 2>&1 \
    || docker network create --label codeintel=1 codeintel-net >/dev/null
  docker network inspect dev-proxy_default >/dev/null 2>&1 \
    || die "немає мережі dev-proxy_default — dev-proxy не піднятий"
  for s in docs serena graph worklog; do say "сервіс $s"; "$O/services/$s/up.sh"; done
  say "сервіс rules"   # необов'язковий: немає каталогу dev-rules чи .git проєкту — попередження, решта встановлення триває
  "$O/services/rules/up.sh" || say "УВАГА: rules не піднято (причина вище); інші сервіси встановлено, повтор — services/rules/up.sh"
  for p in $("$O/bin/projects.sh" names); do "$O/services/graph/reindex.sh" --project "$p"; done   # кожен проєкт реєстру, його гілка
}

step_proxy() {
  ensure_proxy_token
  ensure_owner_token
  [ -d "$DEV_PROXY_DIR/sites" ] || die "немає $DEV_PROXY_DIR/sites"
  docker inspect dev-proxy >/dev/null 2>&1 || die "контейнер dev-proxy не знайдено"
  local tmp; tmp="$(mktemp "$DEV_PROXY_DIR/sites/.codeintel.XXXXXX")"
  render_site > "$tmp"
  chmod 644 "$tmp"
  local had_old=0; [ -f "$SITE_FILE" ] && { cp -p "$SITE_FILE" "$SITE_FILE.bak"; had_old=1; }
  mv "$tmp" "$SITE_FILE"
  if ! docker exec dev-proxy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1; then
    if [ $had_old = 1 ]; then mv "$SITE_FILE.bak" "$SITE_FILE"; else rm -f "$SITE_FILE"; fi
    die "caddy validate не пройшов — сніппет відкочено, dev-proxy не перезавантажено"
  fi
  rm -f "$SITE_FILE.bak"
  docker exec dev-proxy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 \
    || die "caddy reload не вдався"
  say "dev-proxy перезавантажено"
  for h in $HOSTS; do
    say "$h.codeintel.localhost: initialize з токеном $(mcp_probe "$h" 1), без токена $(mcp_probe "$h" 0)"
  done
}

# Site body of one host (tab-indented lines, no site address). Same matchers for both schemes.
render_body() {
  local h="$1"
  if [ "$h" = worklog ] || [ "$h" = rules ]; then
    # worklog і rules — ще й сторінка для браузера: окрім заголовка, той самий токен у cookie
    # codeintel_token (ставить сам сервіс після /login?token=…). Сервіс перевіряє токен удруге.
    if [ "$h" = rules ]; then
      # rules: /login (the page that explains the login) and the static files go straight to the service, which
      # checks every key itself (the ticket exchange
      # /api/owner-login included); any other path needs the agent key here, or an owner session the service confirms
      # through forward_auth below (a non-empty codeintel_owner cookie only SENDS the request to that check, it never passes by itself)
      echo "	@open path /login /static/* /api/owner-ticket /api/owner-login"
      echo "	handle @open {"
      echo "		reverse_proxy $(upstream "$h") {"
      echo "			flush_interval -1"
      echo "		}"
      echo "	}"
      echo "	@allowed expression \`{header.X-Codeintel-Token} == \"$CODEINTEL_PROXY_TOKEN\" || {cookie.codeintel_token} == \"$CODEINTEL_PROXY_TOKEN\"\`"
    else
      echo "	@allowed expression \`{header.X-Codeintel-Token} == \"$CODEINTEL_PROXY_TOKEN\" || {cookie.codeintel_token} == \"$CODEINTEL_PROXY_TOKEN\" || ({path} == \"/login\" && {query.token} == \"$CODEINTEL_PROXY_TOKEN\")\`"
    fi
    echo "	handle @allowed {"
    echo "		reverse_proxy $(upstream "$h") {"
    echo "			flush_interval -1"
    echo "		}"
    echo "	}"
    if [ "$h" = rules ]; then
      # owner session: only a browser credential, so never for /mcp (MCP clients use the agent key header, matched above);
      # the service answers 204 or 403 for GET /_auth/owner, and any non-2xx answer goes to the client as is
      echo "	@owner {"
      echo "		not path /mcp /mcp/*"
      echo "		expression \`{cookie.codeintel_owner} != \"\"\`"
      echo "	}"
      echo "	handle @owner {"
      echo "		forward_auth $(upstream "$h") {"
      echo "			uri /_auth/owner"
      echo "		}"
      echo "		reverse_proxy $(upstream "$h") {"
      echo "			flush_interval -1"
      echo "		}"
      echo "	}"
    fi
    echo "	handle {"
    echo "		respond \"codeintel: forbidden\" 403"
    echo "	}"
    return
  fi
  echo "	@denied not header X-Codeintel-Token \"$CODEINTEL_PROXY_TOKEN\""
  echo "	respond @denied \"codeintel: forbidden\" 403"
  echo "	reverse_proxy $(upstream "$h") {"
  echo "		flush_interval -1"
  echo "	}"
}

# Сніппет Caddy для dev-proxy (у stdout; містить токен — не друкувати в термінал).
render_site() {
  {
    echo "# Код-інтелект (оверлей $O; генерує install.sh — не правити руками)."
    echo "# Контейнери codeintel-* приєднані до мережі dev-proxy_default; портів на хості немає."
    echo "# *.localhost резолвиться в 127.0.0.1 без /etc/hosts. Без X-Codeintel-Token — 403:"
    echo "# :80 dev-proxy слухає на всіх інтерфейсах, а Serena читає весь каталог проєкту."
    echo "# Кожен хост обслуговується і по http://, і по https:// (tls internal — локальний CA Caddy dev-proxy):"
    echo "# Chrome підміняє http:// на https:// для .localhost-сторінок, тож без https-сайту сторінка дає ERR_SSL_PROTOCOL_ERROR."
    echo "# http:// лишається для клієнтів MCP (/mcp не редіректиться); перевірки токена в обох схемах однакові."
    for h in $HOSTS; do
      echo "http://$h.codeintel.localhost {"
      render_body "$h"
      echo "}"
      echo "https://$h.codeintel.localhost {"
      echo "	tls internal"
      render_body "$h"
      echo "}"
    done
  }
}

step_mcp() {
  load_secrets
  [ -n "${CODEINTEL_PROXY_TOKEN:-}" ] || die "немає токена проксі — спершу ./install.sh proxy"
  command -v claude >/dev/null 2>&1 || { say "Claude Code не знайдено — MCP для інших клієнтів див. README"; return 0; }
  local projects="${MCP_PROJECTS:-$(project_repos)}" hosts="${MCP_HOSTS:-$HOSTS}" ctx7="${MCP_CONTEXT7:-1}" p h
  for h in $hosts; do  # лише відомі сервіси: друкарська помилка не має тихо додати сервер у нікуди
    case " $HOSTS " in *" $h "*) ;; *) die "MCP_HOSTS: невідомий сервіс $h (є: $HOSTS)";; esac
  done
  [ -n "$hosts" ] || die "MCP_HOSTS порожній"
  for p in $projects; do
    [ -d "$p" ] || { say "пропускаю $p: немає каталогу"; continue; }
    for h in $hosts; do
      (cd "$p" && claude mcp remove -s local "$(mcp_name "$h")" >/dev/null 2>&1 || true
       cd "$p" && claude mcp add -s local -t http "$(mcp_name "$h")" "$(mcp_url "$h")" \
         -H "X-Codeintel-Token: $CODEINTEL_PROXY_TOKEN" >/dev/null 2>&1) \
        || die "claude mcp add $(mcp_name "$h") не вдався ($p)"
    done
    if [ "$ctx7" = 0 ]; then
      : # context7 проєкту не чіпаємо (MCP_CONTEXT7=0)
    elif [ -n "${CONTEXT7_API_KEY:-}" ]; then
      (cd "$p" && claude mcp remove -s local context7 >/dev/null 2>&1 || true
       cd "$p" && claude mcp add -s local -t http context7 https://mcp.context7.com/mcp \
         -H "CONTEXT7_API_KEY: $CONTEXT7_API_KEY" >/dev/null 2>&1) \
        || die "claude mcp add context7 не вдався ($p)"
    else
      say "CONTEXT7_API_KEY у secrets.env немає — Context7 пропущено"
    fi
    say "MCP (local scope) для $p: $(for h in $hosts; do printf '%s ' "$(mcp_name "$h")"; done)$([ "$ctx7" = 0 ] || echo "${CONTEXT7_API_KEY:+context7}")"
  done
}

# Згенерований самодостатній файл проєкту: загальний шар + шар проєкту (без @-імпортів: Codex і інші їх не розкривають).
# Лежить у $O/.cache/agents/<проєкт>/AGENTS.local.md; посилання в репозиторії ведуть на нього.
agents_file() { echo "$O/.cache/agents/$1/AGENTS.local.md"; }
agents_build() { # agents_build <проєкт> — збирає файл і перевіряє, що в ньому обидва шари повністю
  local p="$1" out src_g="$O/AGENTS.local.md" src_p="$PRIV/projects/$1/AGENTS.local.md"
  [ -f "$PRIV/AGENTS.local.md" ] && src_g="$PRIV/AGENTS.local.md"   # загальний шар інсталяції (приватний) має пріоритет
  out="$(agents_file "$p")"
  [ -f "$src_g" ] || die "немає $src_g"
  [ -f "$src_p" ] || die "немає $src_p"
  mkdir -p "$(dirname "$out")"
  { printf '<!-- ЗГЕНЕРОВАНО install.sh links з AGENTS.local.md і projects/%s/AGENTS.local.md оверлею — не правити, зміни губляться -->\n\n' "$p"
    cat "$src_g"; printf '\n\n---\n\n'; cat "$src_p"; } > "$out.tmp"
  # перевірка: файл містить кожен вихідний шар цілком (перший і останній рядок кожного й повний збіг після шапки)
  local n_g n_p; n_g=$(wc -l < "$src_g"); n_p=$(wc -l < "$src_p")
  cmp -s <(tail -n +3 "$out.tmp" | head -n "$n_g") "$src_g" \
    && cmp -s <(tail -n "$n_p" "$out.tmp") "$src_p" \
    && grep -qxF "$(head -1 "$src_g")" "$out.tmp" && grep -qxF "$(head -1 "$src_p")" "$out.tmp" \
    || { rm -f "$out.tmp"; die "згенерований файл проєкту $p не містить обох шарів"; }
  grep -q '^@' "$out.tmp" && { rm -f "$out.tmp"; die "у згенерованому файлі проєкту $p лишився імпорт з '@'"; }
  mv "$out.tmp" "$out"
}

step_agents() { # зібрати й перевірити файли всіх проєктів реєстру, що мають шар (нічого не лінкує)
  local name n=0
  while IFS=$'\t' read -r name _; do
    [ -f "$PRIV/projects/$name/AGENTS.local.md" ] || continue
    agents_build "$name"; say "згенеровано $(agents_file "$name") (загальний шар + projects/$name)"; n=$((n + 1))
  done < <("$O/bin/projects.sh" watch)
  [ $n -gt 0 ] || say "жоден проєкт реєстру не має projects/<проєкт>/AGENTS.local.md"
}

step_links() { # AGENTS.local.md і CLAUDE.local.md проєкту → згенерований файл (лише для проєктів, що мають шар)
  local name repo f n=0
  while IFS=$'\t' read -r name repo _; do
    [ -f "$PRIV/projects/$name/AGENTS.local.md" ] || continue
    [ -d "$repo" ] || die "немає $repo (проєкт $name)"
    agents_build "$name"
    for f in AGENTS.local.md CLAUDE.local.md; do
      grep -qxF "$f" "$repo/.gitignore" \
        || die "$f не в .gitignore репозиторію $name (потрібна гілка з базою оверлею) — посилання не створюю"
      ln -sfn "$(agents_file "$name")" "$repo/$f"
    done
    say "посилання AGENTS.local.md, CLAUDE.local.md в $repo → $(agents_file "$name")"; n=$((n + 1))
  done < <("$O/bin/projects.sh" watch)
  [ $n -gt 0 ] || say "жоден проєкт реєстру не має projects/<проєкт>/AGENTS.local.md — посилань немає"
}

# Directories for the launchd PATH: where the installing shell finds the tools the watcher runs (docker REQUIRED: OrbStack
# puts it in ~/.orbstack/bin, Docker Desktop in /usr/local/bin or ~/.docker/bin), plus the directory a symlinked docker
# resolves to (its credential helpers live there), then the system defaults.
watcher_path() {
  local t p d dirs="" seen=" "
  p="$(command -v docker 2>/dev/null)" || die "watcher: docker not found in PATH=$PATH — install Docker/OrbStack or put its bin directory on PATH, then rerun ./install.sh watcher"
  case "$p" in /*) ;; *) die "watcher: docker is '$p' (an alias or function), not a file on PATH" ;; esac
  add() { case "$seen" in *" $1 "*) ;; *) dirs="${dirs:+$dirs:}$1"; seen="$seen$1 " ;; esac; }
  add "$(cd "$(dirname "$p")" && pwd -P)"
  while [ -L "$p" ]; do   # follow the symlink chain (BSD readlink has no -f)
    t="$(readlink "$p")"; case "$t" in /*) p="$t" ;; *) p="$(dirname "$p")/$t" ;; esac
  done
  add "$(cd "$(dirname "$p")" && pwd -P)"
  for t in bash git curl jq rsync; do
    p="$(command -v "$t" 2>/dev/null)" || continue
    case "$p" in /*) add "$(cd "$(dirname "$p")" && pwd -P)" ;; esac
  done
  for d in /usr/local/bin /opt/homebrew/bin /usr/bin /bin /usr/sbin /sbin; do add "$d"; done
  printf '%s\n' "$dirs"
}

# macOS privacy protection (TCC): a background launchd job may not read ~/Desktop, ~/Documents, ~/Downloads or iCloud Drive
# (~/Library/Mobile Documents). The watcher then dies at once with "Operation not permitted" (launchd exit 126), and
# graph_info reports watcher_alive: false. Refuse to install it over such paths.
protected_paths() { # protected_paths <path>... → the paths that lie in a protected folder (raw or physical path)
  local p phys d home="${CODEINTEL_TCC_HOME:-$HOME}"
  for p in "$@"; do
    [ -n "$p" ] || continue
    phys="$p"; [ -d "$p" ] && phys="$(cd "$p" && pwd -P)"
    for d in "$home/Desktop" "$home/Documents" "$home/Downloads" "$home/Library/Mobile Documents"; do
      case "$p/" in "$d"/*) echo "$p"; continue 2 ;; esac
      case "$phys/" in "$d"/*) echo "$p"; continue 2 ;; esac
    done
  done
}

step_watcher() {
  if [ "${CODEINTEL_WATCHER_ALLOW_PROTECTED:-0}" != 1 ]; then
    local blocked r repos=()
    while IFS= read -r r; do repos+=("$r"); done < <("$O/bin/projects.sh" watch | cut -f2)
    blocked="$(protected_paths "$O" "${repos[@]+"${repos[@]}"}")"
    if [ -n "$blocked" ]; then
      printf '[codeintel] ПОМИЛКА: watcher not installed — these paths are in folders macOS protects from background jobs (TCC):\n' >&2
      printf '%s\n' "$blocked" | sed 's/^/  /' >&2
      cat >&2 <<'MSG'
  launchd would start the watcher and macOS would stop it at once ("Operation not permitted", exit 126), so graph_info
  would report watcher_alive: false forever. Two ways out:
    1. (recommended) move the core / the checkout out of ~/Desktop, ~/Documents, ~/Downloads and iCloud Drive
       (e.g. to ~/Projects or ~/src), update repo_path in codeintel-projects.yaml, rerun ./install.sh watcher;
    2. (weaker: every bash script then reads all your files) System Settings → Privacy & Security → Full Disk Access →
       add /bin/bash, then CODEINTEL_WATCHER_ALLOW_PROTECTED=1 ./install.sh watcher
MSG
      exit 1
    fi
  fi
  local agents="${CODEINTEL_LAUNCH_AGENTS_DIR:-$HOME/Library/LaunchAgents}" launchctl="${CODEINTEL_LAUNCHCTL:-launchctl}"
  local plist="$agents/local.codeintel.reindex.plist" log="$O/.cache/reindex.log" path
  path="$(watcher_path)" || exit 1
  mkdir -p "$O/.cache" "$agents"
  cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.codeintel.reindex</string>
  <key>ProgramArguments</key><array><string>$O/bin/reindex-if-changed.sh</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$path</string>
    <key>CODEINTEL_DIR</key><string>$O</string>
  </dict>
  <key>StartInterval</key><integer>300</integer>
  <key>RunAtLoad</key><true/>
  <key>Nice</key><integer>10</integer>
  <key>LowPriorityIO</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$log</string>
  <key>StandardErrorPath</key><string>$log</string>
</dict></plist>
EOF
  local before=0; [ -f "$log" ] && before="$(wc -c < "$log" | tr -d ' ')"
  local mark="$O/.cache/.watcher-installed"; : > "$mark"
  "$launchctl" bootout "gui/$(id -u)/local.codeintel.reindex" >/dev/null 2>&1 || true
  "$launchctl" bootstrap "gui/$(id -u)" "$plist"
  say "watcher: launchd local.codeintel.reindex (кожні 5 хв, лог $log), PATH=$path"
  # RunAtLoad: wait (bounded, on state, not a fixed pause) for the first run to write status files or to finish its log
  local deadline=$(( $(date +%s) + ${CODEINTEL_WATCHER_WAIT:-90} )) fresh="" grew=""
  while [ "$(date +%s)" -le "$deadline" ]; do
    fresh="$(find "$O/.cache/graph-status" -name status.json -newer "$mark" 2>/dev/null | head -50 || true)"
    [ -n "$fresh" ] && break
    sleep 1
  done
  [ -f "$log" ] && [ "$(wc -c < "$log" | tr -d ' ')" -gt "$before" ] && grew=1
  local first_err=""
  [ -z "$grew" ] || first_err="$(tail -c "+$((before + 1))" "$log" | grep -m1 -E 'not found|not running|not permitted|ПОМИЛКА|error|Error|недоступн|не прочитано' || true)"
  rm -f "$mark"
  if [ -n "$fresh" ]; then
    say "watcher_alive: true — the first run wrote status for $(printf '%s\n' "$fresh" | wc -l | tr -d ' ') project(s)"
    [ -z "$first_err" ] || say "watcher: first error in the log: $first_err"
  elif [ -n "$grew" ] && [ -z "$first_err" ]; then   # running, e.g. a first reindex that takes minutes: not a failure
    say "watcher: the first run is still going (no status yet after ${CODEINTEL_WATCHER_WAIT:-90} s); watcher_alive turns true when it ends — tail -f $log"
  else
    say "watcher_alive: false — no status within ${CODEINTEL_WATCHER_WAIT:-90} s (log $log)"
    [ -z "$first_err" ] || say "watcher: first error in the log: $first_err"
    die "watcher did not run cleanly — see $log and: $launchctl print gui/$(id -u)/local.codeintel.reindex"
  fi
}

steps=("$@"); [ ${#steps[@]} -gt 0 ] || steps=(images services proxy mcp links watcher)
for s in "${steps[@]}"; do
  case "$s" in
    images|services|proxy|mcp|links|agents|watcher) "step_$s" ;;
    render-site) ensure_proxy_token; render_site ;;   # для перевірки сніппета поза dev-proxy
    *) die "невідомий крок: $s" ;;
  esac
done
