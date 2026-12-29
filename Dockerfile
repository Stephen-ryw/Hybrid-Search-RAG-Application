# syntax=docker/dockerfile:1.7
FROM debian:bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# uv, pinned. It also installs the exact Python version your project asks for.
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /uvx /usr/local/bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    FASTEMBED_CACHE_PATH=/opt/models

WORKDIR /app

# 1) Dependencies first, so this layer is cached until pyproject.toml / uv.lock change.
#    --locked fails the build if the lockfile is out of date. Dev and optional (ocr)
#    groups are not installed.
COPY pyproject.toml uv.lock .python-version* ./
RUN uv sync --locked --no-dev --no-install-project

# 2) Bake the embedding model into the image so cold starts never download it.
#    This also fails the build early if the model cannot be loaded.
ARG EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
RUN python -c "from fastembed import TextEmbedding; m = TextEmbedding(model_name='${EMBEDDING_MODEL}'); assert len(list(m.embed(['warm up']))[0]) > 0"

# 3) Application code.
COPY app ./app

# Run as an unprivileged user.
RUN useradd --system --uid 10001 --no-create-home app \
 && chown -R app /opt/models
USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

# One worker only: the embedding model is memory-heavy and rate limiting is per-process.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-keep-alive", "30", "--no-server-header"]
