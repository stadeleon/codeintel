# Secret scan shared by bin/publish-public.sh and bin/project-export.sh. Source it: . "$O/bin/scan-lib.sh"
# Nothing here prints a secret value: only labels, hit counts and file names.

# Token shapes that never belong in a published or exported file: label<TAB>extended regex.
# Written in pieces so that this file itself carries none of them.
scan_builtin_patterns() {
  local k="PRIVA""TE KEY"
  printf '%s\t%s\n' "private key block" "BEGIN [A-Z ]*$k" \
    "atlassian api token" "ATA""TT[A-Za-z0-9_=-]{10,}" \
    "github token" "gh[pousr]""_[A-Za-z0-9]{20,}" \
    "openai-style key" "(^|[^A-Za-z0-9])s""k-[A-Za-z0-9_-]{16,}" \
    "slack token" "xox[bp]""-[A-Za-z0-9-]{8,}"
}

# scan_secret_values <out> <file>... — append the values of KEY=VALUE lines and bare lines (8+ characters) of the given
# secret files to <out> (mode 600, sorted, unique). Missing files are skipped.
scan_secret_values() {
  local out="$1" f; shift
  touch "$out"; chmod 600 "$out"
  for f in "$@"; do
    [ -f "$f" ] || continue
    sed -E 's/^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*=//; s/^["'"'"']//; s/["'"'"']$//' "$f" \
      | awk 'length($0) >= 8' >> "$out" || true
  done
  sort -u -o "$out" "$out"
}

# scan_named_secret_values <out> <file>... — like scan_secret_values, but only the values of variables whose NAME looks
# secret (TOKEN, SECRET, PASSWORD, PASS, KEY, DSN, CREDENTIAL, PRIVATE). For files that mix secrets with ordinary settings
# (a project's .env): ordinary values such as URLs or ports may legitimately appear in exported text.
scan_named_secret_values() {
  local out="$1" f; shift
  touch "$out"; chmod 600 "$out"
  for f in "$@"; do
    [ -f "$f" ] || continue
    grep -E '^[[:space:]]*(export[[:space:]]+)?[A-Za-z0-9_]*(TOKEN|SECRET|PASSWORD|PASSWD|PASS|KEY|DSN|CREDENTIAL|PRIVATE)[A-Za-z0-9_]*=' "$f" \
      | sed -E 's/^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*=//; s/^["'"'"']//; s/["'"'"']$//' \
      | awk 'length($0) >= 8' >> "$out" || true
  done
  sort -u -o "$out" "$out"
}

# scan_tree <tree> <patterns file> <values file> — scan file contents and file names; prints one line per pattern and one for
# the secret values, sets SCAN_HITS to the total. Patterns: label<TAB>regex, case-insensitive; values: fixed strings.
scan_tree() {
  local tree="$1" pats="$2" vals="$3" label rx files names n sfiles sn
  SCAN_HITS=0
  _scan_report() { printf '  %-28s %5d hit(s)%s\n' "$1" "$2" "${3:+  in: $3}"; }
  while IFS=$'\t' read -r label rx; do
    [ -n "$rx" ] || continue
    files="$(grep -rlaiE -- "$rx" "$tree" 2>/dev/null | sed "s#^$tree/##" | sort || true)"
    names="$(cd "$tree" && find . -print | sed 's#^\./##' | grep -iE -- "$rx" || true)"
    n=0
    [ -z "$files" ] || n=$(grep -raioE -- "$rx" "$tree" 2>/dev/null | wc -l | tr -d ' ')
    [ -z "$names" ] || n=$((n + $(printf '%s\n' "$names" | wc -l | tr -d ' ')))
    _scan_report "$label" "$n" "$(printf '%s %s' "$files" "$names" | tr '\n' ' ' | sed 's/ *$//')"
    SCAN_HITS=$((SCAN_HITS + n))
  done < "$pats"
  if [ -s "$vals" ]; then
    sfiles="$(grep -rlaF -f "$vals" "$tree" 2>/dev/null | sed "s#^$tree/##" | sort || true)"
    sn=0; [ -z "$sfiles" ] || sn=$(printf '%s\n' "$sfiles" | wc -l | tr -d ' ')
    _scan_report "secret values ($(wc -l < "$vals" | tr -d ' '))" "$sn" "$(printf '%s' "$sfiles" | tr '\n' ' ')"
    SCAN_HITS=$((SCAN_HITS + sn))
  else
    _scan_report "secret values (none found)" 0
  fi
}
