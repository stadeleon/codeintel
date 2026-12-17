#!/bin/sh
# Self-test of archive-check.sh and `run-tests.sh --from-archive <ref>`: the check must be able to FAIL.
# NOTE: it creates a temporary ref (refs/codeintel-selftest/...) and a few git objects in the repository it is run FROM,
# and removes the ref on exit (the objects stay until `git gc`). Run it from the overlay worktree under test, never from the
# live ~/.config/codeintel checkout.
#
#   1. a ref with the guard-report fixtures intact is green (the narrow command: the codeintel.mk tests only);
#   2. RED CONTROL: the same tree without services/rules/server/tests/testdata/reports/demo/.gitignore and its *.log captures is red (the *.log
#      fixtures are then ignored by git archive, as on a clean checkout), and the output names the runner test that failed;
#   3. the temporary directory is gone after the green run, after the red run and after a missing ref;
#   4. a missing ref exits 2 and runs nothing;
#   5. `run-tests.sh --from-archive <ref>` takes the same road: the same verdicts, the same exit codes.
# The control ref is built with git plumbing in a private index: no branch is switched, no file of the working tree is
# touched, and the ref is deleted on exit.  Exit code: 0 pass, 1 fail; skipped (visibly) without docker or git history.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
RULES="$(cd "$HERE/../.." && cd .. && pwd)"
OVERLAY="${RULES_OVERLAY_DIR:-$(cd "$RULES/../.." && pwd)}"
[ -z "${ARCHIVE_CHECK_RUNNING:-}" ] || { echo "SKIP: archive-check-selftest — already inside an archive run"; exit 0; }
command -v docker >/dev/null 2>&1 || { echo "SKIP: archive-check-selftest — no docker"; exit 0; }
git -C "$OVERLAY" rev-parse --git-dir >/dev/null 2>&1 || { echo "SKIP: archive-check-selftest — not a git checkout"; exit 0; }
FIXTURE_IGNORE="services/rules/server/tests/testdata/reports/demo/.gitignore"
NARROW="server/tests/scripts/run.sh -p test_codeintel_mk.py"
BASE_REF="${ARCHIVE_CHECK_BASE_REF:-HEAD}"
SCRATCH="$(mktemp -d)"
CONTROL_REF="refs/codeintel-selftest/no-fixture-gitignore-$$"
cleanup() { git -C "$OVERLAY" update-ref -d "$CONTROL_REF" >/dev/null 2>&1 || true; rm -rf "$SCRATCH"; }
trap cleanup EXIT INT TERM
fail=0
ok() { echo "ok: $1"; }
no() { echo "FAIL: $1"; fail=1; }

[ -f "$HERE/archive-check.sh" ] || { echo "FAIL: archive-check-selftest — $HERE/archive-check.sh does not exist"; exit 1; }
git -C "$OVERLAY" cat-file -e "$BASE_REF:$FIXTURE_IGNORE" 2>/dev/null || { echo "FAIL: archive-check-selftest — $BASE_REF has no $FIXTURE_IGNORE (nothing to remove)"; exit 1; }

# the control ref: BASE_REF without the fixtures' .gitignore, built in a private index
IDX="$SCRATCH/index"
GIT_INDEX_FILE="$IDX" git -C "$OVERLAY" read-tree "$BASE_REF" || exit 1
GIT_INDEX_FILE="$IDX" git -C "$OVERLAY" rm -q --cached "$FIXTURE_IGNORE" || exit 1
# `git archive` ships every TRACKED file whatever .gitignore says, so deleting the .gitignore from a tree that still tracks the
# logs changes nothing.  The regression this guards is the logs never having been committed (ignored by the overlay's `*.log`
# rule): the control ref therefore lacks the .gitignore AND the *.log captures, exactly what a checkout of that state has.
for f in $(git -C "$OVERLAY" ls-tree -r --name-only "$BASE_REF" -- "$(dirname "$FIXTURE_IGNORE")" | grep '\.log$'); do
  GIT_INDEX_FILE="$IDX" git -C "$OVERLAY" rm -q --cached "$f" || exit 1
