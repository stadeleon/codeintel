#!/bin/sh
# The caches and screenshots of run-ui.sh must never be committed: git has to ignore the real default paths.
#   server/tests/ui/check-ignore.sh            (exit 1 and the path when a path is NOT ignored)
set -u
ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)" || exit 2
rc=0
for p in services/worklog/.pw-cache/ services/worklog/.pw-cache/node_modules/playwright-core/package.json \
         services/worklog/ui-shots/ services/worklog/ui-shots/1-days-1440-light.png services/worklog/ui-shots/result.json; do
  if ! git -C "$ROOT" check-ignore -q -- "$p"; then echo "NOT IGNORED: $p"; rc=1; fi
done
[ $rc -eq 0 ] && echo "ignored: .pw-cache and ui-shots"
exit $rc
