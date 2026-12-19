#!/usr/bin/env bash
# One command from a fresh clone to a working codeintel. Idempotent: run it again at any time; it only does what is
# missing and says what it did, skipped or could not do. It never stops a service, never removes a container, a volume
# or data, and never prints a token.
#
#   ./setup.sh [options]
#     --dry-run              say what would be done; change nothing (read-only probes still run)
#     --private-repo <src>   clone the private overlay into ./private when it is absent (a git URL or a local path)
#     --create-dev-proxy     no dev-proxy directory: copy examples/dev-proxy there and start it
#     --write-shell-env      append `export CODEINTEL_DIR=…` to your shell's startup file (otherwise the line is printed)
#     --links                AGENTS.local.md / CLAUDE.local.md symlinks in the registry's repositories (install.sh links)
#     --watcher              launchd watcher that reindexes a project when its branch moves (macOS; install.sh watcher)
#     --mcp                  register the MCP servers in Claude Code for the repositories in MCP_PROJECTS (required)
#     --git-hook             install the core's pre-push hook (only the cleaned `public` branch can be pushed)
#     --skip-seed            do not index anything, even when the data is absent
#
# Steps: prerequisites -> shell env -> private overlay (none: public-only mode, services are not started) -> secrets.env
# and keys -> network codeintel-net -> dev-proxy -> guard images -> services (./up.sh, one compose project) -> health ->
# proxy snippet (install.sh proxy: validate + reload, no restart) -> first data only where absent (graph reindex per
# project, docs index, rules catalogue import; Serena is seeded by up.sh) -> opt-in links / watcher / mcp / git hook ->
# self-check of every MCP endpoint through the proxy (200 with the token, 403 without) and of the portal (its health page;
# a browser without login is sent to the login) -> summary. The portal password (CODEINTEL_PORTAL_PASSWORD) is generated
# into secrets.env when absent; setup names the file and the variable, never the value.
set -uo pipefail
O="$(cd "$(dirname "$0")" && pwd)"
export CODEINTEL_DIR_SHELL="${CODEINTEL_DIR:-}"   # what the user's shell had, before we set it for our children
export CODEINTEL_DIR="$O"
# shellcheck source=bin/lib.sh
. "$O/bin/lib.sh"
set +e   # lib.sh sets -e; this script collects failures itself and reports them in the summary

MCP_CALL="${CODEINTEL_MCP_CALL:-$O/bin/mcp-call.sh}"
HEALTH_WAIT="${CODEINTEL_HEALTH_WAIT:-180}"
dry=0 private_repo="" create_proxy=0 write_env=0 links=0 watcher=0 mcp=0 hook=0 seed=1
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) dry=1 ;; --private-repo) private_repo="${2:?--private-repo needs a git URL or path}"; shift ;;
    --create-dev-proxy) create_proxy=1 ;; --write-shell-env) write_env=1 ;; --links) links=1 ;; --watcher) watcher=1 ;;
    --mcp) mcp=1 ;; --git-hook) hook=1 ;; --skip-seed) seed=0 ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) die "unknown option $1 (--help)" ;;
  esac
  shift
done

