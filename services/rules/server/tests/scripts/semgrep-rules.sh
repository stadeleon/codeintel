#!/bin/sh
# The Semgrep rules of discovery (services/rules/discovery/semgrep, PLAN 2B Task B9) on the REAL Semgrep image: every rule catches its
# `ruleid:` lines and leaves its `ok:` lines alone (tests and testing/ code is not caught), and the self-test is not vacuous: a
# weakened rule, a rule without its test exclusions and an empty fixture folder each turn it RED. Needs docker on the host and the
# pinned Semgrep image (no network); a visible SKIP when the image is missing, never a silent pass.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
OVERLAY="$(cd "$HERE/../../../../.." && pwd)"
IMG="$(sed -n 's/^CI_SG_IMAGE *:= *//p' "$OVERLAY/codeintel.mk" | head -1)"
[ -n "$IMG" ] || { echo "FAIL: cannot read CI_SG_IMAGE from codeintel.mk"; exit 1; }
if ! docker image inspect "$IMG" >/dev/null 2>&1; then echo "SKIP: тести правил Semgrep discovery — немає образу $IMG"; exit 0; fi
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
rc=0
fresh() { rm -rf "$tmp/d"; mkdir -p "$tmp/d"; cp -R "$OVERLAY/services/rules/discovery/semgrep" "$tmp/d/semgrep"; }
selftest() { sh -c 'bash "$1/bin/semgrep-selftest.sh" "$2/d" "$3" "$2/d/semgrep/fixtures" 2>&1' _ "$OVERLAY" "$tmp" "$IMG"; }
expect() { # expect <name> <exit code> <text that must be in the output>
  name="$1"; want="$2"; text="$3"
  set +e; out="$(selftest)"; got=$?; set -e
  if { [ "$got" = "$want" ] || { [ "$want" = nonzero ] && [ "$got" != 0 ]; }; } && { [ -z "$text" ] || printf '%s' "$out" | grep -q -- "$text"; }; then echo "ok: $name (exit $got)"; else echo "FAIL: $name: exit $got, wanted $want with «${text}»"; echo "$out" | tail -8; rc=1; fi
}
fresh; expect "the rules catch their ruleid lines and leave their ok lines" 0 "усі збігаються"
fresh; grep -v 'pattern: Date.now()' "$tmp/d/semgrep/arch-006-time-random.yml" > "$tmp/x" && mv "$tmp/x" "$tmp/d/semgrep/arch-006-time-random.yml"
expect "a rule that stops catching Date.now() turns the self-test red" 1 "НЕ СПІЙМАНО"
fresh; grep -v 'exclude:' "$tmp/d/semgrep/arch-006-time-random.yml" > "$tmp/x" && mv "$tmp/x" "$tmp/d/semgrep/arch-006-time-random.yml"
expect "a rule without its test exclusions turns the self-test red" 1 "ХИБНА ЗНАХІДКА"
fresh; grep -v 'exclude:' "$tmp/d/semgrep/arch-004-domain-io.yml" > "$tmp/x" && mv "$tmp/x" "$tmp/d/semgrep/arch-004-domain-io.yml"
expect "the ARCH-004 rules without their test exclusions turn it red too" 1 "ХИБНА ЗНАХІДКА"
fresh; rm -rf "$tmp/d/semgrep/fixtures"; mkdir "$tmp/d/semgrep/fixtures"; echo "x = 1" > "$tmp/d/semgrep/fixtures/none.py"
expect "zero findings and zero annotations is 'not measured' (exit 3), not green and not a silent death" 3 "0 анотацій"
fresh; rm -rf "$tmp/d/semgrep/fixtures"
expect "a missing fixture folder is not measured (exit 3)" 3 "не зміряно"
exit $rc
