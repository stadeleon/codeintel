# Образ сторожа архітектури api/ (import-linter). Лише точні піни.
FROM python:3.12.16-slim-trixie@sha256:962f801b08c870ac2a51b72bf02dae38c9a4162319e5e882ec244e198188d54e
COPY requirements-lock.txt /tmp/requirements-lock.txt
RUN pip install --no-cache-dir --disable-pip-version-check --no-deps -r /tmp/requirements-lock.txt \
 && pip check
ENTRYPOINT ["lint-imports"]
