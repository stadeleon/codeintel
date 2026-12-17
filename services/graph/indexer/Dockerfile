# codeintel-graph-indexer: scip-python + scip-typescript (+ bun for TS deps).
# Bases are exact pins with digests; see ../README.md for release dates.
# PY_BASE: the Python the scip-python venv runs on; reindex.sh overrides it for a service whose
# registry entry sets `python:` (its lock needs another minor version), default = 3.12.
ARG PY_BASE=python:3.12.16-slim-trixie@sha256:962f801b08c870ac2a51b72bf02dae38c9a4162319e5e882ec244e198188d54e
FROM node:22.23.4-trixie-slim@sha256:be1e2a3dc2c4fd68cdfadad2a696a280e0d2749098bee509230174d72fb768c6 AS node
# --before: transitive npm deps resolved as of 2026-10-29 (14-day hold).
RUN npm install -g --before=2026-10-29T00:00:00Z \
      @sourcegraph/scip-python@0.6.8 \
      @sourcegraph/scip-typescript@0.5.2 \
 && npm ls -g --all > /scip-npm-tree.txt

FROM oven/bun:1.4.0@sha256:5ff609364c049b54eb0ff560ec96319729a972078ef2c755d758f0c6ef89c2d6 AS bun

FROM ${PY_BASE}
# Build deps for common Python wheels that compile (mysqlclient etc.).
RUN apt-get update && apt-get install -y --no-install-recommends gcc libmariadb-dev pkg-config \
 && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=node /scip-npm-tree.txt /scip-npm-tree.txt
COPY --from=bun /usr/local/bin/bun /usr/local/bin/bun
RUN ln -s /usr/local/lib/node_modules/@sourcegraph/scip-python/index.js /usr/local/bin/scip-python \
 && ln -s /usr/local/lib/node_modules/@sourcegraph/scip-typescript/dist/src/main.js /usr/local/bin/scip-typescript \
 && ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && node --version && bun --version && scip-python --version && scip-typescript --version
