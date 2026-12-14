# ModelMesh — Milestone 0 Implementation Report

**Date:** 2026-12-15  
**Specification:** `MM-ARCH-001` (confirmed baseline)

## 1. Summary

Milestone 0 bootstraps the ModelMesh monorepo, `uv` Python 3.13 workspace, pinned Docker Compose infrastructure and observability stack, Alembic baseline migration workflow, FastAPI control plane skeleton, structured JSON logging with redaction and correlation IDs, OpenTelemetry instrumentation, GitHub Actions CI, and automated unit/migration tests.

## 2. Architectural Deviations

None against the confirmed `MM-ARCH-001` decisions.

- `apps/dashboard` is scaffolded as a reserved monorepo placeholder (`apps/dashboard/README.md`) to satisfy the separate Next.js application layout decision without implementing Milestone 1+ UI functionality.
- `docker-compose` (standalone `v5.7.1`) is used in local instructions alongside `docker compose` in Linux CI because the `docker compose` CLI plugin is unavailable in the local Windows environment.

## 3. Verification Scope & Limitations

- **Verified:**
  - `uv` workspace lockfile (`uv.lock`) and Python `3.13.18` environment sync.
  - Static validation of `docker-compose.yml` via `docker-compose config -q`.
  - Ruff linting (`ruff check .`).
  - Strict Mypy type checking (`mypy apps/api/src packages/common/src`).
  - Pytest suite (`20` unit and offline Alembic migration tests).
  - Live Docker Compose stack (`postgres:17.12-bookworm` on host `5433->5432`, `redis:7.4.12-bookworm`, `apache/kafka:4.0.2`, `otel/opentelemetry-collector-contrib:0.122.1`, `jaegertracing/jaeger:2.20.0`, `prom/prometheus:v3.16.0`, `grafana/grafana:13.4.0`, and `modelmesh-api`).
  - Live Alembic `upgrade head` -> `downgrade base` -> `upgrade head` (`20261215_0001 (head)`).
  - Live API `/health/live`, `/health/ready`, and `/metrics` endpoints (`200 OK`), Prometheus targets (all `up`), Grafana Prometheus & Jaeger datasource health (`200 OK`) and live trace query (`200 OK`), and OTel Collector -> Jaeger trace delivery.
- **Local Host Port Notes:**
  - PostgreSQL host port uses `5433` (`container:5432`) to avoid colliding with pre-existing local PostgreSQL on `5432`.
  - Prometheus targets `api:8000` (stale `host.docker.internal:8000` removed). On workstations where `3000`, `8000`, or `9090` are already occupied by unrelated processes, `.env` overrides `GRAFANA_PORT`, `MODELMESH_PORT`, and `PROMETHEUS_PORT`.

## 4. Compatibility Decisions

- **Jaeger `2.20.0` vs `2.23.0`:** Jaeger `v2.21.0+` removed legacy `/api/services` and `/api/traces` HTTP endpoints; Grafana `13.4.0` (`tsdb.jaeger` `13.0.9`) returned `404 Not Found` on health checks and trace search queries even with `jaegerEnableGrpcEndpoint` enabled. Pinning `jaegertracing/jaeger:2.20.0` retains Jaeger v2 OTLP architecture while restoring full Grafana datasource health and trace query compatibility.
