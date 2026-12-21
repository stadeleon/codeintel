#!/bin/sh
# What the core pins vs what is released now (PyPI, npm, Go, images, the MCP specification) — read only.
#   bin/check-updates.sh [--json] [--only pypi,npm,go,image,spec]      (make codeintel-check-updates in a project)
# Before saying «latest» or «current version» of anything, ask this (or the registry), not memory. Runs bin/check_updates.py
# in a pinned Python container with the core mounted read-only; it needs the network (public registry APIs, no keys).
set -eu
O="$(cd "$(dirname "$0")/.." && pwd)"
PY_IMG="python:3.12.16-slim-trixie@sha256:962f801b08c870ac2a51b72bf02dae38c9a4162319e5e882ec244e198188d54e"
exec docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$O:$O:ro" "$PY_IMG" python "$O/bin/check_updates.py" --root "$O" "$@"
