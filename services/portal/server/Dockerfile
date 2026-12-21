# codeintel-portal: home page (service status cards) and the single sign-in check for *.codeintel.localhost.
# Python deps only from the hashed lock, compiled by uv 0.9.5 with --exclude-newer 2026-12-07 (14-day hold),
# except mcp/mcp-types 2.4.0 (--exclude-newer-package …=2026-12-19: owner's decision 21.12.2026, see requirements.in)
# (the same versions as the worklog image, without dulwich); see ../README.md.
FROM python:3.12.16-slim-trixie@sha256:962f801b08c870ac2a51b72bf02dae38c9a4162319e5e882ec244e198188d54e
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /opt/portal
COPY requirements.in requirements-lock.txt ./
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements-lock.txt \
 && pip check \
 && python -c "import httpx, starlette, uvicorn, multipart, yaml"
COPY *.py ./
COPY static ./static
RUN useradd --uid 10004 --no-create-home portal
EXPOSE 8815
CMD ["python", "/opt/portal/app.py"]
