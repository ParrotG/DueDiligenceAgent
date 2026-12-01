# DiligenceBrief backend image: agent core, web tools, CLI and the web UI / API server.
#
# Build with docker compose (the `frontend` build context is declared there):
#   docker compose build backend

# --- web UI (static build, served by FastAPI) ---------------------------------------------
FROM node:24-slim AS web
WORKDIR /web
RUN corepack enable
COPY --from=frontend package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY --from=frontend . .
RUN pnpm build

# --- backend ------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    DILIGENCE_ROOT=/app \
    HOME=/tmp \
    PYTHONUNBUFFERED=1

WORKDIR /app/backend

# 1) dependencies (cached layer)
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# 2) headless Chromium + system libraries for the Playwright fallback fetcher
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && chmod -R a+rX /opt/ms-playwright

# 3) report rendering: Graphviz (structure diagrams), Pango/HarfBuzz for WeasyPrint (HTML -> PDF)
#    and the report fonts (Carlito = Calibri metrics, used by the report stylesheet and charts).
RUN apt-get update && apt-get install -y --no-install-recommends \
        graphviz libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
        fonts-crosextra-carlito fonts-dejavu-core fonts-liberation2 \
    && rm -rf /var/lib/apt/lists/*

# 4) application code and the built web UI
COPY src ./src
RUN uv sync --frozen --no-dev
COPY --from=web /web/dist /app/frontend/dist

# config.toml and data/ are mounted at /app at run time (see docker-compose.yml).
EXPOSE 8765
ENTRYPOINT ["diligence"]
CMD ["serve", "--host", "0.0.0.0"]
