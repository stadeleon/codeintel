# Сторож архітектури TypeScript-пакетів (dependency-cruiser 18.7.0). Лише точні піни,
# залежності — з bun.lock (--frozen-lockfile).
FROM oven/bun:1.4.0@sha256:5ff609364c049b54eb0ff560ec96319729a972078ef2c755d758f0c6ef89c2d6
WORKDIR /opt/guard
COPY package.json bun.lock ./
RUN bun install --frozen-lockfile --production
ENV PATH=/opt/guard/node_modules/.bin:$PATH
ENTRYPOINT ["depcruise"]
