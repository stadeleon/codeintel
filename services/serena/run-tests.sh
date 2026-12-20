#!/bin/sh
# Tests of the Serena mirror sync (sync/sync.sh) in the sync image, on throw-away directories, without network.
#   services/serena/run-tests.sh
# Builds the image of THIS tree when missing (the build needs the network once, for apk).
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
IMG="${SERENA_SYNC_TEST_IMAGE:-codeintel-serena-sync:3.5.2-inotify-1}"
docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" "$HERE/sync" >/dev/null || exit 1
docker run --rm --network none -v "$HERE/sync:/t:ro" --entrypoint sh "$IMG" /t/tests/test-sync.sh
