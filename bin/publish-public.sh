#!/usr/bin/env bash
# Build the publishable tree of the core and refuse it on any denylist hit.
#
#   bin/publish-public.sh <target dir> [--ref <ref>] [--branch <name>]
#       export `git archive <ref>` (default HEAD: tracked files of that commit only — nothing untracked,
#       ignored or uncommitted) into <target dir> (must be empty or absent), then scan it. With --branch,
#       after a clean scan, also write a ONE-commit orphan branch <name> whose tree is exactly the export
#       (author/committer: PUBLISH_AUTHOR, default "stadeleon <stadeleon@users.noreply.github.com>").
#   bin/publish-public.sh --check <ref> [--since <sha>] [--tree-only]
#       scan the tree of <ref> AND every commit being published: each commit reachable from <ref> and not from
#       <sha> (all of them without --since) must have a clean tree and clean author, committer and message —
#       so a branch carrying private history is refused even when its last tree is clean (pre-push hook).
#       --tree-only: the tree of <ref> alone. Nothing is written.
#
# Denylist (case-insensitive extended regexes, one per line, # comments) — the installation's private words
# (project and company names, people, hosts, personal paths): $CODEINTEL_PRIVATE_DIR/publish-denylist.txt.
# It is REQUIRED: without it nothing is published. Built in: private key blocks and token-shaped strings.
# Secret VALUES of secrets.env and services/*/secrets/* (KEY=VALUE or whole lines, 8+ characters) are
# compared as fixed strings. File names are scanned too. Output: hit counts per pattern and the files —
# never a secret value. Exit 0 = clean, 1 = hits, 2 = usage or setup error.
set -euo pipefail
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
PRIV="${CODEINTEL_PRIVATE_DIR:-$([ -d "$O/private" ] && echo "$O/private" || echo "$(cd "$O/.." && pwd)/codeintel-private")}"
DENY="${PUBLISH_DENYLIST:-$PRIV/publish-denylist.txt}"
AUTHOR="${PUBLISH_AUTHOR:-stadeleon <stadeleon@users.noreply.github.com>}"
GIT_IMAGE="alpine/git:v2.47.2"
die() { echo "publish-public: $*" >&2; exit 2; }
. "$O/bin/scan-lib.sh"
g() { docker run --rm -i -v "$O:$O" -w "$O" \
  -e GIT_AUTHOR_NAME -e GIT_AUTHOR_EMAIL -e GIT_COMMITTER_NAME -e GIT_COMMITTER_EMAIL -e GIT_INDEX_FILE \
  "$GIT_IMAGE" -c safe.directory='*' "$@"; }

mode=build; target=""; ref=HEAD; branch=""; since=""; tree_only=0
case "${1:-}" in
  --check) mode=check; ref="${2:?--check needs a ref}"; shift 2 ;;
  ""|-*) die "usage: publish-public.sh <target dir> [--ref <ref>] [--branch <name>] | --check <ref>" ;;
  *) target="$1"; shift ;;
esac
while [ $# -gt 0 ]; do
  case "$1" in
    --ref) ref="${2:?}"; shift 2 ;;
    --branch) branch="${2:?}"; shift 2 ;;
    --since) since="${2:?}"; shift 2 ;;
    --tree-only) tree_only=1; shift ;;
    *) die "unknown argument $1" ;;
  esac
done
[ -f "$DENY" ] || die "no denylist $DENY — refusing to publish without one"

work="$(mktemp -d "${TMPDIR:-/tmp}/codeintel-publish.XXXXXX")"
trap 'rm -rf "$work"' EXIT
chmod 700 "$work"
sha="$(g rev-parse --verify "$ref^{commit}")" || die "unknown ref $ref"
if [ "$mode" = build ]; then
  [ ! -e "$target" ] || [ -z "$(ls -A "$target")" ] || die "$target is not empty"
  mkdir -p "$target"; tree="$(cd "$target" && pwd)"
else
  tree="$work/tree"; mkdir -p "$tree"
fi
g archive --format=tar "$sha" | tar -x -C "$tree"

# ---- patterns ------------------------------------------------------------------------------------------
pats="$work/patterns"   # label<TAB>regex
grep -vE '^[[:space:]]*(#|$)' "$DENY" | awk '{printf "%s\t%s\n", $0, $0}' > "$pats"
scan_builtin_patterns >> "$pats"   # bin/scan-lib.sh: token shapes (private keys, Atlassian, GitHub, OpenAI-style, Slack)

# secret values (never printed): KEY=VALUE values and bare lines of the secret files, 8+ characters
vals="$work/values"
scan_secret_values "$vals" "$O/secrets.env" "$O"/services/*/secrets/*

# ---- scan ----------------------------------------------------------------------------------------------
echo "publish-public: scanning $(cd "$tree" && find . -type f | wc -l | tr -d ' ') files of $sha"
scan_tree "$tree" "$pats" "$vals"
total=$SCAN_HITS
# ---- history: every commit that would be published (check mode) ---------------------------------------
if [ "$mode" = check ] && [ "$tree_only" = 0 ]; then
  for c in $(g rev-list "$sha" ${since:+"^$since"}); do
    meta="$work/meta"; g log -1 --format="%an%n%ae%n%cn%n%ce%n%B" "$c" > "$meta"
    while IFS=$'\t' read -r label rx; do
      if grep -qiE -- "$rx" "$meta"; then echo "  commit ${c:0:12}: author/committer/message matches $label"; total=$((total + 1)); fi
    done < "$pats"
    [ "$total" -eq 0 ] || break   # refused already: no need to scan the rest of the history
    if [ "$c" != "$sha" ] && ! "$0" --check "$c" --tree-only > "$work/sub.log" 2>&1; then
      echo "  commit ${c:0:12}: its tree has denylist hits"; total=$((total + 1))
    fi
  done
fi
if [ "$total" -ne 0 ]; then
  echo "publish-public: REFUSED — $total hit(s)" >&2
  exit 1
fi
echo "publish-public: clean"
[ "$mode" = build ] || exit 0

# ---- optional orphan branch with exactly this tree ------------------------------------------------------
if [ -n "$branch" ]; then
  case "$branch" in main|master) die "refusing to overwrite $branch";; esac
  name="${AUTHOR% <*}"; mail="${AUTHOR##*<}"; mail="${mail%>}"
  export GIT_AUTHOR_NAME="$name" GIT_AUTHOR_EMAIL="$mail" GIT_COMMITTER_NAME="$name" GIT_COMMITTER_EMAIL="$mail"
  t="$(g rev-parse "$sha^{tree}")"   # git archive of $sha IS this tree: commit it as is
  c="$(printf 'Initial public release\n' \
        | g commit-tree "$t")"
  g update-ref "refs/heads/$branch" "$c"
  echo "publish-public: branch $branch = $c (one commit, tree $t)"
fi
