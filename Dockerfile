# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e

# Pin every external build image by digest to keep supply-chain inputs reproducible.
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS opportunities

COPY --from=uv /uv /uvx /usr/local/bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1

WORKDIR /app

# Cache Python dependencies independently from application source.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY migrations ./migrations
COPY configs ./configs
COPY schemas ./schemas
COPY src ./src

RUN uv sync --frozen --no-dev \
    && rm -rf /usr/local/lib/python*/site-packages/pip* \
    && rm -f /usr/local/bin/pip* /usr/local/bin/uv /usr/local/bin/uvx \
    && groupadd --gid 10001 opportunities \
    && useradd \
        --uid 10001 \
        --gid opportunities \
        --home-dir /app \
        --no-create-home \
        --shell /usr/sbin/nologin \
        opportunities \
    && mkdir -p /app/data /workspace \
    && chown -R opportunities:opportunities /app /workspace

# Runtime executes the installed console script without package-manager tooling.
USER 10001:10001
ENTRYPOINT ["/app/.venv/bin/opportunities"]
CMD ["--help"]


# Keep Bun and development dependencies out of the runtime image.
FROM oven/bun:1.4.5-alpine@sha256:da816670775f4c2b4e990b6b1847cf5540dcdc721a42033dd331ce7a88ba6a3b AS site-deps
WORKDIR /app
COPY site/package.json site/bun.lock ./
RUN bun install --frozen-lockfile


FROM node:26.15.1-alpine@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS site-builder
WORKDIR /app/site
ENV NEXT_TELEMETRY_DISABLED=1
ARG SITE_URL=https://techopportunities.eu
ENV SITE_URL=$SITE_URL
COPY --from=site-deps /usr/local/bin/bun /usr/local/bin/bun
COPY --from=site-deps /app/node_modules ./node_modules
COPY site ./
COPY src/opportunities/normalization/geography.json /app/src/opportunities/normalization/geography.json
RUN bun run build


FROM node:26.15.1-trixie-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS site
WORKDIR /app

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000 \
    SITE_URL=https://techopportunities.eu \
    OPPORTUNITIES_DATABASE_PATH=/app/data/opportunities.db \
    OPPORTUNITIES_PUBLIC_EXPORT_DIR=/app/data/exports \
    OPPORTUNITIES_SCHEMA_PATH=/app/schemas/opportunities-v1.schema.json

# The standalone server does not need npm.
RUN rm -rf /usr/local/lib/node_modules/npm \
    && rm -f /usr/local/bin/npm /usr/local/bin/npx \
    && groupadd --system --gid 10001 nodejs \
    && useradd --system --uid 10001 --gid nodejs --home-dir /app --no-create-home nextjs \
    && mkdir -p /app/data \
    && chown nextjs:nodejs /app/data

COPY --from=site-builder --chown=nextjs:nodejs /app/site/.next/standalone ./
COPY --from=site-builder --chown=nextjs:nodejs /app/site/.next/static ./.next/static
COPY --chown=nextjs:nodejs schemas/opportunities-v1.schema.json ./schemas/opportunities-v1.schema.json

EXPOSE 3000
USER 10001:10001
CMD ["node", "server.js"]
