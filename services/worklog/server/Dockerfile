# codeintel-worklog: облік робіт (MCP + сторінка + Jira). Python deps лише з хешованого lock,
# зібраного uv 0.9.5 з --exclude-newer 2026-12-07 (витримка 14 днів), крім mcp/mcp-types 2.4.0
# (--exclude-newer-package …=2026-12-19: рішення замовника 21.12.2026, див. requirements.in); див. ../README.md.
FROM python:3.12.16-slim-trixie@sha256:962f801b08c870ac2a51b72bf02dae38c9a4162319e5e882ec244e198188d54e
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /opt/worklog
COPY requirements.in requirements-lock.txt ./
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements-lock.txt \
 && pip check \
 && python -c "import mcp, httpx, starlette, uvicorn, dulwich"
COPY *.py ./
COPY static ./static
COPY tests ./tests
RUN useradd --uid 10002 --no-create-home worklog && mkdir -p /data && chown 10002:10002 /data
EXPOSE 8813
CMD ["python", "/opt/worklog/app.py"]