done
TREE="$(GIT_INDEX_FILE="$IDX" git -C "$OVERLAY" write-tree)" || exit 1
COMMIT="$(printf 'selftest: fixtures .gitignore removed\n' | git -C "$OVERLAY" -c user.name=selftest -c user.email=selftest@localhost commit-tree "$TREE" -p "$BASE_REF")" || exit 1
git -C "$OVERLAY" update-ref "$CONTROL_REF" "$COMMIT" || exit 1

# a private TMPDIR: archive-check.sh must leave nothing in it
mkdir "$SCRATCH/tmp"
leftovers() { find "$SCRATCH/tmp" -mindepth 1 -maxdepth 1 | wc -l | tr -d ' '; }
run_check() {  # <log> <ref> -> exit code; runs the narrow command through archive-check.sh
  TMPDIR="$SCRATCH/tmp" sh "$HERE/archive-check.sh" "$2" $NARROW >"$1" 2>&1
}

# 1. green
run_check "$SCRATCH/green.log" "$BASE_REF"; rc=$?
if [ "$rc" = 0 ]; then ok "$BASE_REF: fixtures intact -> exit 0"; else no "$BASE_REF: expected exit 0, got $rc"; tail -20 "$SCRATCH/green.log"; fi
[ "$(leftovers)" = 0 ] && ok "no temporary directory left after the green run" || no "a temporary directory is left after the green run"

# 2. red control
run_check "$SCRATCH/red.log" "$CONTROL_REF"; rc=$?
if [ "$rc" != 0 ]; then ok "fixtures .gitignore removed -> exit $rc (red, as it must be)"; else no "the run stayed green without the fixtures' .gitignore: the check proves nothing"; fi
if grep -q "test_codeintel_mk\|importlinter" "$SCRATCH/red.log"; then ok "the red output names the codeintel.mk test that failed"
else no "the red output does not name a codeintel.mk test (red for another reason?)"; tail -20 "$SCRATCH/red.log"; fi
[ "$(leftovers)" = 0 ] && ok "no temporary directory left after the red run" || no "a temporary directory is left after the red run"

# 4. a missing ref
TMPDIR="$SCRATCH/tmp" sh "$HERE/archive-check.sh" "refs/heads/no-such-ref-$$" $NARROW >"$SCRATCH/missing.log" 2>&1; rc=$?
[ "$rc" = 2 ] && ok "a missing ref -> exit 2" || no "a missing ref: expected exit 2, got $rc"
grep -q "Ran [0-9]* tests" "$SCRATCH/missing.log" && no "a missing ref still ran tests" || ok "a missing ref runs nothing"
[ "$(leftovers)" = 0 ] && ok "no temporary directory left after a missing ref" || no "a temporary directory is left after a missing ref"

# 5. run-tests.sh --from-archive
export ARCHIVE_CHECK_COMMAND="$NARROW"
TMPDIR="$SCRATCH/tmp" sh "$RULES/run-tests.sh" --from-archive "$BASE_REF" >"$SCRATCH/flag-green.log" 2>&1; rc=$?
[ "$rc" = 0 ] && ok "run-tests.sh --from-archive $BASE_REF -> exit 0" || { no "run-tests.sh --from-archive $BASE_REF: exit $rc"; tail -20 "$SCRATCH/flag-green.log"; }
TMPDIR="$SCRATCH/tmp" sh "$RULES/run-tests.sh" --from-archive "$CONTROL_REF" >"$SCRATCH/flag-red.log" 2>&1; rc=$?
[ "$rc" != 0 ] && ok "run-tests.sh --from-archive <ref without the fixtures' .gitignore> -> exit $rc" || no "run-tests.sh --from-archive stayed green on the control ref"
TMPDIR="$SCRATCH/tmp" sh "$RULES/run-tests.sh" --from-archive "refs/heads/no-such-ref-$$" >"$SCRATCH/flag-missing.log" 2>&1; rc=$?
[ "$rc" != 0 ] && ok "run-tests.sh --from-archive <missing ref> -> exit $rc" || no "run-tests.sh --from-archive <missing ref> exited 0"
grep -q "Ran [0-9]* tests" "$SCRATCH/flag-missing.log" && no "run-tests.sh --from-archive <missing ref> still ran tests" || ok "a missing ref through run-tests.sh runs nothing"
[ "$(leftovers)" = 0 ] && ok "no temporary directory left after the three --from-archive runs" || no "a temporary directory is left after --from-archive runs"
exit "$fail"
