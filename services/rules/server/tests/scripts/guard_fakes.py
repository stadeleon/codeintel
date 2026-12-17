"""Test doubles of the guards for the tests of ``codeintel.mk`` (PLAN 2B, B3).

``FAKE_DOCKER`` replays outputs of the guards of the demo project (``testdata/reports/demo``: anonymized real captures) for the docker
invocations that ``codeintel.mk``, ``bin/semgrep-gate.sh`` and ``bin/semgrep-selftest.sh`` make. It logs every call to
``$FAKE_DOCKER_LOG`` (one line per call) so a test can say what was run and what was mounted where.
Knobs (environment): FAKE_IL_LOG/FAKE_IL_RC (import-linter), FAKE_GO_SARIF/FAKE_GO_RC (golangci-lint writes its SARIF into the
mounted /reports), FAKE_DC_FRONTEND/FAKE_DC_WORKER/FAKE_DC_RC (depcruise JSON on stdout), FAKE_FMT_RC (depcruise-fmt),
FAKE_SG_SARIF/FAKE_SG_LOG/FAKE_SG_RC (semgrep scan; the SARIF goes into /reports when mounted), FAKE_SGSELF_OUT (emacs lines of
the self-test scan), FAKE_DOCKER_RC_FOR=<substring>:<rc> (make the call whose argv contains the substring exit with rc and no output).
"""

FAKE_DOCKER = r'''
printf '%s\n' "$*" >> "${FAKE_DOCKER_LOG:-/dev/null}"
[ "$1" = run ] || exit 0
if [ -n "${FAKE_DOCKER_RC_FOR:-}" ]; then
  case "$*" in *"${FAKE_DOCKER_RC_FOR%%:*}"*) exit "${FAKE_DOCKER_RC_FOR##*:}" ;; esac
fi
rep=""; prev=""; wd=""
for a in "$@"; do
  if [ "$prev" = "-v" ]; then case "$a" in *:/reports) rep="${a%:/reports}";; esac; fi
  if [ "$prev" = "-w" ]; then wd="$a"; fi
  prev="$a"
done
case "$*" in
  *projects.py*) echo "api gateway frontend worker"; exit 0 ;;
  *importlinter*) cat "$FAKE_IL_LOG"; exit "${FAKE_IL_RC:-0}" ;;
  *"golangci-lint run"*) [ -z "${FAKE_GO_SARIF:-}" ] || [ -z "$rep" ] || cp "$FAKE_GO_SARIF" "$rep/go-architecture.sarif"
                         echo "fake golangci"; exit "${FAKE_GO_RC:-0}" ;;
  *depcruise-fmt*) echo "fake depcruise-fmt"; exit "${FAKE_FMT_RC:-0}" ;;
  *"--output-type json"*) case "$wd" in */frontend) cat "$FAKE_DC_FRONTEND" ;; */worker) cat "$FAKE_DC_WORKER" ;; esac
                          exit "${FAKE_DC_RC:-0}" ;;
  *"--emacs"*) printf '%s' "${FAKE_SGSELF_OUT:-}"; exit 0 ;;
  *"semgrep scan"*) [ -z "${FAKE_SG_SARIF:-}" ] || [ -z "$rep" ] || cp "$FAKE_SG_SARIF" "$rep/semgrep.sarif"
                    cat "$FAKE_SG_LOG"; exit "${FAKE_SG_RC:-0}" ;;
esac
exit 0
'''

FAKE_RSYNC = r'''
src=""; dst=""
for a in "$@"; do src="$dst"; dst="$a"; done
mkdir -p "$dst" && cp -a "$src." "$dst"
# the real rsync drops what the exclude list names: the double drops the same kinds of paths
find "$dst" \( -name deploy -o -name .claude -o -name _data -o -name ".env*" -o -name "*.pem" -o -name "*.key" \) -prune -exec rm -rf {} +
'''

MAKE_SHIM = r'''
printf '%s\n' "$*" >> "${MAKE_LOG:-/dev/null}"
exec /usr/bin/make "$@"
'''
