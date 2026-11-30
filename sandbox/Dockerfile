# Execution sandbox image for DiligenceBrief agents.
#
# One short-lived container is created from this image per research task by the backend
# (Agents SDK DockerSandboxClient). Containers run without network access, as an
# unprivileged user, with CPU / memory / process limits set by the backend.
FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ripgrep jq poppler-utils file procps less ca-certificates graphviz \
        fonts-crosextra-carlito fonts-dejavu-core fonts-liberation2 \
    && rm -rf /var/lib/apt/lists/*

# Data-analysis toolbox available to agents (no network at run time, so pre-install).
RUN pip install --no-cache-dir \
        pandas numpy pypdf openpyxl lxml beautifulsoup4 python-dateutil rapidfuzz tabulate \
        matplotlib graphviz pillow

# Unprivileged user owning the workspace.
RUN useradd --create-home --uid 1000 sandbox \
    && mkdir -p /workspace \
    && chown sandbox:sandbox /workspace

USER sandbox
WORKDIR /workspace
# Warm the Matplotlib font cache at build time (the container has no network and a short life).
RUN python3 -c "import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt; plt.figure()"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MPLBACKEND=Agg

# The backend overrides the entrypoint to keep the container alive (`tail -f /dev/null`).
CMD ["python3", "-c", "print('diligencebrief sandbox image')"]