DONE=() SKIPPED=() FAILED=() WARNED=()
step() { printf '\n[setup] == %s\n' "$*"; }
done_() { DONE+=("$1"); say "done: $1"; }
skip()  { SKIPPED+=("$1"); say "skipped: $1"; }
warn()  { WARNED+=("$1"); say "WARNING: $1"; }   # does not fail the run
fail()  { FAILED+=("$1"); printf '[codeintel] FAILED: %s\n' "$1" >&2; }
# act <what> <command...>: run a changing command, or only name it in --dry-run
act() {
  local what="$1"; shift
  if [ $dry = 1 ]; then DONE+=("(dry-run) $what"); say "would: $what"; return 0; fi
  if "$@"; then done_ "$what"; else fail "$what"; return 1; fi
}
summary() {
  printf '\n[setup] == summary%s\n' "$([ $dry = 1 ] && echo ' (dry run: nothing was changed)')"
  local x
  for x in "${DONE[@]+"${DONE[@]}"}"; do printf '  done     %s\n' "$x"; done
  for x in "${SKIPPED[@]+"${SKIPPED[@]}"}"; do printf '  skipped  %s\n' "$x"; done
  for x in "${WARNED[@]+"${WARNED[@]}"}"; do printf '  warning  %s\n' "$x"; done
  for x in "${FAILED[@]+"${FAILED[@]}"}"; do printf '  FAILED   %s\n' "$x"; done
  [ ${#FAILED[@]} -eq 0 ]
}
finish() { summary; exit $?; }

# ---------------------------------------------------------------------------------------------------------------- 1
step "prerequisites"
command -v docker >/dev/null 2>&1 || { fail "docker not found on PATH (Docker Desktop, OrbStack or Docker Engine)"; finish; }
docker info >/dev/null 2>&1 || { fail "docker is installed but not running — start Docker Desktop / OrbStack"; finish; }
cv="$(docker compose version --short 2>/dev/null | sed 's/^v//')"
case "$cv" in
  "") fail "docker compose (v2) not available"; finish ;;
  1.*|2.[0-9].*|2.1[0-9].*) fail "docker compose $cv is too old: include needs 2.20 or newer"; finish ;;
  *) say "docker running, compose $cv" ;;
esac
for t in curl openssl; do command -v "$t" >/dev/null 2>&1 || { fail "$t not found (required)"; finish; }; done
for t in rsync make jq; do command -v "$t" >/dev/null 2>&1 || say "note: $t not found — needed by the guards (make codeintel-guards) and rules runners, not by the services"; done

# ---------------------------------------------------------------------------------------------------------------- 2
step "shell environment"
case "${SHELL:-}" in */zsh) rc="$HOME/.zshenv" ;; */bash) rc="$HOME/.bashrc" ;; *) rc="$HOME/.profile" ;; esac
line="export CODEINTEL_DIR=$O"
if [ "$CODEINTEL_DIR_SHELL" = "$O" ]; then skip "CODEINTEL_DIR already set to this checkout"
elif [ -f "$rc" ] && grep -qxF "$line" "$rc"; then skip "CODEINTEL_DIR already in $rc (open a new shell)"
elif [ $write_env = 1 ]; then act "append '$line' to $rc" sh -c 'printf "\n# codeintel\n%s\n" "$1" >> "$2"' _ "$line" "$rc"
else skip "CODEINTEL_DIR not in your shell — add this line to $rc (or rerun with --write-shell-env): $line"; fi

# ---------------------------------------------------------------------------------------------------------------- 3
step "private overlay"
public_only=0
if [ -d "$CODEINTEL_PRIVATE_DIR" ]; then skip "private overlay present: $CODEINTEL_PRIVATE_DIR"
elif [ -n "$private_repo" ]; then
  dst="$O/private"; mounts=(-v "$O:$O"); ssh=()
  [ -d "$private_repo" ] && private_repo="$(cd "$private_repo" && pwd)" && mounts+=(-v "$private_repo:$private_repo:ro")
  case "$private_repo" in *@*:*|ssh://*) [ -d "$HOME/.ssh" ] && ssh=(-v "$HOME/.ssh:/root/.ssh:ro") ;; esac
  act "clone the private overlay into $dst" docker run --rm "${mounts[@]}" "${ssh[@]+"${ssh[@]}"}" --entrypoint sh alpine/git:v2.47.2 \
    -c 'git config --global --add safe.directory "*"; git clone -q "$1" "$2"' _ "$private_repo" "$dst" \
    && { CODEINTEL_PRIVATE_DIR="$dst"; PRIV="$dst"; export CODEINTEL_PRIVATE_DIR; }
  if [ ! -d "$dst" ]; then
    public_only=1
    [ $dry = 0 ] || skip "the steps that need the overlay are not planned: it is not cloned in a dry run"
  fi
