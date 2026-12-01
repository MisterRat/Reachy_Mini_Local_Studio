# syntax=docker/dockerfile:1

# ---- web UI: bundled with the local-mode JS SDK from the reachy_mini fork
FROM node:22-slim AS web
ARG SDK_REPO=https://github.com/MisterRat/reachy_mini.git
ARG SDK_REF=main
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
# Only the ts/ folder of the fork is needed.
RUN GIT_LFS_SKIP_SMUDGE=1 git clone --depth 1 --filter=blob:none --sparse --branch "${SDK_REF}" "${SDK_REPO}" reachy_mini \
    && git -C reachy_mini sparse-checkout set ts \
    && cd reachy_mini/ts && npm ci --ignore-scripts --no-audit --no-fund
COPY web/package.json web/package-lock.json /src/studio/web/
RUN cd /src/studio/web && npm ci --no-audit --no-fund
COPY web/ /src/studio/web/
RUN cd /src/studio/web && SDK_DIR=/src/reachy_mini/ts node build.mjs

# ---- server
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080 STATIC_DIR=/app/web/dist
WORKDIR /app
COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt
COPY server/ server/
COPY --from=web /src/studio/web/dist web/dist
RUN useradd --system --uid 10001 --no-create-home studio
USER studio
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT', '8080'), timeout=4)"]
CMD ["python", "-m", "server.app"]
