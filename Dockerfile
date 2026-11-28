# API + review UI in one image.
#   docker build -t opentraveler:local .
#   docker run -p 8000:8000 -v opentraveler-data:/data opentraveler:local

# ---- web UI (built only if web/ exists) ----
FROM node:20-slim AS web
WORKDIR /src
# pyproject.toml is listed so the COPY never matches nothing when web/ is absent
COPY pyproject.toml web* /src/web/
RUN mkdir -p /src/web/dist && if [ -f /src/web/package.json ]; then \
      cd /src/web && rm -rf node_modules dist && \
      (if [ -f package-lock.json ]; then npm ci; else npm install; fi) && npm run build; \
    fi

# ---- API ----
FROM python:3.12-slim
# OCCT (via build123d) needs these shared libraries at runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgl1 libglib2.0-0 libxrender1 libxext6 libsm6 libfontconfig1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    PATH=/opt/venv/bin:$PATH \
    MFGR_DATA_DIR=/data \
    MFGR_WEB_DIST=/app/web/dist \
    CARBON_BACKEND=mock

WORKDIR /app
COPY pyproject.toml uv.loc[k] README.m[d] /app/
COPY src /app/src
RUN uv sync --no-dev --python /usr/local/bin/python3.12
COPY --from=web /src/web/dist /app/web/dist

VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status==200 else 1)"
CMD ["uvicorn", "mfgr.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
