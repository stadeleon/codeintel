#!/usr/bin/env bash
# Import a project exported by bin/project-export.sh into THIS installation's private overlay and rules service.
#
#   bin/project-import.sh <file.tgz> --repo-path <checkout> [--catalogue-path <dir>] [--dry-run] [--force]
#                         [--take-shared] [--drop-example] [--no-rules | --rules-only] [--settings]
#
# 1. Overlay ($CODEINTEL_PRIVATE_DIR): the registry entry is merged into codeintel-projects.yaml (validated with the graph
#    service's registry checker before anything is written); the project's own files are added; installation-wide files are
#    added when absent and KEPT when yours differ; docs/libraries.txt gets the missing library lines. Placeholders
#    __CODEINTEL_<NAME>__ become this machine's paths (REPO_PATH from --repo-path, CATALOGUE_PATH from --catalogue-path or
#    your rules.yaml). An existing project key is refused unless --force (then its entry and its own files are replaced).
#    --take-shared overwrites installation-wide files that differ (an overlay fresh from examples/ differs in all of them).
#    --drop-example removes the example project(s) of <core>/examples/private still untouched in the overlay (an overlay
#    copied from examples/ has `demo`, whose repo does not exist): its registry entry (and `default:`), its unchanged
#    files (projects/<k>/, rules/mappings/<k>.yaml, rules/runners/<k>.sh) and its unchanged work log entry. Without it the
#    plan names such a project. --dry-run prints the plan and the diffs and writes nothing.
# 2. Rules service (RULES_URL, default http://rules.codeintel.localhost): settings, exceptions and stack decisions through
#    the owner-authorised path — the owner key (secrets.env) goes ONLY in a mode-600 header file to /api/owner-ticket, the
#    one-time ticket in a mode-600 body file to /api/owner-login, the session cookie in a mode-600 jar; never argv, never
#    output; the session is closed at the end. Settings that discovery set at export time are skipped unless --settings
#    (this installation's discovery derives them). When the service does not know the project yet (it reads the registry
#    when it starts), the step is deferred: start the services, then run again with --rules-only.
# 1b. Rules catalogue: when the archive carries a catalogue bundle (export --with-catalogue) and --catalogue-path names an
#    absent or empty directory, the catalogue is cloned there from the bundle (its branch, checked out at the manifest commit,
#    no remote). A checkout that already has that commit is left alone; any other non-empty directory is refused.
# Nothing is stopped or restarted. Exit 0 = done (or deferred), 1 = refused, 2 = usage or setup error.
set -euo pipefail
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"; export CODEINTEL_DIR="$O"
TRANSFER_NAME=project-import
. "$O/bin/lib.sh"
. "$O/bin/transfer-lib.sh"

tgz=""; repo=""; catalogue=""; dry=0; force=0; take=0; drop=0; rules=1; overlay=1; settings_flag=()
while [ $# -gt 0 ]; do
  case "$1" in
    --repo-path) repo="${2:?--repo-path needs a directory}"; shift 2 ;;
    --catalogue-path) catalogue="${2:?--catalogue-path needs a directory}"; shift 2 ;;
    --dry-run) dry=1; shift ;;
    --force) force=1; shift ;;
    --take-shared) take=1; shift ;;
    --drop-example) drop=1; shift ;;
    --no-rules) rules=0; shift ;;
    --rules-only) overlay=0; shift ;;
    --settings) settings_flag=(--settings); shift ;;
    -*) tdie "unknown argument $1" ;;
    *) [ -z "$tgz" ] || tdie "one archive only"; tgz="$1"; shift ;;
  esac
