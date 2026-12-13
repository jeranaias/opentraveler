# API + review UI in one image.
#   docker build -t opentraveler:local .
#   docker run -p 127.0.0.1:8000:8000 -v opentraveler-data:/data opentraveler:local
#
# Deployment & security notes:
# - Single writer per /data volume: SQLite store + append-only audit table + uploads live under /data.
#   Never share one /data volume across multiple API replicas; opentraveler-mcp talks over HTTP only.
# - Runtime defaults to mock Carbon only when CARBON_BACKEND is unset; for ERP releases configure
#   CARBON_BACKEND=http, CARBON_API_URL, and CARBON_API_KEY via runtime secrets / mode-0600 env.
# - For network exposure beyond 127.0.0.1, place behind a TLS reverse proxy and set MFGR_AUTH_HEADER
#   + MFGR_AUTH_PROXY_SECRET (docs/on-prem-itar.md).

# ---- web UI (built when web/ is present in build context) ----
FROM node:22.24.0-slim AS web
WORKDIR /src
# pyproject.toml is listed so the COPY never matches nothing when web/ is omitted from context
COPY pyproject.toml web* /src/web/
RUN set -eu; \
    mkdir -p /src/web/dist; \
    extra_entries="$(find /src/web -mindepth 1 -maxdepth 1 ! -name dist ! -name pyproject.toml -print -quit)"; \
    if [ -n "$extra_entries" ] && [ ! -f /src/web/package.json ]; then \
      echo "web build tree present without package.json" >&2; \
      exit 1; \
    fi; \
    if [ -f /src/web/package.json ]; then \
      if [ ! -f /src/web/package-lock.json ]; then \
        echo "web/package.json present without package-lock.json" >&2; \
        exit 1; \
      fi; \
      cd /src/web && rm -rf node_modules dist && \
      npm ci --no-audit --no-fund && npm run build && \
      test -f /src/web/dist/index.html; \
    fi

# ---- API ----
FROM python:3.12.16-slim
# OCCT (via build123d) needs these shared libraries at runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgl1 libglib2.0-0 libxrender1 libxext6 libsm6 libfontconfig1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    PATH=/opt/venv/bin:$PATH \
    MFGR_DATA_DIR=/data \
    MFGR_WEB_DIST=/app/web/dist

WORKDIR /app
COPY pyproject.toml uv.loc[k] README.m[d] LICENSE NOTICE THIRD_PARTY_NOTICES.md /app/
COPY src /app/src
RUN uv sync --frozen --no-dev --python /usr/local/bin/python3.12
COPY --from=web /src/web/dist /app/web/dist

RUN groupadd --system app && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app \
    && mkdir -p /data && chown -R app:app /app /data /opt/venv

VOLUME /data
EXPOSE 8000
USER app
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4); sys.exit(0 if r.status==200 else 1)"
# Bind 0.0.0.0 inside the container so Docker port forwarding (127.0.0.1:8000:8000) and compose peers work;
# enforce reverse-proxy auth (MFGR_AUTH_HEADER + MFGR_AUTH_PROXY_SECRET) when publishing beyond localhost.
CMD ["uvicorn", "mfgr.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
