# DiligenceBrief backend image (agent core, web tools, CLI; API server later).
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

# 3) report rendering: Graphviz (structure diagrams), LibreOffice Writer + UNO (DOCX -> PDF with
#    an updated contents page), cairo (icon rasterisation) and metric-compatible fonts
#    (Carlito = Calibri metrics, used by the Word template).
RUN apt-get update && apt-get install -y --no-install-recommends \
        graphviz libreoffice-writer-nogui python3-uno libcairo2 \
        fonts-crosextra-carlito fonts-dejavu-core fonts-liberation2 \
    && rm -rf /var/lib/apt/lists/*

# 4) application code
COPY src ./src
RUN uv sync --frozen --no-dev

# config.toml and data/ are mounted at /app at run time (see docker-compose.yml).
ENTRYPOINT ["diligence"]
CMD ["--help"]
