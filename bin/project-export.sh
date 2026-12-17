#!/usr/bin/env bash
# Export ONE project of the private overlay as a tarball a colleague imports with bin/project-import.sh.
#
#   bin/project-export.sh <project> [--out <file.tgz>] [--no-rules] [--with-results]
#
# Inside (see bin/project_transfer.py for the layout): the registry entry as a standalone YAML document, the project's own
# overlay files (agent layer, rules mapping and runner, runtime readers), the installation-wide files it relies on (guards,
# Semgrep, codeintel.mk, rules.yaml, the common agent layer, its lines of docs/libraries.txt), the rules service's
# per-project data that is not derivable (settings, exceptions, stack decisions; --with-results adds the latest findings of
# the registry branch) and manifest.json (versions, commits, what is included and what is excluded and why).
# Host paths become placeholders __CODEINTEL_<NAME>__. The worklog is never exported.
#
# The rules data is read with GET requests and the agent key only (RULES_URL, default http://rules.codeintel.localhost);
# nothing is stopped, restarted or written in any service. --no-rules skips it (the manifest says so).
# Before the tarball is written its contents are scanned (bin/scan-lib.sh): token shapes, the values of secrets.env and
# services/*/secrets/*, and the values of secret-named variables of the project's .env* files. Any hit refuses the export;
# only counts and file names are printed. Exit 0 = written, 1 = refused, 2 = usage or setup error.
set -euo pipefail
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"; export CODEINTEL_DIR="$O"
TRANSFER_NAME=project-export
. "$O/bin/lib.sh"
. "$O/bin/scan-lib.sh"
. "$O/bin/transfer-lib.sh"

project=""; out=""; rules=1; results=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) out="${2:?--out needs a file}"; shift 2 ;;
    --no-rules) rules=0; shift ;;
    --with-results) results=1; shift ;;
    -*) tdie "unknown argument $1" ;;
    *) [ -z "$project" ] || tdie "one project only"; project="$1"; shift ;;
  esac
done
[ -n "$project" ] || tdie "usage: project-export.sh <project> [--out <file.tgz>] [--no-rules] [--with-results]"
[[ "$project" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || tdie "bad project key: $project"
PRIV="$(realdir "$PRIV")"; O="$(realdir "$O")"
[ -f "$PRIV/codeintel-projects.yaml" ] || tdie "no registry in $PRIV"
out="${out:-$PWD/codeintel-export-$project-$(date -u +%Y%m%dT%H%M%SZ).tgz}"
out_dir="$(realdir "$(dirname "$out")")" || tdie "no directory for $out"
out="$out_dir/$(basename "$out")"
[ ! -e "$out" ] || tdie "$out exists — refusing to overwrite"

mkdir -p "$O/.cache/transfer"
work="$(mktemp -d "$O/.cache/transfer/export.XXXXXX")"; chmod 700 "$work"
trap 'rm -rf "$work"' EXIT
PY_RO=("$PRIV"); PY_RW=("$work" "$out_dir")

info="$(pyrun info --priv "$PRIV" --project "$project")" || tdie "project $project is not in the registry" 1
branch="${info%%$'\t'*}"; repo="${info#*$'\t'}"

# ---- the rules service: GET only, agent key in a header file -----------------------------------------------------
raw_arg=()
if [ "$rules" = 1 ]; then
  load_secrets
  [ -n "${CODEINTEL_PROXY_TOKEN:-}" ] || tdie "no CODEINTEL_PROXY_TOKEN in secrets.env (or pass --no-rules)"
  url="${RULES_URL:-http://rules.codeintel.localhost}"
  mkdir -m 700 "$work/raw"; hdr="$work/hdr"; agent_header "$hdr"
  get() { # get <path> <out file> → HTTP code
    local c; c="$(curl -s -o "$2" -w '%{http_code}' --max-time 60 -H @"$hdr" "$url$1" || true)"; echo "${c:-000}"; }
  code="$(get "/api/projects/$project/settings" "$work/raw/settings.json")"
  case "$code" in
    200) ;;
    404) tdie "the rules service does not know project $project (HTTP 404) — pass --no-rules to export without its data" 1 ;;
    *) tdie "the rules service answered HTTP $code for the settings of $project — is it up (bin/status.sh)? or pass --no-rules" 1 ;;
  esac
  code="$(get "/api/projects/$project/discoveries?limit=1" "$work/raw/discoveries.json")"
  if [ "$code" = 200 ] && did="$(pyrun jget "$work/raw/discoveries.json" discoveries.0.id)"; then
    code="$(get "/api/projects/$project/discoveries/$did" "$work/raw/discovery.json")"
    [ "$code" = 200 ] || tdie "discovery $did of $project: HTTP $code" 1
  fi
  if [ "$results" = 1 ]; then
    code="$(get "/api/projects/$project/findings?branch=$branch" "$work/raw/findings.json")"
    [ "$code" = 200 ] || tdie "findings of $project on $branch: HTTP $code" 1
  fi
  rm -f "$hdr"
  raw_arg=(--rules-raw "$work/raw")
fi

# ---- versions ------------------------------------------------------------------------------------------------------
printf '{"core":%s,"overlay":%s}\n' "$(git_state "$O")" "$(git_state "$PRIV")" > "$work/meta.json"

# ---- stage, scan, pack ---------------------------------------------------------------------------------------------
pyrun export --core "$O" --priv "$PRIV" --project "$project" --stage "$work/stage" --meta "$work/meta.json" \
  --home "$HOME" "${raw_arg[@]+"${raw_arg[@]}"}" || tdie "staging refused" 1

pats="$work/patterns"; vals="$work/values"
scan_builtin_patterns > "$pats"
# a secret-named variable assigned a literal value of 16+ characters (KEY=…, KEY: …), e.g. a pasted .env line
printf '%s\t%s\n' "secret assignment" \
  '(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY)[A-Z0-9_]*["'"'"']?[[:space:]]*[:=][[:space:]]*["'"'"']?[A-Za-z0-9+/_.=-]{16,}' >> "$pats"
scan_secret_values "$vals" "$O/secrets.env" "$O"/services/*/secrets/*
envs=()
if [ -d "$repo" ]; then
  for f in "$repo"/.env "$repo"/.env.* "$repo"/*/.env "$repo"/*/.env.*; do
    case "$f" in *.example|*.sample|*.template) continue ;; esac
    [ -f "$f" ] && envs+=("$f")
  done
fi
scan_named_secret_values "$vals" "${envs[@]+"${envs[@]}"}"
tsay "scanning $(find "$work/stage" -type f | wc -l | tr -d ' ') staged files (secret values from secrets.env, services/*/secrets/* and ${#envs[@]} .env file(s) of the project)"
scan_tree "$work/stage" "$pats" "$vals"
[ "$SCAN_HITS" -eq 0 ] || tdie "REFUSED — $SCAN_HITS secret hit(s) in the staged files; nothing written" 1
rm -f "$vals"

res="$(pyrun pack --stage "$work/stage" --out "$out")"
size="$(printf '%s' "$res" | cut -f2)"; sum="$(printf '%s' "$res" | cut -f3)"
tsay "written $out ($size bytes, sha256 $sum)"
tsay "import on the other machine: bin/project-import.sh $(basename "$out") --repo-path <checkout of $project> --dry-run"
