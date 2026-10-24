# The agent's HTTP API (agents/incident_agent/flask_app.py) under waitress.
# Only the service dependencies are installed (pyproject [project.dependencies]); the pipeline group is not.
#   docker compose -f deploy/docker-compose.yml up -d --build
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

RUN useradd --create-home --uid 10001 app && mkdir -p /app/var /app/logs && chown -R app /app/var /app/logs
USER app

ENV AGENT_DB_PATH=/app/var/agent.sqlite
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

# one thread per request; a streamed turn holds its thread for up to a minute or two
CMD ["waitress-serve", "--host=0.0.0.0", "--port=8000", "--threads=16", "--call", "agents.incident_agent.flask_app:create_app"]