else
  public_only=1
  skip "no private overlay ($CODEINTEL_PRIVATE_DIR): PUBLIC-ONLY mode — the services need a project registry. Start one with
           cp -R $O/examples/private $O/private   (then edit codeintel-projects.yaml, bin/projects.sh check)
         or rerun with --private-repo <your overlay repository>"
fi
if [ $public_only = 0 ] && [ -d "$CODEINTEL_PRIVATE_DIR" ]; then
  if "$O/bin/projects.sh" check >/dev/null; then say "registry valid: $("$O/bin/projects.sh" names | tr '\n' ' ')"
  else fail "project registry invalid (bin/projects.sh check names the field)"; public_only=1; fi
fi

# ---------------------------------------------------------------------------------------------------------------- 4
step "secrets"
if [ -f "$SECRETS" ] && grep -q '^CODEINTEL_PROXY_TOKEN=.' "$SECRETS" && grep -q '^CODEINTEL_OWNER_TOKEN=.' "$SECRETS"; then
  skip "secrets.env has the proxy token and the owner key"
else
  act "secrets.env (mode 600) with a generated proxy token and owner key" bash -c '. "$1/bin/lib.sh"; ensure_proxy_token >/dev/null; ensure_owner_token >/dev/null' _ "$O"
fi
# the human password of the portal login (https://codeintel.localhost): yours if you put one there, else a random one;
# setup says WHERE it is, never the value
if [ -f "$SECRETS" ] && grep -q '^CODEINTEL_PORTAL_PASSWORD=.' "$SECRETS"; then
  skip "secrets.env has the portal password (CODEINTEL_PORTAL_PASSWORD)"
else
  act "portal password generated into $SECRETS as CODEINTEL_PORTAL_PASSWORD (read it there to sign in at https://codeintel.localhost)" \
    bash -c '. "$1/bin/lib.sh"; ensure_portal_password >/dev/null' _ "$O"
fi
if [ -f "$SECRETS" ] && grep -q '^CONTEXT7_API_KEY=.' "$SECRETS"; then :; else
  say "note: optional cloud docs fallback — put CONTEXT7_API_KEY=<key> into $SECRETS (never commit it)"; fi
if [ $public_only = 0 ] && [ -f "$PRIV/worklog/projects.yaml" ]; then
  for f in $(sed -n 's/^[[:space:]]*secrets:[[:space:]]*\([^[:space:]#]*\).*/\1/p' "$PRIV/worklog/projects.yaml"); do
    [ -f "$O/services/worklog/secrets/$f" ] \
      || say "note: Jira credentials for the work log: put JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN into $O/services/worklog/secrets/$f (mode 600)"
  done
fi

# ---------------------------------------------------------------------------------------------------------------- 5
step "network and dev-proxy"
if docker network inspect codeintel-net >/dev/null 2>&1; then skip "network codeintel-net exists"
else act "network codeintel-net" sh -c 'docker network create --label codeintel=1 codeintel-net >/dev/null'; fi
if [ -n "$(docker ps -q --filter name='^dev-proxy$' --filter status=running)" ]; then skip "dev-proxy running ($DEV_PROXY_DIR)"
elif [ -f "$DEV_PROXY_DIR/compose.yaml" ]; then act "start dev-proxy from $DEV_PROXY_DIR" docker compose --project-directory "$DEV_PROXY_DIR" up -d
elif [ $create_proxy = 1 ]; then
  act "dev-proxy: copy examples/dev-proxy to $DEV_PROXY_DIR and start it" sh -c \
    'mkdir -p "$(dirname "$2")" && cp -R "$1/examples/dev-proxy" "$2" && docker compose --project-directory "$2" up -d' _ "$O" "$DEV_PROXY_DIR"
else
  fail "no dev-proxy: neither a running container nor $DEV_PROXY_DIR/compose.yaml — rerun with --create-dev-proxy, or set CODEINTEL_DEV_PROXY_DIR to yours"
fi

