# Renders a fixed Benson row-one clip and serves it over MCP (streamable HTTP at /mcp).
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PORT=3000 JOBS_DIR=/tmp/renderer-jobs

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates poppler-utils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY renderer ./renderer
COPY fixtures ./fixtures

RUN useradd --system --create-home --uid 10001 renderer && mkdir -p /tmp/renderer-jobs && chown renderer /tmp/renderer-jobs
USER renderer

# Required at runtime (set as host secrets/env, never baked in):
#   MCP_AUTH_TOKEN      >= 24 chars, bearer token for /mcp   (openssl rand -hex 32)
#   PUBLIC_BASE_URL     e.g. https://renderer.example.com    (used for signed download links + host allow-list)
# Optional: SIGNING_SECRET, DOWNLOAD_TTL_SECONDS (default 604800 = 7 days), GCS_BUCKET, FIXTURE_AUDIO=xai|daniel, RENDER_JOBS, ELEVENLABS_API_KEY (reserved), OAUTH_* (see README)
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/healthz'%os.environ.get('PORT','3000'),timeout=4)" || exit 1
CMD ["python", "-m", "app.server"]
