FROM python:3.13.18-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY apps/api/pyproject.toml apps/api/pyproject.toml
COPY packages/common/pyproject.toml packages/common/pyproject.toml

RUN uv sync --frozen --no-dev --no-install-workspace --all-packages

COPY packages/common packages/common
COPY apps/api apps/api

RUN uv sync --frozen --no-dev --all-packages

EXPOSE 8000

CMD ["uv", "run", "--no-sync", "uvicorn", "modelmesh_api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
