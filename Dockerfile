# The dashboard image: the built frontend plus the engine (API server and worker).
# Migrations are never run on start; apply them deliberately after a backup.

FROM node:24-alpine AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src/ src/
COPY migrations/ migrations/
COPY alembic.ini ./
RUN uv sync --locked --no-dev
COPY --from=frontend /frontend/dist /app/frontend/dist
RUN useradd --system --uid 10001 --home /app research \
    && mkdir -p /data/artifacts /data/documents && chown -R research /data
USER research
ENV ARE_CONFIG_DIR=/app/config ARE_ARTIFACT_DIR=/data/artifacts ARE_STORAGE_DIR=/data/documents \
    ARE_FRONTEND_DIR=/app/frontend/dist
EXPOSE 8000
CMD ["research-engine", "serve", "--host", "0.0.0.0", "--port", "8000"]
