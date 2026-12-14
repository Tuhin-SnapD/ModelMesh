# MM-ARCH-001 — ModelMesh Architecture Specification (Milestone 0 Baseline)

## 1. Scope & Status

This document records the approved Milestone 0 architecture baseline (`MM-ARCH-001`) for ModelMesh, an independent AI inference control plane. Milestone 0 establishes the repository layout, dependency management, local container stack, database bootstrap, FastAPI service skeleton, and observability pipeline without implementing Milestone 1+ domain models or inference routing.

## 2. Monorepo & Workspace Architecture

- **Layout:** Monorepo separating applications (`apps/`) and shared libraries (`packages/`).
  - `apps/api` (`modelmesh-api`): FastAPI HTTP control plane listening on port `8000`.
  - `apps/dashboard`: Reserved slot for the Next.js dashboard application (implemented in later milestones).
  - `packages/common` (`modelmesh-common`): Shared database base/naming conventions, structured JSON logging, and OpenTelemetry bootstrap.
- **Python Runtime & Tooling:** Python `3.13+` managed with `uv` workspaces and locked via `uv.lock`.

## 3. Infrastructure & Technology Decisions

| Component | Approved Choice | Local Compose Image / Library |
|---|---|---|
| Relational Database | PostgreSQL 17 | `postgres:17.12-bookworm` |
| Cache / Ephemeral State | Redis 7.4 | `redis:7.4.12-bookworm` |
| Event Streaming | Apache Kafka (KRaft mode, no ZooKeeper) | `apache/kafka:4.0.2` |
| Kafka Client | `aiokafka` | `aiokafka==0.15.0` |
| Redis Client | `redis.asyncio` | `redis==5.3.1` |
| ORM | SQLAlchemy (async) | `sqlalchemy[asyncio]==2.1.10`, `asyncpg==0.32.0` |
| Migrations | Alembic | `alembic==1.20.1` |
| API Framework | FastAPI | `fastapi==0.168.1`, `uvicorn==0.57.0` |
| Structured Logging | `structlog` JSON | `structlog==25.5.0` |
| Distributed Tracing | OpenTelemetry SDK + OTLP gRPC | `opentelemetry-sdk==1.46.1` |
| Telemetry Collector | OpenTelemetry Collector Contrib | `otel/opentelemetry-collector-contrib:0.122.1` |
| Trace Backend | Jaeger (v2) | `jaegertracing/jaeger:2.20.0` (pinned prior to v2.21+ removal of `/api/services` & `/api/traces` for Grafana 13.4.0 compatibility) |
| Metrics | Prometheus | `prom/prometheus:v3.16.0`, `prometheus-client==0.26.0` |
| Visualization | Grafana | `grafana/grafana:13.4.0` |

No PostgreSQL extensions (including `pgvector`) are enabled in Milestone 0.

## 4. API & Health Semantics

- **Bind Port:** `8000`
- **`GET /health/live`:** Process liveness probe. Must never depend on PostgreSQL, Redis, Kafka, or collector availability.
- **`GET /health/ready`:** Dependency readiness probe. Concurrently verifies PostgreSQL (`SELECT 1`), Redis (`PING`), and Kafka (bootstrap + metadata fetch) within `MODELMESH_READINESS_TIMEOUT_SECONDS`. Returns `200 OK` when healthy or `503 Service Unavailable` when any critical dependency fails or times out.
- **`GET /metrics`:** Exposes Prometheus text exposition format metrics (`modelmesh_http_requests_total`, `modelmesh_http_request_duration_seconds`).

## 5. Database Bootstrap

- Standardized PostgreSQL naming conventions (`ix`, `uq`, `ck`, `fk`, `pk`) are configured on `modelmesh_common.db.Base.metadata`.
- Alembic is configured for async migrations (`apps/api/alembic/env.py`) reading `MODELMESH_DATABASE_URL`.
- Revision `20261215_0001` establishes an empty baseline migration supporting clean `upgrade` and `downgrade` workflows. Business tables are deferred to Milestone 1+.

## 6. Observability & Security Hygiene

- **Trace Topology:** `modelmesh-api -> OpenTelemetry Collector (:4317) -> Jaeger (:4317 internal / :16686 UI)`.
- **Metrics Topology:** Prometheus scrapes `modelmesh-api` (`/metrics`) and `otel-collector` (`:8888`, `:8889`).
- **Visualization:** Grafana provisions Prometheus (`http://prometheus:9090`) and Jaeger (`http://jaeger:16686`) datasources plus a Milestone 0 service overview dashboard.
- **Logging:** `structlog` emits UTC ISO-8601 JSON logs enriched with `request_id` (`X-Request-ID` correlation header) and active OpenTelemetry `trace_id`/`span_id`. Sensitive fields (`api_key`, `authorization`, `password`, `secret`, `token`, `credential`, `prompt`) are redacted by default.
