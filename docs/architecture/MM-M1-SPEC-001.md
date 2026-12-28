# MM-M1-SPEC-001 — ModelMesh Milestone 1: Core Inference Platform Specification

**Status:** Approved (Authorization granted 2026-12-25)  
**Target Milestone:** M1 — Core Inference Platform  
**Baseline Reference:** [MM-ARCH-001](file:///c:/Users/tuhin/OneDrive/Desktop/ModelMesh/docs/architecture/MM-ARCH-001.md)

---

## 1. Decision Provenance: Inherited Baseline vs. Proposed M1 Decisions

### 1.1 Inherited Approved Decisions (`MM-ARCH-001` — Locked)

The following decisions are inherited unchanged from Milestone 0:

- **Monorepo & Workspace:** `uv` workspace with Python `3.13+`, `apps/api` (`modelmesh-api`, port `8000`), `packages/common` (`modelmesh-common`), and reserved `apps/dashboard` (Next.js UI remains deferred).
- **Data & Messaging Infrastructure:** PostgreSQL 17 (`asyncpg` + SQLAlchemy 2.x async + Alembic, no DB extensions such as `pgvector`), Redis 7.4 (`redis.asyncio`), Apache Kafka in KRaft mode (`aiokafka`).
- **Database Conventions:** Shared `modelmesh_common.db.Base` with standardized `NAMING_CONVENTION` (`ix`, `uq`, `ck`, `fk`, `pk`); Alembic async migrations chained from baseline revision `20261215_0001`.
- **Observability & Logging:** `structlog` UTC JSON logs with `X-Request-ID` correlation, OpenTelemetry trace context injection, and default redaction of credentials/keys/prompts (`api_key`, `authorization`, `password`, `secret`, `token`, `credential`, `prompt`); `modelmesh-api -> otel-collector -> jaeger:2.20.0`; Prometheus `/metrics` scraping; Grafana dashboards.
- **Liveness & Readiness:** `GET /health/live` remains dependency-independent; `GET /health/ready` checks critical dependencies (PostgreSQL, Redis, Kafka).

### 1.2 Newly Proposed Decisions (M1 Scope — Subject to Review)

- **Multi-Tenancy Boundary:** Strict organization-level (`organization_id`) isolation with optional team (`team_id`) sub-scoping for budgets, rate limits, and routing policies. Providers and models are strictly tenant-owned (`organization_id NOT NULL`).
- **Authentication & Secrets:**
  - Tenant API keys prefixed `mm_live_...`, hashed via `HMAC-SHA256` with server-side pepper (`MODELMESH_API_KEY_PEPPER`). Raw keys are shown once at creation/rotation.
  - Platform admin endpoints gated by `MODELMESH_BOOTSTRAP_ADMIN_TOKEN` or admin-scoped API keys.
  - Upstream provider API keys encrypted at rest in PostgreSQL using AES-256-GCM (`MODELMESH_ENCRYPTION_KEY`) with key-version prefixing (`v1:...`).
- **HTTP & Adapter Client:** Promote `httpx` to a runtime dependency in `apps/api` for async connection-pooled upstream calls and SSE streaming across OpenAI, Anthropic, and Ollama adapters.
- **Routing & Resilience:** Redis-backed EWMA latency tracking, sliding-window RPM/TPM Lua rate limiting, Redis-backed per-provider circuit breakers (`CLOSED`/`OPEN`/`HALF_OPEN`), and pre-first-byte provider failover.
- **Accounting & Events:** Exact `NUMERIC(18, 8)` USD accounting in PostgreSQL (`usage_ledger` + `budgets`), plus best-effort asynchronous Kafka events (`modelmesh.inference.requests.v1`, `modelmesh.usage.recorded.v1`) containing metadata only (no raw prompts/completions).

---

## 2. Database Schema, Relationships, Indexes, and Constraints

All M1 tables inherit `modelmesh_common.db.Base` (applying `pk_`, `fk_`, `uq_`, `ix_`, `ck_` naming conventions automatically) and use PostgreSQL `UUID` primary keys generated application-side (`uuid.uuid4`) and UTC `TIMESTAMPTZ` timestamps.

### 2.1 Entity-Relationship Overview

```mermaid
erDiagram
    organizations ||--o{ teams : owns
    organizations ||--o{ api_keys : owns
    teams ||--o{ api_keys : scopes
    organizations ||--o{ providers : configures
    providers ||--o{ models : exposes
    organizations ||--o{ models : owns
    organizations ||--o{ routing_policies : defines
    teams ||--o{ routing_policies : overrides
    organizations ||--o{ budgets : enforces
    teams ||--o{ budgets : enforces
    organizations ||--o{ usage_ledger : records
    teams ||--o{ usage_ledger : attributes
    api_keys ||--o{ usage_ledger : authenticates
    providers ||--o{ usage_ledger : serves
    models ||--o{ usage_ledger : resolves
```

### 2.2 Table Definitions

#### `organizations`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | PK | Organization tenant identifier |
| `name` | `VARCHAR(128)` | NOT NULL | Display name |
| `slug` | `VARCHAR(64)` | NOT NULL, UNIQUE | URL-safe lowercase slug (`^[a-z0-9-]+$`) |
| `status` | `VARCHAR(16)` | NOT NULL, CHECK (`active`, `suspended`) | Default `'active'` |
| `default_rpm` | `INTEGER` | NOT NULL, CHECK (`> 0`) | Default `600` |
| `default_tpm` | `INTEGER` | NOT NULL, CHECK (`> 0`) | Default `1000000` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |

#### `teams`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | PK | Team identifier |
| `organization_id` | `UUID` | FK -> `organizations.id` ON DELETE CASCADE, NOT NULL | Tenant root |
| `name` | `VARCHAR(128)` | NOT NULL | Display name |
| `slug` | `VARCHAR(64)` | NOT NULL | Unique within org |
| `status` | `VARCHAR(16)` | NOT NULL, CHECK (`active`, `suspended`) | Default `'active'` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |

- **Constraints & Indexes:** `UNIQUE(organization_id, slug)`; index on `(organization_id, status)`.

#### `api_keys`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | PK | Key identifier |
| `organization_id` | `UUID` | FK -> `organizations.id` ON DELETE CASCADE, NOT NULL | Tenant root |
| `team_id` | `UUID` | FK -> `teams.id` ON DELETE SET NULL, NULLABLE | Optional team scope |
| `name` | `VARCHAR(128)` | NOT NULL | Human label |
| `key_prefix` | `VARCHAR(20)` | NOT NULL | e.g. `mm_live_a1b2c3d4` for display/lookup |
| `key_hash` | `CHAR(64)` | NOT NULL, UNIQUE | Lowercase hex `HMAC-SHA256(pepper, raw_key)` |
| `scopes` | `JSONB` | NOT NULL | e.g. `["inference:execute"]` or `["org:admin"]` |
| `status` | `VARCHAR(16)` | NOT NULL, CHECK (`active`, `revoked`, `expired`) | Default `'active'` |
| `rate_limit_rpm` | `INTEGER` | NULLABLE, CHECK (`> 0`) | Overrides org default if set |
| `rate_limit_tpm` | `INTEGER` | NULLABLE, CHECK (`> 0`) | Overrides org default if set |
| `expires_at` | `TIMESTAMPTZ` | NULLABLE | Optional expiration |
| `revoked_at` | `TIMESTAMPTZ` | NULLABLE | Populated on revocation |
| `last_used_at` | `TIMESTAMPTZ` | NULLABLE | Best-effort async touch |
| `created_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |

- **Indexes:** Unique index on `(key_hash)`; composite index on `(organization_id, status)`; index on `(key_prefix)`.

#### `providers`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | PK | Provider instance identifier |
| `organization_id` | `UUID` | FK -> `organizations.id` ON DELETE CASCADE, NOT NULL | Tenant owner |
| `name` | `VARCHAR(64)` | NOT NULL | Unique label per org |
| `provider_type` | `VARCHAR(24)` | NOT NULL, CHECK (`openai`, `anthropic`, `ollama`) | Adapter selector |
| `base_url` | `VARCHAR(512)` | NOT NULL | Validated upstream base URL |
| `encrypted_api_key` | `TEXT` | NULLABLE | `v1:<b64(nonce+ciphertext)>` (nullable for local Ollama) |
| `config_json` | `JSONB` | NOT NULL | Default `{}` (timeout_ms, extra headers allowlist, API version) |
| `priority` | `INTEGER` | NOT NULL, CHECK (`>= 0`) | Default `100` (lower = preferred) |
| `status` | `VARCHAR(16)` | NOT NULL, CHECK (`active`, `disabled`) | Default `'active'` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |

- **Constraints & Indexes:** `UNIQUE(organization_id, name)`; index on `(organization_id, status, provider_type)`.

#### `models`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | PK | Model route identifier |
| `organization_id` | `UUID` | FK -> `organizations.id` ON DELETE CASCADE, NOT NULL | Tenant owner |
| `provider_id` | `UUID` | FK -> `providers.id` ON DELETE CASCADE, NOT NULL | Backing provider |
| `public_model` | `VARCHAR(128)` | NOT NULL | Logical model requested by client (`gpt-4o-mini`, `smart-default`) |
| `upstream_model` | `VARCHAR(128)` | NOT NULL | Upstream provider model ID (`claude-sonnet-4-5`, `llama3.2:latest`) |
| `capabilities` | `JSONB` | NOT NULL | `{"streaming": true, "max_context": 128000}` |
| `input_cost_per_1m_usd` | `NUMERIC(18, 8)` | NOT NULL, CHECK (`>= 0`) | Price per 1M prompt tokens |
| `output_cost_per_1m_usd` | `NUMERIC(18, 8)` | NOT NULL, CHECK (`>= 0`) | Price per 1M completion tokens |
| `weight` | `INTEGER` | NOT NULL, CHECK (`> 0`) | Default `100` |
| `is_enabled` | `BOOLEAN` | NOT NULL | Default `true` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |

- **Constraints & Indexes:** `UNIQUE(organization_id, provider_id, public_model)`; index on `(organization_id, public_model, is_enabled)`.

#### `routing_policies`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | PK | Policy identifier |
| `organization_id` | `UUID` | FK -> `organizations.id` ON DELETE CASCADE, NOT NULL | Tenant owner |
| `team_id` | `UUID` | FK -> `teams.id` ON DELETE CASCADE, NULLABLE | `NULL` = org default |
| `name` | `VARCHAR(128)` | NOT NULL | Policy name |
| `model_pattern` | `VARCHAR(128)` | NOT NULL | Exact `public_model` or `'*'` |
| `strategy` | `VARCHAR(24)` | NOT NULL, CHECK (`cost`, `latency`, `balanced`, `priority`) | Routing mode |
| `fallback_enabled` | `BOOLEAN` | NOT NULL | Default `true` |
| `max_failover_attempts` | `INTEGER` | NOT NULL, CHECK (`>= 0 AND <= 5`) | Default `2` |
| `weights_json` | `JSONB` | NOT NULL | Default `{"cost": 0.45, "latency": 0.45, "error": 0.10}` |
| `is_active` | `BOOLEAN` | NOT NULL | Default `true` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |

- **Constraints & Indexes:** Partial unique indexes: `uq_routing_policy_org_pattern` on `(organization_id, model_pattern) WHERE team_id IS NULL AND is_active = true`; `uq_routing_policy_team_pattern` on `(organization_id, team_id, model_pattern) WHERE team_id IS NOT NULL AND is_active = true`.

#### `budgets`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | PK | Budget window identifier |
| `organization_id` | `UUID` | FK -> `organizations.id` ON DELETE CASCADE, NOT NULL | Tenant owner |
| `team_id` | `UUID` | FK -> `teams.id` ON DELETE CASCADE, NULLABLE | `NULL` iff `scope_type='organization'` |
| `scope_type` | `VARCHAR(16)` | NOT NULL, CHECK (`organization`, `team`) | Scope discriminator |
| `period` | `VARCHAR(16)` | NOT NULL, CHECK (`daily`, `monthly`) | Budget cadence |
| `period_start` | `TIMESTAMPTZ` | NOT NULL | Inclusive window start |
| `period_end` | `TIMESTAMPTZ` | NOT NULL | Exclusive window end (`> period_start`) |
| `limit_usd` | `NUMERIC(18, 8)` | NOT NULL, CHECK (`> 0`) | Configured cap |
| `reserved_usd` | `NUMERIC(18, 8)` | NOT NULL, CHECK (`>= 0`) | In-flight concurrent reservation (default `0`) |
| `spent_usd` | `NUMERIC(18, 8)` | NOT NULL, CHECK (`>= 0`) | Settled spend (default `0`) |
| `hard_limit` | `BOOLEAN` | NOT NULL | Reject with `429`/`402` when exceeded if `true` |
| `alert_threshold_pct` | `INTEGER` | NOT NULL, CHECK (`>= 1 AND <= 100`) | Default `80` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL | `now()` |

- **Constraints & Indexes:** Check `(scope_type = 'organization' AND team_id IS NULL) OR (scope_type = 'team' AND team_id IS NOT NULL)`; check `period_end > period_start`; partial unique index on `(organization_id, period, period_start) WHERE team_id IS NULL` and `(organization_id, team_id, period, period_start) WHERE team_id IS NOT NULL`.

#### `usage_ledger`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | PK | Immutable ledger entry ID |
| `request_id` | `VARCHAR(128)` | NOT NULL, UNIQUE | Idempotency key from `X-Request-ID` |
| `trace_id` | `CHAR(32)` | NULLABLE | Active OTel trace ID |
| `trace_id` | `CHAR(32)` | NULLABLE | Active OTel trace ID |
| `organization_id` | `UUID` | FK -> `organizations.id` ON DELETE RESTRICT, NOT NULL | Tenant root |
| `team_id` | `UUID` | FK -> `teams.id` ON DELETE RESTRICT, NULLABLE | Team attribution |
| `api_key_id` | `UUID` | FK -> `api_keys.id` ON DELETE RESTRICT, NOT NULL | Caller key |
| `provider_id` | `UUID` | FK -> `providers.id` ON DELETE SET NULL, NULLABLE | Final selected provider |
| `model_id` | `UUID` | FK -> `models.id` ON DELETE SET NULL, NULLABLE | Final selected model |
| `requested_model` | `VARCHAR(128)` | NOT NULL | Model alias sent by caller |
| `upstream_model` | `VARCHAR(128)` | NULLABLE | Actual upstream model |
| `routing_strategy` | `VARCHAR(24)` | NOT NULL | Strategy applied |
| `is_streaming` | `BOOLEAN` | NOT NULL | Streaming flag |
| `status` | `VARCHAR(24)` | NOT NULL, CHECK (`succeeded`, `failed`, `rate_limited`, `budget_exceeded`) | Terminal outcome |
| `http_status` | `INTEGER` | NOT NULL | Returned HTTP status |
| `prompt_tokens` | `INTEGER` | NOT NULL, CHECK (`>= 0`) | Default `0` |
| `completion_tokens` | `INTEGER` | NOT NULL, CHECK (`>= 0`) | Default `0` |
| `total_tokens` | `INTEGER` | NOT NULL, CHECK (`>= 0`) | Default `0` |
| `cost_usd` | `NUMERIC(18, 8)` | NOT NULL, CHECK (`>= 0`) | Computed exact USD |
| `usage_estimated` | `BOOLEAN` | NOT NULL | `true` when fallback `max(1, chars // 4)` used |
| `latency_ms` | `INTEGER` | NOT NULL, CHECK (`>= 0`) | End-to-end duration |
| `ttft_ms` | `INTEGER` | NULLABLE, CHECK (`>= 0`) | Time to first token (streaming) |
| `failover_attempts` | `INTEGER` | NOT NULL, CHECK (`>= 0`) | `0` if primary succeeded |
| `error_code` | `VARCHAR(64)` | NULLABLE | Normalized error code |
| `created_at` | `TIMESTAMPTZ` | NOT NULL | Event timestamp |

- **Indexes:** `(organization_id, created_at DESC)`, `(organization_id, team_id, created_at DESC)`, `(api_key_id, created_at DESC)`, `(request_id)`.

---

## 3. Endpoint Contracts, Examples, and Error Semantics

### 3.1 Existing M0 Endpoints (Preserved)
- `GET /health/live` -> `200` (dependency-independent)
- `GET /health/ready` -> `200` / `503` (PostgreSQL, Redis, Kafka)
- `GET /metrics` -> `200` (Prometheus text exposition)

### 3.2 Control-Plane Management API (`/v1/admin/*`)

Authentication:
- Organization/Team creation requires `Authorization: Bearer <MODELMESH_BOOTSTRAP_ADMIN_TOKEN>` (platform admin).
- Tenant management endpoints accept either the platform bootstrap token (with explicit `organization_id` path/query) OR an active tenant API key carrying the `org:admin` scope (strictly restricted to its own `organization_id`).

| Method & Path | Purpose | Scope Required |
|---|---|---|
| `POST /v1/admin/organizations` | Create organization tenant | Platform admin |
| `GET /v1/admin/organizations/{org_id}` | Fetch organization | Platform admin or `org:admin` (same org) |
| `POST /v1/admin/organizations/{org_id}/teams` | Create team under org | Platform admin or `org:admin` |
| `GET /v1/admin/organizations/{org_id}/teams` | List org teams | Platform admin or `org:admin` |
| `POST /v1/admin/api-keys` | Issue API key (returns plaintext once) | Platform admin or `org:admin` |
| `GET /v1/admin/api-keys` | List API keys (prefix/metadata only) | Platform admin or `org:admin` |
| `POST /v1/admin/api-keys/{key_id}/revoke` | Revoke API key immediately | Platform admin or `org:admin` |
| `POST /v1/admin/api-keys/{key_id}/rotate` | Revoke old key and issue replacement | Platform admin or `org:admin` |
| `POST /v1/admin/providers` | Register upstream provider | Platform admin or `org:admin` |
| `GET /v1/admin/providers` | List providers (`has_api_key` boolean only) | Platform admin or `org:admin` |
| `PATCH /v1/admin/providers/{provider_id}` | Update provider URL, key, status, priority | Platform admin or `org:admin` |
| `POST /v1/admin/models` | Register model alias & token pricing | Platform admin or `org:admin` |
| `GET /v1/admin/models` | List configured models | Platform admin or `org:admin` |
| `PATCH /v1/admin/models/{model_id}` | Update pricing, weight, enabled flag | Platform admin or `org:admin` |
| `POST /v1/admin/routing-policies` | Create/upsert routing policy | Platform admin or `org:admin` |
| `GET /v1/admin/routing-policies` | List routing policies | Platform admin or `org:admin` |
| `POST /v1/admin/budgets` | Create/update org or team budget | Platform admin or `org:admin` |
| `GET /v1/admin/budgets` | List active budgets & spend | Platform admin or `org:admin` |
| `GET /v1/admin/usage` | Query paginated `usage_ledger` aggregates | Platform admin or `org:admin` |

#### Example: Issue API Key (`POST /v1/admin/api-keys`)
Request:
```json
{
  "organization_id": "2c8d14f6-8f8a-4e27-b6c1-443f2d5e9110",
  "team_id": "8e1102a1-2b43-49ac-9a51-f8e1a9d4a001",
  "name": "prod-gateway-key",
  "scopes": ["inference:execute"],
  "rate_limit_rpm": 120,
  "rate_limit_tpm": 250000
}
```
Response (`201 Created`):
```json
{
  "id": "5f9b8c7d-1e2a-4b3c-9d4e-5f6a7b8c9d0e",
  "organization_id": "2c8d14f6-8f8a-4e27-b6c1-443f2d5e9110",
  "team_id": "8e1102a1-2b43-49ac-9a51-f8e1a9d4a001",
  "name": "prod-gateway-key",
  "key_prefix": "mm_live_a1b2c3d4",
  "api_key": "mm_live_a1b2c3d4_<32_url_safe_random_chars>",
  "scopes": ["inference:execute"],
  "status": "active",
  "created_at": "2026-12-25T11:00:00Z"
}
```
*(The `api_key` field is omitted from all subsequent `GET` endpoints.)*

### 3.3 OpenAI-Compatible Data-Plane API (`/v1/*`)

Authentication: `Authorization: Bearer <mm_live_...>` with `inference:execute` scope.

#### `GET /v1/models`
Returns enabled models belonging exclusively to the authenticated caller's `organization_id` in OpenAI list format:
```json
{
  "object": "list",
  "data": [
    {
      "id": "gpt-4o-mini",
      "object": "model",
      "created": 1798196400,
      "owned_by": "openai"
    }
  ]
}
```

#### `POST /v1/chat/completions` (Non-Streaming)
Request (OpenAI Chat Completions subset: `model`, `messages`, `temperature`, `max_tokens`, `top_p`, `stop`, `stream`, `stream_options`, `user`, plus optional ModelMesh routing hint header `X-ModelMesh-Routing-Strategy: cost|latency|balanced|priority` when allowed by policy):
```json
{
  "model": "gpt-4o-mini",
  "messages": [
    {"role": "system", "content": "You are a concise assistant."},
    {"role": "user", "content": "Return the word pong."}
  ],
  "max_tokens": 16,
  "temperature": 0.0,
  "stream": false
}
```
Response (`200 OK`, with `X-Request-ID`, `X-ModelMesh-Provider`, `X-RateLimit-Remaining-Requests`, `X-RateLimit-Remaining-Tokens`):
```json
{
  "id": "chatcmpl-9c8a7b6e5d4c3b2a1f0e",
  "object": "chat.completion",
  "created": 1798196405,
  "model": "gpt-4o-mini",
  "choices": [
    {
      "index": 0,
      "message": {
        "role": "assistant",
        "content": "pong"
      },
      "finish_reason": "stop"
    }
  ],
  "usage": {
    "prompt_tokens": 19,
    "completion_tokens": 1,
    "total_tokens": 20
  }
}
```

#### `POST /v1/chat/completions` (Streaming `stream: true`)
Response (`200 OK`, `Content-Type: text/event-stream; charset=utf-8`, `Cache-Control: no-cache`):
```text
data: {"id":"chatcmpl-9c8a7b6e","object":"chat.completion.chunk","created":1798196405,"model":"gpt-4o-mini","choices":[{"index":0,"delta":{"role":"assistant","content":""},"finish_reason":null}]}

data: {"id":"chatcmpl-9c8a7b6e","object":"chat.completion.chunk","created":1798196405,"model":"gpt-4o-mini","choices":[{"index":0,"delta":{"content":"pong"},"finish_reason":null}]}

data: {"id":"chatcmpl-9c8a7b6e","object":"chat.completion.chunk","created":1798196405,"model":"gpt-4o-mini","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: {"id":"chatcmpl-9c8a7b6e","object":"chat.completion.chunk","created":1798196405,"model":"gpt-4o-mini","choices":[],"usage":{"prompt_tokens":19,"completion_tokens":1,"total_tokens":20}}

data: [DONE]
```
*(The final usage chunk is emitted when `stream_options.include_usage` is `true`.)*

### 3.4 Standardized Error Semantics

All HTTP errors use an OpenAI-compatible JSON envelope including `request_id`:
```json
{
  "error": {
    "message": "Rate limit exceeded for API key.",
    "type": "rate_limit_error",
    "param": null,
    "code": "rate_limit_exceeded",
    "request_id": "a4e3f2..."
  }
}
```

| HTTP Status | `error.type` | `error.code` | Trigger Condition |
|---|---|---|---|
| `400` | `invalid_request_error` | `invalid_request` | Malformed request semantics or unsupported parameter |
| `401` | `authentication_error` | `invalid_api_key` | Missing, malformed, unknown, revoked, or expired Bearer token |
| `403` | `permission_error` | `insufficient_scope` / `tenant_suspended` | Missing scope, suspended org/team, or cross-tenant access attempt |
| `404` | `not_found_error` | `model_not_found` / `resource_not_found` | Requested model or resource does not exist in caller's tenant |
| `409` | `conflict_error` | `resource_conflict` | Duplicate slug/name or duplicate active policy |
| `422` | `invalid_request_error` | `validation_error` | Pydantic request schema validation error |
| `429` | `rate_limit_error` | `rate_limit_exceeded` / `budget_exceeded` | RPM/TPM quota exceeded (returns `Retry-After`) or hard budget cap reached |
| `502` | `upstream_error` | `provider_error` | All candidate providers returned upstream error |
| `503` | `service_unavailable_error` | `no_healthy_providers` / `rate_limiter_unavailable` | All circuit breakers open or Redis unavailable when fail-closed |
| `504` | `timeout_error` | `upstream_timeout` | Upstream provider timed out and failover candidates exhausted |

---

## 4. Authentication, Authorization, and Tenant-Isolation Invariants

1. **Single Authoritative `AuthContext`:** Every authenticated request constructs an immutable `AuthContext(auth_kind, organization_id, team_id, api_key_id, scopes)`. Tenant-scoped requests **never** accept `organization_id` from request headers or payload overrides—only `AuthContext.organization_id` is used. (Platform bootstrap admin endpoints require `MODELMESH_BOOTSTRAP_ADMIN_TOKEN` validated via `hmac.compare_digest`.)
2. **Cryptographic Key Lifecycle:** API keys are generated as `mm_live_<8hex>_<32urlsafe>`. Only `key_prefix` and `HMAC-SHA256(pepper, raw_key)` are stored. Revocation (`status='revoked'`, `revoked_at=now()`) takes effect immediately across all replicas via DB check (or short-TTL Redis negative/positive cache invalidated on revoke/rotate).
3. **Repository-Level Tenant Scoping:** Every repository method touching `teams`, `api_keys`, `providers`, `models`, `routing_policies`, `budgets`, or `usage_ledger` MUST take `organization_id: UUID` as an explicit required parameter and include `.where(Model.organization_id == organization_id)` in every `SELECT`, `UPDATE`, and `DELETE`.
4. **Cross-Tenant Non-Disclosure:** Querying or mutating a resource ID owned by another organization returns `404 resource_not_found` (or `403` when `org_id` path mismatches `AuthContext.organization_id`), never leaking whether the foreign resource exists.
5. **Redis Key Isolation:** Every Redis key incorporates tenant or tenant-owned resource identifiers:
   - Rate limit RPM: `mm:rl:rpm:{organization_id}:{api_key_id}`
   - Rate limit TPM: `mm:rl:tpm:{organization_id}:{api_key_id}`
   - Circuit breaker: `mm:cb:{organization_id}:{provider_id}`
   - Latency EWMA: `mm:lat:{organization_id}:{model_id}`
6. **Secret & Prompt Hygiene:** Upstream provider API keys are encrypted in PostgreSQL (`AES-256-GCM`) and decrypted in memory only inside the adapter invocation scope. Logs, traces, Prometheus labels, and Kafka events MUST NOT include raw API keys, provider credentials, or raw message/prompt/completion text.

---

## 5. Provider Adapter Interfaces and Normalized Contracts

### 5.1 Normalized Domain Models (`packages/common` or `apps/api/src/modelmesh_api/providers/schemas.py`)

```python
class NormalizedMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str

class NormalizedChatRequest(BaseModel):
    model: str  # upstream_model for the adapter
    messages: list[NormalizedMessage]
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None
    stop: list[str] | None = None
    stream: bool = False
    include_usage: bool = False

class NormalizedUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

class NormalizedChatResponse(BaseModel):
    id: str
    model: str
    content: str
    finish_reason: Literal["stop", "length", "content_filter", "error"]
    usage: NormalizedUsage

class NormalizedChatChunk(BaseModel):
    id: str
    model: str
    delta_role: Literal["assistant"] | None = None
    delta_content: str = ""
    finish_reason: Literal["stop", "length", "content_filter", "error"] | None = None
    usage: NormalizedUsage | None = None
```

### 5.2 Adapter Interface & Exception Hierarchy

```python
class ProviderAdapter(Protocol):
    provider_type: Literal["openai", "anthropic", "ollama"]

    async def chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> NormalizedChatResponse: ...

    async def stream_chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> AsyncIterator[NormalizedChatChunk]: ...
```

Error normalization:
- `RetryableProviderError` (HTTP `429`, `500`, `502`, `503`, `504`, `httpx.ConnectError`, `httpx.ReadTimeout` before first byte): triggers circuit breaker failure increment and failover to next candidate.
- `NonRetryableProviderError` (HTTP `400`, `404`, `422` from upstream, or `401`/`403` provider auth misconfiguration): `401`/`403` trips circuit breaker for that misconfigured provider and allows failover to an alternate healthy provider; `400`/`422` invalid prompt payload returns `400` directly without failing over.

### 5.3 Provider-Specific Translation Rules

1. **OpenAI (`provider_type="openai"`):**
   - `POST {base_url}/v1/chat/completions` (or `{base_url}/chat/completions` if `/v1` already present).
   - Header `Authorization: Bearer <api_key>`.
   - If `stream=True` and `include_usage=True`, sets `stream_options={"include_usage": true}`.
   - Parses OpenAI SSE `data: {...}` frames into `NormalizedChatChunk` until `[DONE]`.
2. **Anthropic (`provider_type="anthropic"`):**
   - `POST {base_url}/v1/messages` with `x-api-key: <api_key>` and `anthropic-version: 2023-06-01` (configurable via `config_json`).
   - Concatenates `system` messages into top-level `system` string; maps `user`/`assistant` turns to `messages`.
   - Applies default `max_tokens` (`4096`, configurable) when omitted, since Anthropic requires `max_tokens`.
   - Maps `stop_reason` (`end_turn` -> `stop`, `max_tokens` -> `length`).
   - Translates SSE events (`message_start` -> role + input tokens, `content_block_delta` -> `delta_content`, `message_delta` -> `finish_reason` + output tokens, `message_stop` -> terminal chunk) into `NormalizedChatChunk`.
3. **Ollama (`provider_type="ollama"`):**
   - `POST {base_url}/api/chat` with `{"model": ..., "messages": ..., "stream": ...}` and optional `options` (`temperature`, `num_predict`, `top_p`, `stop`).
   - Optional `Authorization` header only if `encrypted_api_key` is configured.
   - Parses NDJSON stream lines; extracts `prompt_eval_count` and `eval_count` on `done: true` into `NormalizedUsage` (defaulting to `0` if omitted by an older Ollama version).

---

## 6. Routing, Rate-Limit, Budget, Failover, and Usage-Accounting Behavior

### 6.1 Request Execution Pipeline (`POST /v1/chat/completions`)

1. **Authenticate:** Validate Bearer token -> `AuthContext`. Verify organization & team status `'active'`.
2. **Policy & Candidate Lookup:** Load active `routing_policy` (team-specific match > team wildcard `'*'` > org-specific match > org wildcard `'*'` > default `balanced`). Load enabled `models` + `active` `providers` for `(organization_id, requested_model)`. Return `404 model_not_found` if none configured.
3. **Rate Limit Check (Redis):** Estimate `estimated_input_tokens = max(1, sum(len(m.content) for m in messages) // 4)`. Execute atomic Redis Lua check for RPM (`+1`) and TPM (`+estimated_input_tokens`) against effective limits (`api_key.rate_limit_*` ?? `organization.default_*`). On breach, record `rate_limited` row in `usage_ledger`, emit Kafka request event, return `429` with `Retry-After`.
4. **Budget Pre-Check (PostgreSQL):** Query active `budgets` (`period_start <= now() < period_end`) for organization and (if present) team. If any budget with `hard_limit=true` has `spent_usd >= limit_usd`, record `budget_exceeded` in `usage_ledger`, emit Kafka event, return `429 budget_exceeded`.
5. **Candidate Scoring & Circuit Filtering:**
   - Query Redis circuit breaker states (`mm:cb:{org_id}:{provider_id}`) and latency EWMA (`mm:lat:{org_id}:{model_id}`).
   - Exclude `OPEN` circuits whose `opened_until > now`. Allow `HALF_OPEN` probe if `opened_until <= now` (at most 1 concurrent probe via Redis `SET NX`).
   - Score candidates according to strategy:
     - `cost`: sort by `(input_cost_per_1m_usd + output_cost_per_1m_usd)` ASC, then EWMA latency ASC, then provider `priority` ASC.
     - `latency`: sort by EWMA latency ASC (unmeasured candidates receive optimistic cold-start baseline `250 ms` so new providers get sampled), then cost ASC.
     - `balanced`: `score = w_cost * norm_cost + w_lat * norm_lat + w_err * err_penalty`, lower wins.
     - `priority`: sort by provider `priority` ASC, then model `weight` DESC.
   - If zero candidates remain (all `OPEN`), return `503 no_healthy_providers`.
6. **Upstream Execution & Failover:**
   - Try top candidate; on `RetryableProviderError` or provider auth failure: increment Redis failure counter (opening circuit at `failure_threshold`, default `5` consecutive failures for `recovery_timeout=30s`), and if `fallback_enabled` and `attempts <= max_failover_attempts`, failover to next candidate.
   - **Streaming invariant:** For `stream=true`, upstream stream is opened and the **first non-empty/valid chunk** is awaited *before* sending HTTP `200` SSE response headers/body (or before yielding the first SSE `data:` frame). Failover is permitted before the first SSE `data:` frame is emitted; once streaming to the client begins, mid-stream errors emit a final JSON error event and close cleanly without failing over mid-response.
7. **Accounting, EWMA, and Kafka Events (Always on Terminal Outcome):**
   - Compute `cost_usd = (prompt_tokens * input_cost_per_1m_usd + completion_tokens * output_cost_per_1m_usd) / Decimal("1000000")`.
   - Reconcile actual TPM delta (`completion_tokens + actual_prompt_tokens - estimated_input_tokens`) in Redis.
   - Update Redis latency EWMA ($\alpha = 0.3$) and reset circuit breaker to `CLOSED` on success.
   - Atomically increment `budgets.spent_usd` (`UPDATE budgets SET spent_usd = spent_usd + :cost ...`) for matching active org/team budgets and insert `usage_ledger` row.
   - Publish `modelmesh.inference.requests.v1` and `modelmesh.usage.recorded.v1` JSON events via `aiokafka` (bounded async publish; Kafka outage logs a warning and increments `modelmesh_kafka_publish_failures_total` without breaking the client's `200` inference response).

---

## 7. Acceptance Criteria and Implementation Task Breakdown

### 7.1 Testable Acceptance Criteria

1. **Multi-Tenancy & Isolation:** Two separate organizations cannot read, mutate, route to, or view models/providers/keys/usage belonging to each other; cross-tenant ID access returns `403`/`404` and zero data leakage.
2. **API Key Lifecycle:** Issued keys return plaintext once; `GET` endpoints never expose `key_hash` or plaintext; revoked and expired keys fail immediately with `401`; rotated keys invalidate the predecessor and accept the successor.
3. **Provider Registry & Secrets:** Providers (`openai`, `anthropic`, `ollama`) store `encrypted_api_key` encrypted at rest; API responses never return raw keys; logs/traces/Kafka payloads contain zero provider keys or prompt content.
4. **OpenAI-Compatible Inference & Streaming:** `GET /v1/models` and `POST /v1/chat/completions` work for both `stream=false` and `stream=true` (SSE ending with `data: [DONE]`) across mock/live OpenAI, Anthropic, and Ollama upstreams.
5. **Routing Strategies:** Deterministic unit + integration tests confirm `cost` picks cheapest model, `latency` picks lowest EWMA latency model, `balanced` reflects combined score, and `priority` follows configured order.
6. **Circuit Breakers & Failover:** Simulated consecutive upstream `503`/timeout failures trip the primary provider circuit to `OPEN`, trigger automatic failover to secondary provider within the same request (before first stream byte), and recover via `HALF_OPEN` after cooldown.
7. **Redis Rate Limiting:** Exceeding configured RPM or TPM returns `429 rate_limit_exceeded` with `Retry-After` and records a `rate_limited` ledger row.
8. **Budgets & Usage Ledger:** Successful (streaming and non-streaming) requests increment `budgets.spent_usd` and insert exact `NUMERIC(18, 8)` rows in `usage_ledger`; exceeding `hard_limit=true` rejects new requests with `429 budget_exceeded`.
9. **Kafka Events:** Inference requests publish schema-validated JSON events to `modelmesh.inference.requests.v1` and `modelmesh.usage.recorded.v1` verifiable via `aiokafka` consumer in integration tests.
10. **Regression & CI:** `ruff`, `mypy --strict`, `alembic upgrade/downgrade/upgrade` against live PostgreSQL 17, and full `pytest` suite pass.

### 7.2 Implementation Task Breakdown

| Task ID | Work Package | Depends On |
|---|---|---|
| `M1-T1` | Add runtime deps (`httpx`, `cryptography`), settings (`MODELMESH_ENCRYPTION_KEY`, `MODELMESH_API_KEY_PEPPER`, `MODELMESH_BOOTSTRAP_ADMIN_TOKEN`), and `uv.lock` update | Approval |
| `M1-T2` | SQLAlchemy ORM models (`organizations`, `teams`, `api_keys`, `providers`, `models`, `routing_policies`, `budgets`, `usage_ledger`) + Alembic migration `20261225_0002_m1_core_schema.py` | `M1-T1` |
| `M1-T3` | Crypto helpers (HMAC key hashing, AES-256-GCM provider secret envelope encryption, SSRF URL validator) & Auth dependencies | `M1-T2` |
| `M1-T4` | Tenant-isolated repositories & `/v1/admin/*` management CRUD endpoints + tests | `M1-T3` |
| `M1-T5` | Provider adapter contracts & OpenAI, Anthropic, Ollama adapters (`httpx` JSON + SSE/NDJSON streaming) + mock transport tests | `M1-T1` |
| `M1-T6` | Redis rate limiter (Lua RPM/TPM), circuit breaker (`CLOSED`/`OPEN`/`HALF_OPEN`), and EWMA latency tracker | `M1-T1` |
| `M1-T7` | Routing engine (`cost`, `latency`, `balanced`, `priority`) + failover orchestrator | `M1-T5`, `M1-T6` |
| `M1-T8` | Budget enforcement, `usage_ledger` writer, and `aiokafka` event publisher (`KafkaProducerManager`) | `M1-T2`, `M1-T7` |
| `M1-T9` | Data-plane routes (`GET /v1/models`, `POST /v1/chat/completions` streaming & non-streaming) + Prometheus M1 metrics + OTel spans | `M1-T4`, `M1-T7`, `M1-T8` |
| `M1-T10` | End-to-end integration tests (Postgres, Redis, Kafka, mock upstreams), README/docs update, CI verification, git commit & push | `M1-T9` |

---

## 8. Dependencies, Migration Strategy, Security Risks, and Open Decisions

### 8.1 Dependency Additions
- `httpx` (move from dev-only to runtime dependency in `apps/api/pyproject.toml` with exact pin matching `uv.lock`).
- `cryptography` (exact pin) for AES-256-GCM envelope encryption of `providers.encrypted_api_key`.

### 8.2 Migration Strategy
- Create a single additive Alembic migration (`20261225_0002_m1_core_schema.py`) with `down_revision = "20261215_0001"`.
- Enforce full reversibility: `downgrade()` drops tables in strict reverse dependency order (`usage_ledger`, `budgets`, `routing_policies`, `models`, `providers`, `api_keys`, `teams`, `organizations`).
- Verify `upgrade head` -> `downgrade 20261215_0001` -> `upgrade head` against live PostgreSQL 17 before completion.

### 8.3 Security Risks & Mitigations
| Risk | Mitigation |
|---|---|
| **SSRF via admin-configured `base_url`** | Validate scheme (`https` by default; `http` permitted for `ollama` or when `MODELMESH_ALLOW_PRIVATE_PROVIDER_URLS=true` in local dev) and block cloud metadata IPs (`169.254.169.254`, link-local). |
| **Provider credential exposure** | Envelope-encrypt with `MODELMESH_ENCRYPTION_KEY`; never return in API responses; ensure `structlog` redaction covers `encrypted_api_key` and `api_key`. |
| **Prompt/PII leakage** | Never persist prompts/completions in `usage_ledger`, OTel span attributes, or Kafka events; log only token counts, model alias, status, and latencies. |
| **Cross-tenant IDOR** | Require `organization_id` parameter on every repository query derived solely from `AuthContext`. |
| **Pre-shared key brute force / timing leaks** | High-entropy random keys (`256-bit`), `HMAC-SHA256` lookup + `hmac.compare_digest` for bootstrap admin token. |
| **Concurrent budget overshoot** | Atomic SQL `UPDATE budgets SET spent_usd = spent_usd + :cost` and optional soft-reservation check; note parallel in-flight requests may slightly exceed `limit_usd` on the boundary request without distributed per-request credit holds. |

### 8.4 Approved Decisions (Locked 2026-12-25)

1. **Provider Ownership Scope (Approved):** `providers` and `models` are strictly organization-owned (`organization_id NOT NULL`).
2. **Rate Limiter Failure Mode on Redis Outage (Approved):** Redis rate limiting fails closed by default (`503 rate_limiter_unavailable`, `MODELMESH_RATE_LIMIT_FAIL_OPEN=false`).
3. **SSRF & Local Ollama Policy (Approved):** Private/loopback provider URLs require explicit opt-in (`MODELMESH_ALLOW_PRIVATE_PROVIDER_URLS=false` in code defaults and `.env.example`; local dev may explicitly opt in). Redirects on upstream adapter HTTP clients are disabled (`follow_redirects=False`).
4. **Budget Window Rollover & Concurrency (Approved):** Budget windows use explicit UTC `period_start` and `period_end` with safe lazy rollover on `now >= period_end` and concurrency-safe atomic reservations (`reserved_usd`) + idempotent `Decimal` settlement (`UNIQUE(request_id)` on `usage_ledger`).
5. **Streaming Token Counting Fallback (Approved):** Missing upstream streaming usage uses `max(1, chars // 4)` as a deterministic estimate, explicitly marked with `usage_estimated=true` in `usage_ledger` and Kafka usage events.
6. **Inference API Scope for M1 (Approved):** Data-plane inference endpoints are `GET /v1/models` and `POST /v1/chat/completions` (streaming and non-streaming). `/v1/embeddings` and `/v1/responses` remain deferred.