if [ $public_only = 1 ] || [ ${#FAILED[@]} -gt 0 ]; then
  [ $public_only = 1 ] && skip "services, first data, proxy snippet, links, watcher, self-check (public-only mode)"
  finish
fi

# ---------------------------------------------------------------------------------------------------------------- 6
step "images and services"
act "guard images (install.sh images)" "$O/install.sh" images
legacy=""
for p in codeintel-docs codeintel-graph codeintel-serena codeintel-worklog codeintel-rules; do
  [ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$p")" ] || legacy="$legacy $p"
done
if [ -n "$legacy" ]; then
  skip "services: this installation still runs the old per-service projects ($legacy ) — left as they are; switch over first (README, 'One compose project')"
else
  act "services: one compose project codeintel (./up.sh; builds, creates missing volumes, seeds Serena)" "$O/up.sh"
fi
if [ $dry = 0 ]; then
  deadline=$(( $(date +%s) + HEALTH_WAIT ))
  for c in codeintel-graph codeintel-rules codeintel-worklog codeintel-portal; do
    st=""
    while [ "$(date +%s)" -le "$deadline" ]; do
      st="$(docker inspect -f '{{.State.Health.Status}}' "$c" 2>/dev/null)"; [ "$st" = healthy ] && break; sleep 2
    done
    if [ "$st" = healthy ]; then say "$c healthy"; else fail "$c not healthy after ${HEALTH_WAIT}s (state: ${st:-absent}; docker logs $c)"; fi
  done
  for c in codeintel-docs codeintel-serena codeintel-serena-caddy codeintel-serena-sync; do
    if [ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null)" = true ]; then say "$c running"; else fail "$c not running"; fi
  done
fi

# ---------------------------------------------------------------------------------------------------------------- 7
step "proxy snippet"
act "dev-proxy snippet *.codeintel.localhost (install.sh proxy: validate + reload, no restart)" "$O/install.sh" proxy

# ---------------------------------------------------------------------------------------------------------------- 8
step "first data (only where absent)"
# probe <host> <params>: the answer goes to ANSWER (a variable, not a pipe: `grep -q` on a pipe stops reading early, the
# writer gets SIGPIPE and under pipefail a present index reads as absent). No JSON-RPC answer at all -> 1: the state is
# unknown and nothing is seeded (an index run on a service that did not answer could replace existing data).
probe() {
  ANSWER="$("$MCP_CALL" "$1" tools/call "$2" 2>/dev/null)"
  case "$ANSWER" in *'"result"'*|*'"error"'*) return 0 ;; *) fail "$1 did not answer through the proxy: its data state is unknown, not seeded"; return 1 ;; esac
}
if [ $seed = 0 ]; then skip "first data (--skip-seed)"
else
  for p in $("$O/bin/projects.sh" names); do
    probe graph "{\"name\":\"graph_info\",\"arguments\":{\"project\":\"$p\"}}" || continue
    case "$ANSWER" in
      *'no graph built yet'*) act "graph of $p (reindex.sh --project $p; minutes)" "$O/services/graph/reindex.sh" --project "$p" ;;
      *) skip "graph of $p exists" ;;
    esac
  done
  if probe docs '{"name":"list_libraries","arguments":{}}'; then
    case "$ANSWER" in
      *'- '[A-Za-z0-9]*) skip "docs index has libraries" ;;
      *) act "docs index (services/docs/index.sh; libraries.txt + project docs)" "$O/services/docs/index.sh" ;;
    esac
  fi
  first="$("$O/bin/projects.sh" names | head -1)"
  if ! probe rules "{\"name\":\"catalogue_info\",\"arguments\":{\"project\":\"$first\"}}"; then :
  elif case "$ANSWER" in *'\"latest\": '[0-9]*) true ;; *) false ;; esac; then
    skip "rules catalogue imported"
  else
    cat_path="$(sed -n 's/^[[:space:]]*path:[[:space:]]*\([^[:space:]#]*\).*/\1/p' "$PRIV/rules/rules.yaml" 2>/dev/null | head -1)"
    if [ -n "$cat_path" ] && [ -d "$cat_path" ]; then act "rules catalogue import ($cat_path)" "$O/services/rules/import-catalogue.sh"
    else skip "rules catalogue: no catalogue directory (rules.yaml catalogue.path) — the service runs without rules until it is imported"; fi
  fi
