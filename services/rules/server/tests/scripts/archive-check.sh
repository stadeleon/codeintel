#!/bin/sh
# Runs the test suite of the rules service on `git archive <ref>`: the COMMITTED state of the overlay and nothing else.
#
# Why: a fixture that exists only in the working tree (here: the *.log captures of the guard reports, hidden by the
# overlay's `*.log` ignore rule unless the fixture folder carries its own .gitignore) passes in the working tree and fails
# on a clean checkout.  This check unpacks the ref into a throw-away directory and runs the suite there.
#
#   archive-check.sh <ref>                           full run (the archive's run-tests.sh: Python, JS, scripts)
#   archive-check.sh <ref> <command> [args...]       another entry point of the archive, relative to services/rules, e.g.
#                                                    `server/tests/scripts/run.sh -p test_codeintel_mk.py`
#   ARCHIVE_CHECK_COMMAND="<command> [args]"         the same, from the environment (so run-tests.sh --from-archive <ref> can
#                                                    be narrowed too); an explicit command wins
#
# Exit code: the exit code of the run; 2 for a missing ref or a broken archive (nothing is run).  The directory is
# removed on every exit path, also after a failure or a signal.  Needs git, tar and docker (the run's own needs).
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
OVERLAY="${RULES_OVERLAY_DIR:-$(cd "$HERE/../../../../.." && pwd)}"
[ $# -ge 1 ] || { echo "usage: archive-check.sh <ref> [command [args...]]" >&2; exit 2; }
REF="$1"; shift
if [ $# -eq 0 ] && [ -n "${ARCHIVE_CHECK_COMMAND:-}" ]; then
  # shellcheck disable=SC2086  # the variable is a command line on purpose
  set -- $ARCHIVE_CHECK_COMMAND
fi
[ $# -gt 0 ] || set -- run-tests.sh
COMMIT="$(git -C "$OVERLAY" rev-parse --verify --quiet "$REF^{commit}")" || { echo "archive-check: no such ref: $REF" >&2; exit 2; }
TMP="$(mktemp -d)" || { echo "archive-check: cannot create a temporary directory" >&2; exit 2; }
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
git -C "$OVERLAY" archive --format=tar "$COMMIT" | tar -x -C "$TMP" || { echo "archive-check: git archive $REF failed" >&2; exit 2; }
CMD="$TMP/services/rules/$1"; shift
[ -f "$CMD" ] || { echo "archive-check: $CMD is not in the archive of $REF" >&2; exit 2; }
echo "archive-check: $REF ($(printf %s "$COMMIT" | cut -c1-9)) unpacked into a clean directory; running ${CMD#"$TMP/services/rules/"} $*"
ARCHIVE_CHECK_RUNNING=1 sh "$CMD" "$@"
