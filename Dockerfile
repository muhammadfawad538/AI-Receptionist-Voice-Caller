# Multi-stage build: the builder stage has uv + build tools; the runtime
# stage ships only the app and its resolved virtualenv. Smaller image,
# smaller attack surface, and no compiler toolchain in production.

FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /uvx /usr/local/bin/

WORKDIR /app

# Copy only dependency manifests first, so this layer caches across code
# changes that don't touch dependencies.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --no-dev

COPY src ./src
COPY README.md ./
RUN uv sync --locked --no-dev


FROM python:3.12-slim AS runtime

# Non-root user: if the app is ever compromised via a dependency or an
# injected tool call, it can't write outside its own venv/workdir.
RUN groupadd --system app && useradd --system --gid app --home /app app

WORKDIR /app
COPY --from=builder --chown=app:app /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000

USER app

EXPOSE 8000

# /health/live, not /health/ready: Docker's own HEALTHCHECK deciding
# whether to consider the container healthy should answer "is the process
# up", not "is the database reachable" — a DB blip restarting the
# container would make an outage worse, not better (see api/health.py).
# Reads $PORT, not a literal 8000: a PaaS (Render, Cloud Run, ...)
# assigns the listening port via that env var, overriding the default
# above — both this check and CMD below have to track whatever it set.
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://localhost:' + os.environ['PORT'] + '/health/live')" || exit 1

CMD ["sh", "-c", "uvicorn dispatch.api.main:app --host 0.0.0.0 --port ${PORT}"]
