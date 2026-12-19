#!/usr/bin/env bash
# Run the rules runner of a project: services/rules/runner.sh <project> [runner args...]
# Runners are project-specific and live in the private overlay: $CODEINTEL_PRIVATE_DIR/rules/runners/<project>.sh
set -euo pipefail
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"; export CODEINTEL_DIR="$O"
PRIV="${CODEINTEL_PRIVATE_DIR:-$([ -d "$O/private" ] && echo "$O/private" || echo "$(cd "$O/.." && pwd)/codeintel-private")}"; export CODEINTEL_PRIVATE_DIR="$PRIV"
p="${1:?usage: runner.sh <project> [args...]}"; shift
r="$PRIV/rules/runners/$p.sh"
[ -f "$r" ] || { echo "runner.sh: no runner $r (see examples/private/rules/runners/README.md)" >&2; exit 2; }
exec bash "$r" "$@"
