# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv
FROM python:3.12-slim-bookworm

ENV EMBEDDING_MODEL_CACHE_DIR=/opt/verity/embedding \
    VERITY_TOKENIZER_DATA=/opt/verity/tokenizer \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
ARG INSTALL_DOCLING=0
ARG INSTALL_EMBEDDING=0
RUN --mount=type=cache,target=/root/.cache/uv \
    set --; \
    if [ "$INSTALL_DOCLING" = "1" ]; then set -- "$@" --extra docling; fi; \
    if [ "$INSTALL_EMBEDDING" = "1" ]; then set -- "$@" --extra embedding; fi; \
    uv sync --locked --no-dev "$@"

RUN useradd --create-home --uid 10001 verity && install -d -o verity -g verity /models /embedding-models
COPY app ./app
RUN --mount=type=cache,target=/var/cache/verity-tokenizer \
    VERITY_TOKENIZER_DATA=/var/cache/verity-tokenizer python -m app.chunking.tokenizer --install \
    && install -D -m 644 /var/cache/verity-tokenizer/cl100k_base.tiktoken \
       /opt/verity/tokenizer/cl100k_base.tiktoken
RUN --mount=type=cache,target=/var/cache/verity-embedding \
    EMBEDDING_MODEL_CACHE_DIR=/var/cache/verity-embedding python -m app.embedding.assets --tokenizer-only \
    && cp -r /var/cache/verity-embedding /opt/verity/embedding
COPY alembic.ini ./
COPY migrations ./migrations
USER verity

EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
