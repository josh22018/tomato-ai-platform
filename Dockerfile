FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.10.9 /uv /usr/local/bin/uv
WORKDIR /app

# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

# Download the embedding model now, so that starting the gateway needs no network. Same name as gateway/cache.py.
ENV FASTEMBED_CACHE_PATH=/opt/fastembed
RUN .venv/bin/python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')" \
    && chmod -R a+rX /opt/fastembed
ENV HF_HUB_OFFLINE=1

COPY . .
RUN useradd --create-home tomato
USER tomato
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
