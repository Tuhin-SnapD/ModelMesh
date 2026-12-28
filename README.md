# ModelMesh

[![CI](https://github.com/Tuhin-SnapD/ModelMesh/actions/workflows/ci.yml/badge.svg)](https://github.com/Tuhin-SnapD/ModelMesh/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Status](https://img.shields.io/badge/status-milestone%201-brightgreen.svg)](#repository-structure)

**ModelMesh** is an independent AI inference control plane and multi-provider LLM gateway. It sits between your applications and upstream model providers (OpenAI, Anthropic, Ollama) to enforce multi-tenant isolation, API key lifecycles, AES-256-GCM credential protection, intelligent routing (`cost`, `latency`, `balanced`, `priority`), circuit-breaker failover, Redis RPM/TPM rate limiting, exact USD budgets, immutable usage accounting, and full OpenTelemetry/Prometheus observability.

![ModelMesh Control Plane Dashboard](docs/assets/dashboard-overview.png)

---

## Core Capabilities

- **Multi-Tenancy & Isolation:** Organization (`organizations`) and Team (`teams`) hierarchy with repository-enforced `organization_id` scoping on every SQL query and Redis key.
- **API Key Lifecycle:** `mm_live_...` Bearer keys hashed via keyed `HMAC-SHA256`, one-time plaintext reveal on creation/rotation, instant revocation, expiry checks, and per-key RPM/TPM overrides.
- **Encrypted Provider & Model Registry:** Register OpenAI, Anthropic, and Ollama providers with `AES-256-GCM` encrypted credentials at rest (`v1:...`), SSRF-hardened `base_url` validation (`MODELMESH_ALLOW_PRIVATE_PROVIDER_URLS=false` by default, HTTP redirects disabled), and logical-to-upstream model aliases with `NUMERIC(18, 8)` USD/1M token pricing.
- **OpenAI-Compatible Inference Gateway:** `GET /v1/models` and `POST /v1/chat/completions` supporting both non-streaming JSON and real-time Server-Sent Events (`stream: true`, `stream_options.include_usage`) across OpenAI, Anthropic (`/v1/messages`), and Ollama (`/api/chat` NDJSON) adapters.
- **Routing, Circuit Breakers & Safe Failover:** Policy-driven `cost`, `latency` (Redis EWMA), `balanced`, and `priority` routing; Redis-backed `CLOSED -> OPEN -> HALF_OPEN` circuit breakers; automatic failover executed **only before the first SSE response byte** is emitted.
- **Redis Rate Limiting (Fail-Closed):** Atomic Lua-script RPM and TPM enforcement (`429 rate_limit_exceeded` + `Retry-After`) that fails closed (`503 rate_limiter_unavailable`) on Redis outages by default (`MODELMESH_RATE_LIMIT_FAIL_OPEN=false`).
- **Concurrency-Safe Budgets & Idempotent Ledger:** UTC `daily`/`monthly` budgets with lazy window rollover, atomic `FOR UPDATE` spend reservations (`reserved_usd`), and idempotent `usage_ledger` settlement keyed by `UNIQUE(request_id)`. When upstream streams omit token counts, deterministic fallback estimation (`max(1, chars // 4)`) is explicitly flagged with `usage_estimated=true`.
- **Event Streaming & Observability:** Metadata-only Kafka events (`modelmesh.inference.requests.v1`, `modelmesh.usage.recorded.v1`), `structlog` JSON logs with prompt/secret redaction, OpenTelemetry traces -> OTel Collector -> Jaeger, Prometheus `/metrics`, and Grafana provisioning.
- **Control Plane Dashboard (`apps/dashboard`):** Next.js 15 + React 19 + Tailwind v4 UI for live infrastructure readiness, overview analytics, interactive SSE inference playground, provider/model management, routing/budget configuration, and API key lifecycle operations.

---

## Repository Structure

```text
ModelMesh/
├── .github/workflows/ci.yml              # CI: Ruff, Mypy, Pytest, Compose config, Next.js build
├── apps/
│   ├── api/                              # FastAPI control plane & inference proxy (port 8000)
│   │   ├── alembic/                      # Async Alembic migrations (20261215_0001 -> 20261225_0002)
│   │   ├── src/modelmesh_api/
│   │   │   ├── accounting.py             # Decimal USD math, budget reservation & idempotent settlement
│   │   │   ├── admin_routes.py           # /v1/admin/* management endpoints
│   │   │   ├── auth.py                   # Bootstrap admin & tenant API key AuthContext resolution
│   │   │   ├── config.py                 # Pydantic settings & Postgres URL assembly
│   │   │   ├── data_routes.py            # /v1/models & /v1/chat/completions
│   │   │   ├── errors.py                 # OpenAI-compatible error envelope & handlers
│   │   │   ├── events.py                 # aiokafka metadata event publisher
│   │   │   ├── health.py                 # Liveness & readiness dependency probes
│   │   │   ├── inference.py              # Routing, failover, SSE streaming & settlement pipeline
│   │   │   ├── main.py                   # FastAPI factory & lifespan wiring
│   │   │   ├── messaging.py              # Redis & Kafka connectivity managers
│   │   │   ├── middleware.py             # X-Request-ID correlation & Prometheus metrics
│   │   │   ├── orm.py                    # SQLAlchemy 2.x async ORM models
│   │   │   ├── providers/                # OpenAI, Anthropic, and Ollama adapters
│   │   │   ├── repositories.py           # Tenant-isolated SQL repositories
│   │   │   ├── resilience.py             # Redis Lua RPM/TPM limiter, circuit breakers, EWMA latency
│   │   │   ├── routing.py                # Cost, latency, balanced, and priority candidate scoring
│   │   │   ├── schemas_admin.py          # Admin API Pydantic DTOs
│   │   │   └── security.py               # HMAC-SHA256 key hashing, AES-256-GCM, SSRF validator
│   │   ├── tests/                        # Unit, security, adapter, and live integration tests
│   │   ├── alembic.ini
│   │   ├── Dockerfile
│   │   └── pyproject.toml
│   └── dashboard/                        # Next.js 15 Control Plane UI (port 3002)
│       ├── src/app/api/mesh/             # Streaming-capable server proxy to FastAPI
│       ├── src/components/               # ControlPlaneApp UI
│       ├── src/lib/                      # Typed API client & DTOs
│       ├── package.json
│       └── pnpm-lock.yaml
├── packages/
│   └── common/                           # Shared SQLAlchemy Base, JSON logging, OTel bootstrap
├── infra/
│   ├── grafana/                          # Provisioned Prometheus/Jaeger datasources & dashboard
│   ├── otel/                             # OpenTelemetry Collector config
│   └── prometheus/                       # Prometheus scrape config
├── docs/
│   ├── assets/dashboard-overview.png
│   ├── architecture/
│   │   ├── MM-ARCH-001.md                # Milestone 0 architecture baseline
│   │   └── MM-M1-SPEC-001.md             # Milestone 1 approved specification
│   ├── milestone-0-implementation-report.md
│   └── milestone-1-implementation-report.md
├── .env.example
├── docker-compose.yml
├── pyproject.toml
└── uv.lock
```

---

## Quickstart (Local Development)

### Prerequisites

- **Python `3.13+`** & **`uv` (`0.13.13+`)**
- **Node.js `22+`** & **`pnpm` (`12+`)**
- **Docker** & **`docker-compose`** (`v5.7.1` standalone or `docker compose` v2)

### 1. Configure Environment

```powershell
Copy-Item .env.example .env
```

Generate local M1 security keys and add them to `.env` (never commit `.env`):

```powershell
# 32-byte AES-256-GCM key:
uv run python -c "import os, base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
# Random HMAC pepper & bootstrap admin token:
uv run python -c "import secrets; print('PEPPER=' + secrets.token_urlsafe(32)); print('ADMIN=mm_admin_' + secrets.token_urlsafe(24))"
```

### 2. Install Dependencies

```powershell
uv python install 3.13
uv sync --frozen --all-packages

cd apps/dashboard
pnpm install --frozen-lockfile --config.strict-dep-builds=false
cd ../..
```

### 3. Start Infrastructure & Run Migrations

PostgreSQL 17 exposes host port `5433` (container `5432`) to avoid conflicts with local port `5432`:

```powershell
docker-compose up -d --wait
uv run --no-sync alembic -c apps/api/alembic.ini upgrade head
```

### 4. Start the API & Control Plane UI

Terminal 1 — FastAPI control plane (port `8000`, or `8001` if `8000` is occupied):

```powershell
uv run --no-sync uvicorn modelmesh_api.main:create_app --factory --host 0.0.0.0 --port 8000 --reload
```

Terminal 2 — Next.js Control Plane Dashboard (port `3002`):

```powershell
cd apps/dashboard
$env:MODELMESH_API_URL = "http://127.0.0.1:8000"
pnpm dev
```

Open **`http://localhost:3002`** and click **Connect Credentials** to authenticate with your `MODELMESH_BOOTSTRAP_ADMIN_TOKEN` or an `org:admin` API key.

---

## API Surface Summary

| Group | Endpoints | Auth |
|---|---|---|
| **Operations** | `GET /health/live`, `GET /health/ready`, `GET /metrics` | Unauthenticated |
| **Tenancy & Keys** | `POST/GET /v1/admin/organizations`, `POST/GET /v1/admin/organizations/{org_id}/teams`, `POST/GET /v1/admin/api-keys`, `POST /v1/admin/api-keys/{key_id}/revoke`, `POST /v1/admin/api-keys/{key_id}/rotate` | Bootstrap admin or `org:admin` |
| **Registry & Policy** | `POST/GET /v1/admin/providers`, `PATCH /v1/admin/providers/{id}`, `POST/GET /v1/admin/models`, `PATCH /v1/admin/models/{id}`, `POST/GET /v1/admin/routing-policies`, `POST/GET /v1/admin/budgets`, `GET /v1/admin/usage` | Bootstrap admin or `org:admin` |
| **Inference (OpenAI)** | `GET /v1/models`, `POST /v1/chat/completions` (`stream=false` & `stream=true`) | `inference:execute` API key |

---

## Verification & Quality Gates

```powershell
# Lint & strict typecheck
uv run --no-sync ruff check .
uv run --no-sync mypy apps/api/src packages/common/src

# Unit tests (no external infra required)
uv run --no-sync pytest -m "not integration" -v

# Full suite including live PostgreSQL 17, Redis 7.4 & Kafka KRaft integration
uv run --no-sync pytest -v

# Migration round-trip & Docker Compose validation
uv run --no-sync alembic -c apps/api/alembic.ini downgrade 20261215_0001
uv run --no-sync alembic -c apps/api/alembic.ini upgrade head
docker-compose config -q

# Dashboard typecheck & production build
cd apps/dashboard; pnpm lint; pnpm build
```

---

## Documentation

- [MM-ARCH-001](docs/architecture/MM-ARCH-001.md) — Milestone 0 architecture baseline
- [MM-M1-SPEC-001](docs/architecture/MM-M1-SPEC-001.md) — Milestone 1 approved specification
- [Milestone 0 Implementation Report](docs/milestone-0-implementation-report.md)
- [Milestone 1 Implementation Report](docs/milestone-1-implementation-report.md)
