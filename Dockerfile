# The agent's HTTP API (agents/incident_agent/flask_app.py) under waitress, serving the web UI (frontend/) too.
# Only the service dependencies are installed (pyproject [project.dependencies]); the pipeline group is not.
#   docker compose -f deploy/docker-compose.yml up -d --build

# the web UI: a static build (frontend/dist) that the API serves at / (FRONTEND_DIST)
FROM node:24-slim AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.10.4 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    FASTEMBED_CACHE_PATH=/app/.fastembed

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-default-groups --no-install-project

# the BM25 query model is baked into the image, so the service needs no Hugging Face access at runtime
RUN python -c "from fastembed import SparseTextEmbedding; SparseTextEmbedding('Qdrant/bm25')"

# the service imports agents/, search/ and pipeline/common.py (canonical_url) only
COPY agents ./agents
COPY search ./search
COPY pipeline/__init__.py pipeline/common.py ./pipeline/
COPY --from=frontend /frontend/dist ./frontend_dist

RUN useradd --create-home --uid 10001 app && mkdir -p /app/var /app/logs && chown -R app /app/var /app/logs
USER app

ENV AGENT_DB_PATH=/app/var/agent.sqlite \
    FRONTEND_DIST=/app/frontend_dist
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

# waitress with 16 threads; serve.py keeps the proxy headers of the host's nginx for ProxyFix
CMD ["python", "-m", "agents.incident_agent.serve", "--port", "8000", "--threads", "16"]
