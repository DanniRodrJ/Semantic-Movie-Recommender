# Image of the recsys Python services (ingestion, reindex, taste worker).
# The scheduler service runs supercronic in it for the weekly ingestion (spec 001 · RF-6, D-20).

FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /bin/uv

# supercronic: cron built for containers (logs every run, forwards signals).
ARG SUPERCRONIC_VERSION=v0.2.51
ARG TARGETARCH=amd64
ARG SUPERCRONIC_SHA256_amd64=cc232108374e8e2b537045f2d5eaa1229f619db314c3ba6a14d38b35dc0aa123
ARG SUPERCRONIC_SHA256_arm64=4ae22576a78223d8ccdf5f3b3660a5cbb5288416bf0ca96afc4a36d195932b94
ADD https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-linux-${TARGETARCH} /usr/local/bin/supercronic
RUN set -eu; \
    case "${TARGETARCH}" in \
      amd64) expected="${SUPERCRONIC_SHA256_amd64}" ;; \
      arm64) expected="${SUPERCRONIC_SHA256_arm64}" ;; \
      *) echo "unsupported architecture ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    echo "${expected}  /usr/local/bin/supercronic" | sha256sum -c -; \
    chmod +x /usr/local/bin/supercronic

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1

# Dependencies first, so code changes do not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY docker/ ./docker/
RUN uv sync --frozen --no-dev --no-editable && chmod +x docker/*.sh

RUN useradd --create-home --uid 10001 recsys
USER recsys

CMD ["python", "-m", "recsys.worker"]
