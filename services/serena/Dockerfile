# Serena MCP server (oraios/serena) for the codeintel overlay.
# Every base is an exact tag + index digest; every tool is an exact version.
# Release dates are listed in README.md.

# --- gopls, built with the same Go toolchain that runs at serve time -------------
FROM golang:1.27.3-bookworm@sha256:dc0963f32053e4bc451d24d87e3892d42d01021b61f093e98eb95c0352bb84b0 AS go
ENV GOTOOLCHAIN=local CGO_ENABLED=0
RUN GOBIN=/out go install golang.org/x/tools/gopls@v0.24.0 && /out/gopls version

# --- Node runtime for the TypeScript language server and pyright -----------------
FROM node:22.23.4-bookworm-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d AS node

# --- runtime ----------------------------------------------------------------------
FROM python:3.12.16-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/usr/local/go/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    GOTOOLCHAIN=local \
    GOFLAGS=-mod=readonly \
    GOTELEMETRY=off \
    SERENA_HOME=/opt/serena-home \
    HOME=/home/serena

# git: Serena reads .gitignore / git metadata of the project; ca-certificates for npm/uv.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY --from=go /usr/local/go /usr/local/go
COPY --from=go /out/gopls /usr/local/bin/gopls
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# Python deps strictly from the frozen snapshot: no resolver at build time, then pip check.
COPY requirements-lock.txt /tmp/requirements-lock.txt
RUN pip install --root-user-action=ignore --no-deps -r /tmp/requirements-lock.txt \
 && pip check

RUN useradd --create-home --home-dir /home/serena --uid 10001 serena \
 && mkdir -p /opt/serena-home /data \
 && chown -R serena:serena /opt/serena-home /data

COPY --chown=serena:serena serena_config.yml /opt/serena-home/serena_config.yml
USER serena

# Pre-install the language servers Serena would otherwise download on first use
# (pyright via uvx, typescript + typescript-language-server via npm), at the exact
# versions serena-agent 2.1.0 pins. Result lives in the image, not in the volume.
RUN --mount=type=bind,source=prewarm.py,target=/tmp/prewarm.py \
    python /tmp/prewarm.py \
 && rm -rf /tmp/prewarm /data/projects /home/serena/.cache/go-build /home/serena/.cache/gopls /home/serena/go

# Serena registers activated projects in its config; restore the pristine file after warm-up.
COPY --chown=serena:serena serena_config.yml /opt/serena-home/serena_config.yml

WORKDIR /data
ENTRYPOINT ["serena"]
# Read-only toolset comes from serena_config.yml (excluded_tools, agent_interface: tools);
# the flags below repeat the safety-relevant parts so a config drift cannot silently undo them.
# Loopback only: the caddy sidecar (compose.yaml) is the sole entry, filtering Host/Origin.
CMD ["start-mcp-server", "--transport", "streamable-http", "--host", "127.0.0.1", "--port", "9122", \
     "--context", "ide", \
     "--mode", "planning", "--mode", "no-onboarding", "--mode", "no-memories", \
     "--agent-interface", "tools", \
     "--enable-web-dashboard", "false", "--open-web-dashboard", "false"]
