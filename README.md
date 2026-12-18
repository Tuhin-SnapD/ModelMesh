# ModelMesh

[![CI](https://github.com/Tuhin-SnapD/ModelMesh/actions/workflows/ci.yml/badge.svg)](https://github.com/Tuhin-SnapD/ModelMesh/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Status](https://img.shields.io/badge/status-milestone%200-orange.svg)](#repository-structure)

ModelMesh is an AI inference control plane, built in the open from the platform layer up. It is early: what exists today is the scaffold, the compose stack, the observability wiring and CI - not a working inference plane.

> **Current Status:** Milestone 0 (Platform & Observability Bootstrap). Business domain tables, provider adapters, and the Next.js dashboard UI are intentionally deferred to Milestone 1 and later.

## Repository Structure

```text
ModelMesh/
├── .github/workflows/ci.yml           # CI pipeline (lint, typecheck, pytest, compose validation)
├── apps/
│   ├── api/                           # FastAPI control plane service (port 8000)
│   │   ├── alembic/                   # Alembic async migration environment & baseline revision
│   │   ├── src/modelmesh_api/         # Application settings, DB, Redis, Kafka, routes, middleware
│   │   ├── tests/                     # API unit & migration tests
│   │   ├── alembic.ini
│   │   ├── Dockerfile
│   │   └── pyproject.toml
│   └── dashboard/                     # Reserved Next.js dashboard slot (post-M0)
├── packages/
│   └── common/                        # Shared SQLAlchemy base, JSON logging, OTel bootstrap
│       ├── src/modelmesh_common/
│       ├── tests/
│       └── pyproject.toml
├── infra/
│   ├── grafana/                       # Provisioned datasources & M0 overview dashboard
│   ├── otel/                          # OpenTelemetry Collector pipeline config
│   └── prometheus/                    # Prometheus scrape configuration
├── docs/
│   ├── architecture/MM-ARCH-001.md    # Milestone 0 architecture specification record
│   └── milestone-0-implementation-report.md
├── .env.example
├── docker-compose.yml                 # Local infrastructure stack
├── pyproject.toml                     # uv workspace configuration
└── uv.lock                            # Locked dependency graph
```

## Prerequisites

- **Python:** `3.13+` (managed via `uv`)
- **uv:** `0.13.13+`
- **Docker & Docker Compose:** `docker-compose` (`v5.7.1` standalone or `docker compose` v2)

## Local Development Setup

### 1. Configure Environment Variables

```powershell
Copy-Item .env.example .env
```

Adjust credentials only for local development. Never commit `.env` or real provider credentials.

### 2. Install Python 3.13 & Workspace Dependencies

```powershell
uv python install 3.13
uv sync --frozen --all-packages
```

### 3. Start Local Infrastructure

Start PostgreSQL 17 (host port `5433` -> container `5432`), Redis 7.4, Apache Kafka (KRaft), OpenTelemetry Collector, Jaeger, Prometheus, and Grafana:

```powershell
docker-compose up -d
docker-compose ps
```

*(Note: On environments with the Docker Compose v2 CLI plugin, `docker compose` may be used interchangeably with `docker-compose`.)*

### 4. Execute Database Migrations

Apply the baseline Alembic migration against PostgreSQL:

```powershell
uv run --no-sync alembic -c apps/api/alembic.ini upgrade head
```

Verify downgrade and re-upgrade workflows:

```powershell
uv run --no-sync alembic -c apps/api/alembic.ini downgrade base
uv run --no-sync alembic -c apps/api/alembic.ini upgrade head
```

Offline SQL preview (does not require a running database):

```powershell
uv run --no-sync alembic -c apps/api/alembic.ini upgrade head --sql
```

### 5. Start the FastAPI Control Plane

```powershell
uv run --no-sync uvicorn modelmesh_api.main:create_app --factory --host 0.0.0.0 --port 8000 --reload
```

Or run the containerized API alongside infrastructure:

```powershell
docker-compose --profile app up -d --build
```

### 6. Verify Endpoints & Observability UIs

- **Liveness:** `GET http://localhost:8000/health/live` (independent of external infrastructure)
- **Readiness:** `GET http://localhost:8000/health/ready` (verifies PostgreSQL, Redis, and Kafka connectivity)
- **Prometheus Metrics:** `GET http://localhost:8000/metrics`
- **Prometheus UI:** `http://localhost:9090`
- **Grafana UI:** `http://localhost:3000` (default local credentials in `.env.example`)
- **Jaeger UI:** `http://localhost:16686`

## Quality Checks & Tests

```powershell
uv run --no-sync ruff check .
uv run --no-sync mypy apps/api/src packages/common/src
uv run --no-sync pytest -v
docker-compose config -q
```
