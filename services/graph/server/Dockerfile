# codeintel-graph: SCIP -> Kuzu importer (scip2kuzu.py) + read-only MCP server (graph_mcp.py),
# Streamable HTTP on :8811/mcp. Python deps only from the hashed lock, compiled with
# uv 0.9.5 --exclude-newer 2026-12-07 (14-day hold), except mcp/mcp-types 2.4.0 (--exclude-newer-package …=2026-12-19: owner's decision 21.12.2026, see requirements.in);
# see ../README.md.
FROM python:3.12.16-slim-trixie@sha256:962f801b08c870ac2a51b72bf02dae38c9a4162319e5e882ec244e198188d54e
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CGC_DB_ROOT=/codeintel/db
WORKDIR /opt/graph
COPY requirements.in requirements-lock.txt scip.proto ./
# scip.proto = scip-code/scip v0.10.0 (2026-09-03), sha256 checked.
RUN echo "b38021b65ef90cbbf6af9c829ff75192859ad9b5da05439ef154bea4ceb2bf03  scip.proto" | sha256sum -c - \
 && pip install --no-cache-dir --require-hashes --no-deps -r requirements-lock.txt \
 && pip check \
 && python -m grpc_tools.protoc -I. --python_out=. scip.proto \
 && python -c "import scip_pb2, kuzu, mcp, yaml; print('kuzu', kuzu.__version__)"
COPY scip2kuzu.py graph_mcp.py testedges.py cleanup_registry.py runtime_reads.py http_routes.py projects.py ./
RUN useradd --uid 10001 --no-create-home graph
EXPOSE 8811
CMD ["python", "/opt/graph/graph_mcp.py"]
