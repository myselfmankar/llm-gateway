FROM python:3.12-slim AS base
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# Dependencies are installed before the source is copied, so code changes reuse this layer.
COPY pyproject.toml LICENSE ./
RUN --mount=type=cache,target=/root/.cache/pip pip install .
# tiktoken downloads its vocabulary on first use, so fetch it at build time.
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken
RUN python -c "import tiktoken; tiktoken.get_encoding('o200k_base')"

FROM base AS dev
RUN --mount=type=cache,target=/root/.cache/pip pip install ".[dev]"
COPY . .

FROM base AS app
COPY mock_provider ./mock_provider
COPY gateway ./gateway
COPY config ./config
USER nobody
