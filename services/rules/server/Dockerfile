# codeintel-rules: каталог правил, налаштування проєктів, прийом прогонів (MCP + сторінки + JSON-API).
# Python-залежності лише з хешованого lock (uv 0.9.5, --exclude-newer 2026-12-07 = дата − 14 днів,
# крім mcp/mcp-types 2.4.0: --exclude-newer-package …=2026-12-19, рішення замовника 21.12.2026); див. ../README.md.
FROM python:3.12.16-slim-trixie@sha256:962f801b08c870ac2a51b72bf02dae38c9a4162319e5e882ec244e198188d54e
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=*
# git потрібен для читання комітів проєктів (змонтований .git чужого власника) і для імпорту каталогу
RUN apt-get update && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/rules
COPY requirements.in requirements-lock.txt ./
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements-lock.txt \
 && pip check \
 && python -c "import mcp, yaml, defusedxml, starlette, uvicorn"
COPY main.py ./
COPY domain ./domain
COPY application ./application
COPY ports ./ports
COPY adapters ./adapters
RUN useradd --uid 10003 --no-create-home rules && mkdir -p /data && chown 10003:10003 /data
EXPOSE 8814
CMD ["python", "/opt/rules/main.py"]