fi

# ---------------------------------------------------------------------------------------------------------------- 9
step "opt-in: links, watcher, MCP, git hook"
if [ $links = 1 ]; then act "agent-layer symlinks in the registry's repositories (install.sh links)" "$O/install.sh" links
else skip "links into consumer repositories (--links)"; fi
if [ $watcher = 1 ]; then
  if [ "$(uname -s)" = Darwin ]; then act "launchd watcher (install.sh watcher)" "$O/install.sh" watcher
  else skip "watcher: not macOS — run bin/reindex-if-changed.sh from cron or a systemd timer every 5 minutes"; fi
else skip "watcher (--watcher)"; fi
if [ $mcp = 1 ]; then
  if [ -z "${MCP_PROJECTS:-}" ]; then fail "--mcp needs MCP_PROJECTS=<repo paths>: without it install.sh mcp registers in every repository of the registry"
  else act "MCP servers in Claude Code for $MCP_PROJECTS (install.sh mcp)" "$O/install.sh" mcp; fi
else skip "MCP registration in Claude Code (--mcp with MCP_PROJECTS)"; fi
if [ $hook = 1 ]; then
  if [ "$(readlink "$O/.git/hooks/pre-push" 2>/dev/null)" = "../../bin/git-hooks/pre-push" ]; then skip "pre-push hook installed"
  elif [ -d "$O/.git" ]; then act "pre-push hook of the core" ln -sf ../../bin/git-hooks/pre-push "$O/.git/hooks/pre-push"
  else skip "pre-push hook: not a git checkout"; fi
else skip "pre-push hook (--git-hook)"; fi

# --------------------------------------------------------------------------------------------------------------- 10
step "self-check through the proxy"
if [ $dry = 1 ] && ! grep -q '^CODEINTEL_PROXY_TOKEN=.' "$SECRETS" 2>/dev/null; then skip "self-check (no token yet)"
else
  load_secrets
  for h in $HOSTS; do
    with="$(mcp_probe "$h" 1)"; without="$(mcp_probe "$h" 0)"
    if [ "$with" = 200 ] && [ "$without" = 403 ]; then say "$h.codeintel.localhost: 200 with the token, 403 without"
    elif [ $dry = 1 ]; then skip "$h.codeintel.localhost answers $with / $without (dry run: not set up yet)"
    else fail "$h.codeintel.localhost: $with with the token (want 200), $without without (want 403)"; fi
  done
  # the portal and the single sign-in: its health page answers, and a browser without a session is sent to the login
  health="$(portal_probe "http://codeintel.localhost/healthz")"
  browser="$(portal_probe "http://worklog.codeintel.localhost/" "text/html")"
  if [ "$health" = 200 ] && [ "$browser" = 302 ]; then say "codeintel.localhost: portal answers; a browser without login is sent to the login (302)"
  elif [ $dry = 1 ]; then skip "codeintel.localhost answers $health / $browser (dry run: not set up yet)"
  else fail "codeintel.localhost: /healthz $health (want 200), worklog page for a browser without login $browser (want 302)"; fi
fi
# the proxy's own logs: without the filter Caddy writes the agent key into its error entries (read-only check; the
# proxy file is the user's and is never edited here)
proxy_log_filter_state; pst=$?
case $pst in
  0) say "dev-proxy log filter: present ($DEV_PROXY_DIR/Caddyfile)" ;;
  1) warn "dev-proxy ($DEV_PROXY_DIR/Caddyfile) has no log filter for X-Codeintel-Token: Caddy writes the agent key into its error entries"
     proxy_log_filter_advice ;;
  *) say "dev-proxy log filter: not checked (no $DEV_PROXY_DIR/Caddyfile to read)" ;;
esac
finish
