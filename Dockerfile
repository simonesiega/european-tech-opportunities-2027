# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e

# Pin every external build image by digest to keep supply-chain inputs reproducible.
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

FROM python:3.16.0a2-slim-trixie@sha256:62de2628c6fb67671f1c6753e2227b2d65f0eef87bb59f14e09257acd44390c6 AS opportunities

COPY --from=uv /uv /uvx /usr/local/bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1

WORKDIR /app

# Apply security fixes not yet included in the pinned base image.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends --only-upgrade \
        apt=3.0.4 \
        gzip=1.13-1+deb13u1 \
        libapt-pkg7.0=3.0.4 \
        libc-bin=2.41-12+deb13u6 \
        libc6=2.41-12+deb13u6 \
        liblzma5=5.8.1-1+deb13u2 \
        libpcre2-8-0=10.46-1~deb13u3 \
        libsqlite3-0=3.46.1-7+deb13u2 \
        libssl3t64=3.5.10-1~deb13u1 \
        libzstd1=1.5.7+dfsg-1+deb13u1 \
        login.defs=1:4.17.4-2+deb13u1 \
        openssl=3.5.10-1~deb13u1 \
        openssl-provider-legacy=3.5.10-1~deb13u1 \
        passwd=1:4.17.4-2+deb13u1 \
        perl-base=5.40.1-6+deb13u1 \
        zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1 \
    && rm -rf /var/lib/apt/lists/*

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


FROM node:26-alpine@sha256:ef24c5053d50fdc3e4e56eb4e7ddb7861874ab0fdc797046ba897581deb8e868 AS site-builder
WORKDIR /app/site
ENV NEXT_TELEMETRY_DISABLED=1
ARG SITE_URL=https://techopportunities.eu
ENV SITE_URL=$SITE_URL
COPY --from=site-deps /usr/local/bin/bun /usr/local/bin/bun
COPY --from=site-deps /app/node_modules ./node_modules
COPY site ./
COPY src/opportunities/normalization/geography.json /app/src/opportunities/normalization/geography.json
RUN bun run build


FROM node:26-trixie-slim@sha256:14bf3eac4bf209d906d3c41256597d3ab1f926b2e93a79e9bdfe1efd32454239 AS site
WORKDIR /app

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000 \
    SITE_URL=https://techopportunities.eu \
    OPPORTUNITIES_DATABASE_PATH=/app/data/opportunities.db \
    OPPORTUNITIES_PUBLIC_EXPORT_DIR=/app/data/exports \
    OPPORTUNITIES_SCHEMA_PATH=/app/schemas/opportunities-v1.schema.json

# Apply security fixes not yet included in the pinned base image.
# The standalone server does not need npm.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends --only-upgrade \
        apt=3.0.4 \
        gzip=1.13-1+deb13u1 \
        libapt-pkg7.0=3.0.4 \
        libc-bin=2.41-12+deb13u6 \
        libc6=2.41-12+deb13u6 \
        liblzma5=5.8.1-1+deb13u2 \
        libpcre2-8-0=10.46-1~deb13u3 \
        libsqlite3-0=3.46.1-7+deb13u2 \
        libssl3t64=3.5.10-1~deb13u1 \
        libzstd1=1.5.7+dfsg-1+deb13u1 \
        login.defs=1:4.17.4-2+deb13u1 \
        openssl-provider-legacy=3.5.10-1~deb13u1 \
        passwd=1:4.17.4-2+deb13u1 \
        perl-base=5.40.1-6+deb13u1 \
        zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1 \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/node_modules/npm \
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
