FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/storage /app/data \
    && chown -R appuser:appuser /app

USER appuser

COPY --chown=appuser:appuser pyproject.toml ./

ENV UV_LINK_MODE="copy"

RUN uv venv /app/.venv \
    && uv pip install --no-cache --python /app/.venv/bin/python -r pyproject.toml

COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser config ./config

ENV PATH="/app/.venv/bin:$PATH" \
    PORT=8000 \
    PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD sh -c 'curl -fsS http://localhost:${PORT:-8000}/health || exit 1'

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips '*'"]