done
usage="usage: project-import.sh <file.tgz> --repo-path <checkout> [--catalogue-path <dir>] [--dry-run] [--force] [--take-shared] [--drop-example] [--no-rules|--rules-only] [--settings]"
[ -n "$tgz" ] && [ -f "$tgz" ] || tdie "$usage"
[ "$overlay" = 1 ] || [ "$rules" = 1 ] || tdie "--no-rules and --rules-only exclude each other"
if [ "$overlay" = 1 ]; then
  [ -n "$repo" ] || tdie "--repo-path is required (the checkout of the project on this machine)"
  case "$repo" in /*) ;; *) tdie "--repo-path must be absolute" ;; esac
  [ -d "$repo" ] || tdie "--repo-path $repo does not exist"
  [ -e "$repo/.git" ] || tsay "warning: $repo has no .git — the graph and rules services mount <repo>/.git"
  repo="$(realdir "$repo")"
fi
if [ -n "$catalogue" ]; then   # may not exist yet: the archive's catalogue bundle is restored there
  case "$catalogue" in /*) ;; *) tdie "--catalogue-path must be absolute" ;; esac
  [ -d "$(dirname "$catalogue")" ] || tdie "--catalogue-path: no directory $(dirname "$catalogue")"
  catalogue="$(realdir "$(dirname "$catalogue")")/$(basename "$catalogue")"
fi
[ -d "$PRIV" ] || { [ "$dry" = 0 ] && mkdir -p "$PRIV"; } || tdie "no overlay directory $PRIV"
PRIV="$(realdir "$PRIV")"; O="$(realdir "$O")"
tgz="$(realdir "$(dirname "$tgz")")/$(basename "$tgz")"

mkdir -p "$O/.cache/transfer"
work="$(mktemp -d "$O/.cache/transfer/import.XXXXXX")"; chmod 700 "$work"
trap 'rm -rf "$work"' EXIT
PY_RO=("$(dirname "$tgz")"); PY_RW=("$work")

project="$(pyrun unpack --tgz "$tgz" --dest "$work/stage")" || tdie "the archive was refused" 1
tsay "archive of project $project ($(basename "$tgz"))"

# ---- 1. overlay ----------------------------------------------------------------------------------------------------
if [ "$overlay" = 1 ]; then
  args=(plan --core "$O" --priv "$PRIV" --stage "$work/stage" --repo-path "$repo" --home "$HOME")
  [ -z "$catalogue" ] || args+=(--catalogue-path "$catalogue")
  [ "$force" = 0 ] || args+=(--force)
  [ "$take" = 0 ] || args+=(--take-shared)
  [ "$drop" = 0 ] || args+=(--drop-example)
  if [ "$dry" = 1 ]; then
    PY_RO+=("$PRIV"); pyrun "${args[@]}" || tdie "the overlay import was refused (nothing written)" 1
  else
    PY_RW+=("$PRIV"); pyrun "${args[@]}" --apply || tdie "the overlay import was refused (nothing written)" 1
  fi
fi

# ---- 1b. rules catalogue from the bundle (after the overlay: a refused overlay writes nothing) ------------------
cat_sha="$(pyrun jget "$work/stage/codeintel-export/manifest.json" catalogue.sha 2>/dev/null || true)"
if [ -n "$cat_sha" ]; then
  cbr="$(pyrun jget "$work/stage/codeintel-export/manifest.json" catalogue.branch)"
  bundle="$work/stage/codeintel-export/catalogue/catalogue.bundle"
  GIT_RO=("$work")
  if [ -z "$catalogue" ]; then
    tsay "catalogue: the archive carries $cbr at $cat_sha — pass --catalogue-path <dir> to restore it"
  elif [ -e "$catalogue/.git" ]; then
    GIT_RO+=("$catalogue")
    gitx -C "$catalogue" cat-file -e "$cat_sha^{commit}" 2>/dev/null \
      || tdie "catalogue: $catalogue is a checkout without commit $cat_sha — fetch it from the bundle yourself (nothing changed)" 1
    tsay "catalogue: $catalogue already has $cat_sha"
  elif [ -e "$catalogue" ] && [ -n "$(ls -A "$catalogue")" ]; then
    tdie "catalogue: $catalogue exists, is not empty and not a git checkout — refusing to write into it" 1
  elif [ "$dry" = 1 ]; then
    tsay "catalogue: would restore $cbr at $cat_sha into $catalogue"
  else
    parent="$(dirname "$catalogue")"; GIT_RW=("$parent")
    gitx clone -q -b "$cbr" "$bundle" "$catalogue"
    gitx -C "$catalogue" remote remove origin
    head="$(gitx -C "$catalogue" rev-parse HEAD)"
    [ "$head" = "$cat_sha" ] || tdie "catalogue: restored HEAD $head is not $cat_sha" 1
    tsay "catalogue: restored $cbr at $cat_sha into $catalogue"
  fi
fi

# ---- 2. rules service ----------------------------------------------------------------------------------------------
rules_state="skipped (--no-rules)"
if [ "$rules" = 1 ] && [ ! -f "$work/stage/codeintel-export/rules/settings.json" ]; then
  rules_state="not in the archive (exported with --no-rules)"
elif [ "$rules" = 1 ]; then
  # a fresh install imports before ./install.sh proxy: then the rules step waits (--rules-only later); --rules-only is strict
  [ ! -f "$SECRETS" ] || load_secrets
  if [ -z "${CODEINTEL_PROXY_TOKEN:-}" ]; then
    [ "$overlay" = 1 ] || tdie "no CODEINTEL_PROXY_TOKEN in $SECRETS — ./install.sh proxy first" 1
    rules_state="DEFERRED: no proxy token yet (./install.sh proxy), then --rules-only"
  else
    url="${RULES_URL:-http://rules.codeintel.localhost}"
    hdr="$work/hdr"; agent_header "$hdr"
    get() { local c; c="$(curl -s -o "$2" -w '%{http_code}' --max-time 60 -H @"$hdr" "$url$1" || true)"; echo "${c:-000}"; }
    code="$(get "/api/projects/$project/settings" "$work/target.json")"
    case "$code" in
      200) ;;
      401|403) tdie "the rules service refused the agent key (HTTP $code) — is RULES_URL the service this secrets.env belongs to?" 1 ;;
      404) rules_state="DEFERRED: the rules service does not know $project yet (it reads the registry when it starts): services/rules/up.sh, then --rules-only" ;;
      *) rules_state="DEFERRED: the rules service is not reachable at $url (HTTP $code): start it, then --rules-only" ;;
    esac
    if [ "$code" = 200 ]; then
      get /api/catalogue "$work/catalogue.json" >/dev/null
      disc=()   # the latest discovery holds the current stack decisions: equal ones are not sent again
      if [ "$(get "/api/projects/$project/discoveries?limit=1" "$work/discoveries.json")" = 200 ] \
         && did="$(pyrun jget "$work/discoveries.json" discoveries.0.id)" \
         && [ "$(get "/api/projects/$project/discoveries/$did" "$work/discovery.json")" = 200 ]; then
        disc=(--discovery "$work/discovery.json")
      fi
      tsay "rules service plan:"
      pyrun rules-plan --stage "$work/stage" --catalogue "$work/catalogue.json" --target "$work/target.json" \
        --out "$work/rules" "${disc[@]+"${disc[@]}"}" "${settings_flag[@]+"${settings_flag[@]}"}" | sed 's/^/  /'
      todo="$(find "$work/rules" -name '*.json' 2>/dev/null | wc -l | tr -d ' ')"
      if [ "$dry" = 1 ]; then
        rules_state="dry run: $todo request(s) would be sent"
      elif [ "$todo" = 0 ]; then
        rules_state="nothing to change"
      else
        [ -n "${CODEINTEL_OWNER_TOKEN:-}" ] || tdie "no CODEINTEL_OWNER_TOKEN in secrets.env — services/rules/up.sh generates it" 1
        ohdr="$work/ohdr"; : > "$ohdr"; chmod 600 "$ohdr"
        printf 'Authorization: Bearer %s\n' "$CODEINTEL_OWNER_TOKEN" > "$ohdr"
        code="$(curl -s -o "$work/ticket.json" -w '%{http_code}' --max-time 20 -X POST -H @"$ohdr" "$url/api/owner-ticket" || true)"
        rm -f "$ohdr"
        [ "$code" = 200 ] || tdie "the rules service gave no owner ticket (HTTP ${code:-000}) — does secrets.env hold the key it was started with?" 1
        ticket="$(pyrun jget "$work/ticket.json" ticket)" || tdie "no ticket in the answer" 1
        body="$work/login.json"; : > "$body"; chmod 600 "$body"; printf '{"ticket":"%s"}' "$ticket" > "$body"; unset ticket
        jar="$work/jar"; : > "$jar"; chmod 600 "$jar"
        code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 -c "$jar" -H @"$hdr" -H 'Content-Type: application/json' \
          --data @"$body" "$url/api/owner-login" || true)"
        rm -f "$body" "$work/ticket.json"
        [ "$code" = 200 ] || tdie "owner login failed (HTTP ${code:-000})" 1
        send() { # send <method> <path> <body file> → HTTP code; the answer goes to $work/answer
          local c; c="$(curl -s -o "$work/answer" -w '%{http_code}' --max-time 60 -X "$1" -b "$jar" -H @"$hdr" \
            -H 'Content-Type: application/json' --data @"$3" "$url$2" || true)"; echo "${c:-000}"; }
        ok=0; failed=0
        report() { # report <what> <code>
          if [ "$2" = 200 ]; then ok=$((ok + 1)); tsay "  $1: ok"
          else failed=$((failed + 1)); tsay "  $1: HTTP $2 $(head -c 300 "$work/answer" 2>/dev/null | tr '\n' ' ')"; fi; }
        [ ! -f "$work/rules/settings.json" ] || report "settings" "$(send PUT "/api/projects/$project/settings" "$work/rules/settings.json")"
        for f in "$work"/rules/override-*.json; do
          [ -f "$f" ] || continue
          report "exception $(basename "$f" .json)" "$(send POST "/api/projects/$project/overrides" "$f")"
        done
        for f in "$work"/rules/decision-*.json; do
          [ -f "$f" ] || continue
          report "stack decision $(cat "${f%.json}.path")" "$(send POST "/api/projects/$project/stack/$(cat "${f%.json}.path")/decision" "$f")"
        done
        curl -s -o /dev/null --max-time 20 -X POST -b "$jar" -H @"$hdr" "$url/api/owner-logout" || true
        rm -f "$jar"
        rules_state="sent: $ok ok, $failed failed"
        [ "$failed" = 0 ] || { tsay "rules service: $rules_state"; exit 1; }
      fi
    fi
    rm -f "$hdr"
  fi
fi
tsay "rules service: $rules_state"

# ---- next steps ----------------------------------------------------------------------------------------------------
[ "$dry" = 0 ] || { tsay "dry run: nothing was written"; exit 0; }
cat <<EOF

Next, on this machine (from $O):
  bin/projects.sh check                               # the registry with $project validates
  services/graph/up.sh                                # mounts <repo>/.git of every registry project
  services/graph/reindex.sh --project $project        # the first graph of $project
  services/serena/up.sh                               # the Serena mirror of the new checkout
  services/docs/index.sh                              # library docs and $project-docs
  services/rules/up.sh                                # the rules service learns the new project (registry, mappings)
  services/rules/import-catalogue.sh                  # imports the catalogue's HEAD (rules.yaml catalogue.path) if not yet
  bin/project-import.sh $(basename "$tgz") --rules-only   # settings, exceptions, stack decisions (if deferred above)
  ./install.sh links                                  # AGENTS.local.md / CLAUDE.local.md in the checkout
  MCP_PROJECTS="${repo:-<checkout>}" ./install.sh mcp   # MCP servers for that checkout
  bin/status.sh
The overlay is yours to commit: git -C $PRIV status
EOF
