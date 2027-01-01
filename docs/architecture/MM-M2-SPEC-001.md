# MM-M2-SPEC-001 — Milestone 2: Guardrails, Extended Data Plane, Caching, Alerting & UI Testing

**Status:** Approved Decisions Locked (Awaiting Implementation Authorization)  
**Milestone:** M2 — Extended Inference, Guardrails, Caching, Alerting & Dashboard Verification  
**Supersedes / Extends:** [MM-ARCH-001](MM-ARCH-001.md), [MM-M1-SPEC-001](MM-M1-SPEC-001.md)  
**Target Repository:** `Tuhin-SnapD/ModelMesh` (`main`)

---

## 1. Purpose, Governance, and Milestone Placement

Milestone 0 (`MM-ARCH-001`) established the reproducible infrastructure, observability stack, and FastAPI/Alembic/uv workspace baseline. Milestone 1 (`MM-M1-SPEC-001`) implemented the core multi-tenant inference control plane (`GET /v1/models`, `POST /v1/chat/completions`, provider registry, routing engine, Redis rate limiting, circuit breakers, Decimal budget reservations, append-only `usage_ledger`, Kafka events, and the Next.js Control Plane UI).

Per ModelMesh architectural governance, this document records the **locked Milestone 2 architecture decisions** and explicit implementation constraints before implementation begins.

### Milestone Placement
- **M2 (Backend & Data Plane — Decisions 1–5):** Redis exact-match cache, `/v1/embeddings` & `/v1/responses` with pre-dispatch capability filtering, deterministic zero-dependency guardrails, and persisted `webhook_deliveries` outbox with bounded async retries.
- **M2 Dashboard (UI & Verification — Decision 6):** Operator API key + explicitly dev-gated session cookie proxy, Guardrails/Webhooks/Cache/Playground UI views, and automated Vitest + React Testing Library suite (`pnpm test`) in `apps/dashboard` and CI.
- **M3 (Deferred Identity & RBAC):** Multi-user OIDC/SSO login and multi-role RBAC (`admin`, `developer`, `viewer`).

---

## 2. Inherited Approved Decisions (Immutable Baseline)

All M0 and M1 invariants remain mandatory in M2:

1. **Runtime & Tooling:** Python 3.13+ managed via `uv`, strict `mypy` and `ruff`, FastAPI (`8000`), Next.js 15 + React 19 + Tailwind CSS v4 (`apps/dashboard`), PostgreSQL 17 (host `5433` -> container `5432`, no PostgreSQL extensions required), Redis 7.4, Apache Kafka 4.0.2 KRaft (`aiokafka`), OpenTelemetry -> Collector -> Jaeger `2.20.0`, Prometheus, Grafana `13.4.0`.
2. **Strict Multi-Tenant Ownership:** Every tenant-owned entity (`providers`, `models`, `routing_policies`, `budgets`, `api_keys`, `usage_ledger`, and all new M2 tenant tables) enforces `organization_id NOT NULL` with repository-level tenant scoping.
3. **Security & Cryptography:** API keys remain `HMAC-SHA256(pepper, raw_key)` only; upstream provider keys and new webhook signing secrets use AES-256-GCM (`v1:...`). SSRF validation blocks private/loopback/internal addresses unless `MODELMESH_ALLOW_PRIVATE_PROVIDER_URLS=true`, unconditionally blocks link-local metadata endpoints (`169.254.169.254`), and disables HTTP redirects.
4. **Resilience & Fail-Closed Defaults:** Redis rate limiting defaults to fail-closed (`MODELMESH_RATE_LIMIT_FAIL_OPEN=false` -> `503 rate_limiter_unavailable`). Streaming requests never retry after the first upstream byte has been emitted to the client.
5. **Financial Integrity:** All USD pricing, reservations, settlements, and ledger rows use `Decimal` (`NUMERIC(18, 8)`), `UNIQUE(request_id)` idempotency on `usage_ledger`, and explicit UTC `period_start` / `period_end` budget windows.
6. **Observability & Data Minimization:** `structlog` JSON logs, OpenTelemetry trace spans, and Kafka events must never record raw prompts, completion bodies, raw API keys, provider secrets, or unredacted PII.

---

## 3. Milestone 2 Scope

### 3.1 In Scope (M2)

1. **Extended Data-Plane Endpoints:**
   - `POST /v1/embeddings` (OpenAI-compatible embeddings proxy for `openai` and `ollama` providers).
   - `POST /v1/responses` (OpenAI Responses API contract normalized across `openai`, `anthropic`, and `ollama`, supporting both JSON and SSE streaming).
   - Model capability metadata validation (`models.capabilities.endpoints` / `dimensions`) during routing.
2. **Redis-Backed Exact-Match Inference Cache:**
   - Opt-in per-organization / per-routing-policy deterministic cache in Redis 7.4 (`MISS`, `HIT`, `BYPASS`) with strict tenant key isolation (`org_id` + `endpoint_type` + `public_model` + canonical SHA-256 payload digest).
   - Zero upstream invocation and `$0.00000000` cost settlement on `HIT` while preserving rate-limit checks, guardrail evaluation, ledger logging (`cache_hit=true`), and Kafka events.
3. **Deterministic Prompt & PII Guardrails:**
   - Organization/team-scoped `guardrail_policies` supporting `audit`, `redact`, and `block` actions on request inputs and non-streaming outputs.
   - Built-in detectors: PII patterns (email, US SSN, payment card with Luhn check, phone), leaked credential patterns (`sk-`, `mm_`, Bearer tokens, AWS access keys), custom keyword/regex deny lists, and token/character bounds.
   - Metadata-only `guardrail_events` table and `modelmesh.guardrail.events` Kafka topic (storing rule code, category, action, match count — never raw prompt text or matched sensitive strings).
4. **Budget Threshold Alerting & Signed Webhooks:**
   - Activates `budgets.alert_threshold_pct` (`1..100`) created in migration `20261225_0002`.
   - Tenant-owned `webhook_endpoints` with SSRF-validated HTTPS URLs, AES-256-GCM encrypted signing secrets, and `HMAC-SHA256` signed deliveries (`X-ModelMesh-Signature`, `X-ModelMesh-Event`, `X-ModelMesh-Delivery-ID`).
   - Exactly-once per-window threshold/exhaustion alert triggering via persisted `budget_alert_states` + `webhook_deliveries` retry/status log, plus circuit-breaker state-change (`circuit.opened`) and guardrail (`guardrail.blocked`) events.
5. **Control Plane UI Extensions & Automated Frontend Test Suite:**
   - Dashboard views for Guardrails, Webhook Endpoints & Delivery Logs, Cache Efficiency metrics, and Embeddings/Responses testing in the Inference Playground.
   - Automated frontend test suite for `apps/dashboard` (Vitest + React Testing Library covering proxy routes, auth session handling, SSE stream parsing, and all interactive views), wired into GitHub Actions CI.

### 3.2 Out of Scope (Deferred to M3+)

- Semantic vector caching / `pgvector` embeddings storage (`MM-ARCH-001` no-extension PostgreSQL constraint preserved).
- Multi-user OIDC/SSO authentication and multi-role RBAC (deferred to **M3**).
- Audio/image/realtime multimodal endpoints (`/v1/audio/*`, `/v1/images/*`, WebSockets).
- External ML/LLM-based toxicity/hallucination classifiers or third-party guardrail/moderation SaaS calls.
- External message broker/worker frameworks (Celery/RQ) for webhook dispatch.
- Multi-region active-active ledger replication.

---

## 4. Database Schema Extensions & Migration Strategy

M2 adds an additive Alembic revision (`20270101_0003_m2_guardrails_webhooks_ledger.py`, revising `20261225_0002`) preserving full `upgrade` and `downgrade` reversibility.

### 4.1 Modifications to Existing Tables (`usage_ledger`, `routing_policies`)

#### `usage_ledger` (Additive Columns)
| Column | Type | Constraints / Default | Purpose |
|---|---|---|---|
| `endpoint_type` | `VARCHAR(32)` | `NOT NULL DEFAULT 'chat_completions'`, `CHECK IN ('chat_completions', 'embeddings', 'responses')` | Distinguishes data-plane endpoint in billing & analytics. |
| `cache_hit` | `BOOLEAN` | `NOT NULL DEFAULT false` | Records whether response was served from Redis cache (`cost_usd = 0`). |
| `guardrail_action` | `VARCHAR(16)` | `NOT NULL DEFAULT 'none'`, `CHECK IN ('none', 'audit', 'redact', 'block')` | Summarizes guardrail outcome without storing prompt contents. |

- New index: `ix_usage_ledger_org_endpoint_created` on `(organization_id, endpoint_type, created_at)`.

#### `routing_policies` (Additive Columns)
| Column | Type | Constraints / Default | Purpose |
|---|---|---|---|
| `cache_enabled` | `BOOLEAN` | `NOT NULL DEFAULT false` | Enables exact-match Redis caching for matching requests. |
| `cache_ttl_seconds` | `INTEGER` | `NOT NULL DEFAULT 300`, `CHECK > 0 AND <= 86400` | Per-policy cache TTL in seconds. |

### 4.2 New Tables

#### `guardrail_policies`
| Column | Type | Constraints | Purpose |
|---|---|---|---|
| `id` | `UUID` | `PK` | Policy identifier. |
| `organization_id` | `UUID` | `NOT NULL FK -> organizations.id ON DELETE CASCADE` | Tenant owner. |
| `team_id` | `UUID` | `NULLABLE FK -> teams.id ON DELETE CASCADE` | Optional team override. |
| `name` | `VARCHAR(128)` | `NOT NULL` | Human-readable policy name. |
| `mode` | `VARCHAR(16)` | `NOT NULL CHECK IN ('audit', 'redact', 'block')` | Enforcement behavior on match. |
| `apply_to_output` | `BOOLEAN` | `NOT NULL DEFAULT false` | Scan non-streaming completion output as well as input. |
| `rules_json` | `JSONB` | `NOT NULL DEFAULT '{}'` | Enabled detectors (`pii_email`, `pii_ssn`, `pii_credit_card`, `secret_leak`, `blocked_terms`, `max_input_chars`). |
| `is_active` | `BOOLEAN` | `NOT NULL DEFAULT true` | Toggle policy without deletion. |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` | UTC timestamps. |

- Partial unique indexes:
  - `uq_guardrail_policy_org_active` on `(organization_id)` WHERE `team_id IS NULL AND is_active = true`
  - `uq_guardrail_policy_team_active` on `(organization_id, team_id)` WHERE `team_id IS NOT NULL AND is_active = true`

#### `guardrail_events` (Append-Only Metadata Audit Log)
| Column | Type | Constraints | Purpose |
|---|---|---|---|
| `id` | `UUID` | `PK` | Event identifier. |
| `request_id` | `VARCHAR(128)` | `NOT NULL` | Correlates with `usage_ledger.request_id`. |
| `organization_id` | `UUID` | `NOT NULL FK -> organizations.id ON DELETE RESTRICT` | Tenant isolation. |
| `team_id` | `UUID` | `NULLABLE FK -> teams.id ON DELETE RESTRICT` | Team scope if key is team-bound. |
| `policy_id` | `UUID` | `NULLABLE FK -> guardrail_policies.id ON DELETE SET NULL` | Policy applied. |
| `direction` | `VARCHAR(16)` | `NOT NULL CHECK IN ('input', 'output')` | Whether triggered on request or response. |
| `rule_code` | `VARCHAR(64)` | `NOT NULL` | Detector ID (e.g., `pii_ssn`, `secret_leak`, `blocked_term`). |
| `action_taken` | `VARCHAR(16)` | `NOT NULL CHECK IN ('audit', 'redact', 'block')` | Action executed. |
| `match_count` | `INTEGER` | `NOT NULL CHECK >= 1` | Count of matched spans (no raw match text stored). |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` | UTC event timestamp. |

- Index: `ix_guardrail_events_org_created` on `(organization_id, created_at)`.

#### `webhook_endpoints`
| Column | Type | Constraints | Purpose |
|---|---|---|---|
| `id` | `UUID` | `PK` | Endpoint ID. |
| `organization_id` | `UUID` | `NOT NULL FK -> organizations.id ON DELETE CASCADE` | Tenant owner. |
| `name` | `VARCHAR(128)` | `NOT NULL` | Descriptive label. |
| `url` | `VARCHAR(512)` | `NOT NULL` | SSRF-validated target URL. |
| `encrypted_secret` | `TEXT` | `NOT NULL` | AES-256-GCM encrypted HMAC-SHA256 signing secret (`v1:...`). |
| `subscribed_events` | `JSONB` | `NOT NULL DEFAULT '[]'` | List of subscribed event names. |
| `is_enabled` | `BOOLEAN` | `NOT NULL DEFAULT true` | Active delivery flag. |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` | UTC timestamps. |

- Unique constraint: `UNIQUE(organization_id, name)`.
- Index: `ix_webhook_endpoints_org_enabled` on `(organization_id, is_enabled)`.

#### `budget_alert_states`
| Column | Type | Constraints | Purpose |
|---|---|---|---|
| `id` | `UUID` | `PK` | State record ID. |
| `budget_id` | `UUID` | `NOT NULL FK -> budgets.id ON DELETE CASCADE` | Associated budget row. |
| `period_start` | `TIMESTAMPTZ` | `NOT NULL` | Budget UTC window start (ensures reset on rollover). |
| `alert_level` | `VARCHAR(24)` | `NOT NULL CHECK IN ('threshold', 'exhausted')` | Alert tier. |
| `triggered_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` | When threshold was crossed. |

- Unique constraint: `UNIQUE(budget_id, period_start, alert_level)` guaranteeing at-most-once alert emission per budget window.

#### `webhook_deliveries`
| Column | Type | Constraints | Purpose |
|---|---|---|---|
| `id` | `UUID` | `PK` | Delivery ID (also sent as `X-ModelMesh-Delivery-ID`). |
| `organization_id` | `UUID` | `NOT NULL FK -> organizations.id ON DELETE CASCADE` | Tenant scope. |
| `webhook_endpoint_id` | `UUID` | `NOT NULL FK -> webhook_endpoints.id ON DELETE CASCADE` | Target endpoint. |
| `idempotency_key` | `VARCHAR(128)` | `NOT NULL` | Deterministic key (e.g., `event_source_id:endpoint_id`) preventing duplicate outbox rows. |
| `event_type` | `VARCHAR(64)` | `NOT NULL` | Event type (`budget.threshold_reached`, etc.). |
| `payload_json` | `JSONB` | `NOT NULL` | Non-sensitive event payload. |
| `status` | `VARCHAR(16)` | `NOT NULL CHECK IN ('pending', 'succeeded', 'failed')` | Delivery lifecycle state (`failed` is terminal after `max_attempts`). |
| `attempts` | `INTEGER` | `NOT NULL DEFAULT 0`, `CHECK >= 0` | Number of HTTP attempts executed. |
| `max_attempts` | `INTEGER` | `NOT NULL DEFAULT 3`, `CHECK >= 1` | Maximum delivery attempts before transitioning to terminal `failed`. |
| `http_status` | `INTEGER` | `NULLABLE` | Last HTTP response code if received. |
| `last_error` | `VARCHAR(256)` | `NULLABLE` | Sanitized error summary (no secrets/URL credentials). |
| `next_attempt_at` | `TIMESTAMPTZ` | `NULLABLE` | Scheduled retry time (UTC). |
| `delivered_at` | `TIMESTAMPTZ` | `NULLABLE` | UTC timestamp when terminal `succeeded` response was received. |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` | UTC timestamps (`updated_at` updated on each attempt). |

- Unique constraint: `UNIQUE(webhook_endpoint_id, idempotency_key)` guaranteeing delivery-outbox idempotency across retries and concurrent triggers.
- Index: `ix_webhook_deliveries_org_created` on `(organization_id, created_at)` and `ix_webhook_deliveries_pending` on `(status, next_attempt_at)` WHERE `status = 'pending'`.

---

## 5. Endpoint Contracts

### 5.1 Data-Plane Endpoints

#### `POST /v1/embeddings`
- **Auth:** `require_inference_auth` (`inference:write` or `*`).
- **Headers:** Optional `X-ModelMesh-Routing-Strategy`, `X-ModelMesh-Cache: auto|bypass`, `X-Request-ID`.
- **Request Body:** OpenAI embeddings contract:
  ```json
  {
    "model": "text-embedding-3-small",
    "input": "ModelMesh routes AI inference across providers.",
    "encoding_format": "float",
    "dimensions": 1536
  }
  ```
  (`input` accepts `str` or `list[str]`, non-empty; max batch items bounded by `MODELMESH_MAX_EMBEDDING_BATCH_SIZE`, default `64`.)
- **Response (`200 OK`):**
  ```json
  {
    "object": "list",
    "data": [
      {
        "object": "embedding",
        "index": 0,
        "embedding": [0.0123, -0.0456]
      }
    ],
    "model": "text-embedding-3-small",
    "usage": {
      "prompt_tokens": 8,
      "total_tokens": 8
    }
  }
  ```
- **Response Headers:** `X-ModelMesh-Request-ID`, `X-ModelMesh-Provider`, `X-ModelMesh-Cache-Status: HIT|MISS|BYPASS`, `X-ModelMesh-Guardrail-Action: none|audit|redact`.
- **Provider Mapping & Pre-Dispatch Capability Filtering:**
  - Candidate filtering by endpoint capability **MUST occur inside the routing/candidate-selection layer before provider dispatch**, never after an upstream call reaches an incompatible provider.
  - `openai` -> `POST /v1/embeddings`
  - `ollama` -> `POST /api/embed` (normalized to OpenAI vector list + `prompt_eval_count` usage or `max(1, chars // 4)` fallback if omitted)
  - `anthropic` -> Excluded prior to candidate selection unless explicitly enabled with compatible endpoint metadata; Anthropic-only tenant mappings return `400 model_capability_unsupported` without making any outbound Anthropic HTTP call or tripping provider circuit breakers.

#### `POST /v1/responses`
- **Auth:** `require_inference_auth`.
- **Request Body (Normalized Subset):**
  ```json
  {
    "model": "gpt-4o-mini",
    "input": "Summarize ModelMesh routing in one sentence.",
    "instructions": "Be concise.",
    "temperature": 0.0,
    "max_output_tokens": 256,
    "stream": false
  }
  ```
  (`input` accepts `str` or list of role/content message items `{role, content}`.)
- **Non-Streaming Response (`200 OK`):**
  ```json
  {
    "id": "resp_...",
    "object": "response",
    "created_at": 1767260000,
    "status": "completed",
    "model": "gpt-4o-mini",
    "output": [
      {
        "id": "msg_...",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [
          {
            "type": "output_text",
            "text": "ModelMesh dynamically routes inference by cost, latency, or priority."
          }
        ]
      }
    ],
    "usage": {
      "input_tokens": 14,
      "output_tokens": 12,
      "total_tokens": 26
    }
  }
  ```
- **Streaming Response (`stream: true`):** `text/event-stream` emitting `response.created`, `response.output_text.delta`, `response.completed` (with `usage`), and `[DONE]` compatibility marker where appropriate.
- **Provider Mapping:**
  - `openai` -> Native `/v1/responses` passthrough/normalization.
  - `anthropic` & `ollama` -> Translated via normalized message adapter (`/v1/messages` and `/api/chat`) into `NormalizedResponse` / SSE events.

### 5.2 Control-Plane Admin Endpoints (`/v1/admin/*`)

All endpoints require `require_org_admin` + `enforce_tenant_scope(auth, org_id)`.

- **Guardrail Policies:**
  - `POST /v1/admin/organizations/{org_id}/guardrails` (`201`)
  - `GET /v1/admin/organizations/{org_id}/guardrails` (`200`)
  - `PATCH /v1/admin/organizations/{org_id}/guardrails/{policy_id}` (`200`)
  - `DELETE /v1/admin/organizations/{org_id}/guardrails/{policy_id}` (`204`)
  - `GET /v1/admin/organizations/{org_id}/guardrail-events` (`200`, paginated metadata only)
- **Webhooks & Deliveries:**
  - `POST /v1/admin/organizations/{org_id}/webhooks` (`201` — returns generated signing secret **once** on creation if omitted, or confirms rotation; never returns secret on subsequent `GET`)
  - `GET /v1/admin/organizations/{org_id}/webhooks` (`200`)
  - `PATCH /v1/admin/organizations/{org_id}/webhooks/{webhook_id}` (`200`)
  - `DELETE /v1/admin/organizations/{org_id}/webhooks/{webhook_id}` (`204`)
  - `GET /v1/admin/organizations/{org_id}/webhook-deliveries` (`200`)
  - `POST /v1/admin/organizations/{org_id}/webhooks/{webhook_id}/test` (`202` — emits a signed `webhook.test` event for operator verification)

---

## 6. Guardrail, Caching, and Alerting Semantics

### 6.1 Request Execution Order (Data Plane)

For `POST /v1/chat/completions`, `POST /v1/embeddings`, and `POST /v1/responses`:

1. **Authenticate & Resolve Scope** (`ApiKey` -> `organization_id`, `team_id`, `scopes`).
2. **Pre-Flight Input Guardrails:**
   - Load active `team_id` policy first, falling back to `organization_id` org-wide policy.
   - Detector outcomes are structured (`rule_code`, `category`, `direction`, `action_taken`, `match_count`) and auditable, while **never logging or persisting raw sensitive input, matched PII/secrets, or prompt text**.
   - If `mode == 'block'` and a rule matches: write `guardrail_events` + `usage_ledger(status='failed', http_status=400, guardrail_action='block')`, emit `modelmesh.guardrail.events` Kafka event + enqueue `guardrail.blocked` webhook if subscribed, and return `400 guardrail_violation`.
   - If `mode == 'redact'`: replace matched spans with `[REDACTED:<RULE_CODE>]` in memory before computing cache keys or sending to any upstream provider, and record `guardrail_events`.
   - If `mode == 'audit'`: allow unmodified request and record metadata in `guardrail_events`.
3. **Redis RPM/TPM Rate Limit Check:** Enforced on **every** call including cache hits (`fail_open=false` default).
4. **Redis Exact-Match Cache Lookup (and Bypass Rules):**
   - Bypass rule: when `X-ModelMesh-Cache: bypass` is present, **both cache reads and cache writes are skipped** (`X-ModelMesh-Cache-Status: BYPASS`).
   - Cache lookup only runs when `MODELMESH_CACHE_ENABLED=true`, `policy.cache_enabled=true`, `X-ModelMesh-Cache != 'bypass'`, `stream == false`, and (`temperature is None or temperature == 0.0`).
   - Cache correctness: key format `mm:cache:v1:{organization_id}:{endpoint_type}:{public_model}:{sha256_canonical_payload}` MUST include tenant (`organization_id`), endpoint type, requested `public_model`, and SHA-256 hash of all normalized request parameters (`messages`/`input`, `instructions`, `temperature`, `max_tokens`/`max_output_tokens`, `top_p`, `stop`, `dimensions`, `encoding_format`). Cross-tenant cache hits are strictly impossible.
   - On **HIT**: skip budget reservation & upstream call, settle `usage_ledger` (`cache_hit=true`, `cost_usd=0`), emit Kafka usage/request events, return response with `X-ModelMesh-Cache-Status: HIT`.
5. **Pre-Dispatch Capability Filtering, Routing, Budget Reservation, Upstream Call & Failover:** Capability filtering runs before provider selection (so `/v1/embeddings` never dispatches to Anthropic). Same M1 guarantees apply, plus optional `apply_to_output` guardrail scan before caching/returning non-streaming responses.
6. **Cache Populate (Success-Only) & Budget Alert Evaluation:**
   - **Never cache errors, non-200 responses, or partial/aborted responses.** Only complete HTTP `200` non-streaming responses on non-bypassed eligible requests are written via `SETEX cache_ttl_seconds`.
   - During/after budget settlement, check `(spent_usd + reserved_usd) >= limit_usd * (alert_threshold_pct / 100)` inside the budget window transaction and atomically `INSERT ... ON CONFLICT DO NOTHING` into `budget_alert_states`; if a new state row is inserted, enqueue `webhook_deliveries` (`ON CONFLICT (webhook_endpoint_id, idempotency_key) DO NOTHING`) for subscribed endpoints.

### 6.2 Webhook Outbox, Idempotency & Signing Contract

Every outbound webhook POST includes:
- `Content-Type: application/json`
- `X-ModelMesh-Event: <event_type>`
- `X-ModelMesh-Delivery-ID: <uuid>` (stable across retries for the same `webhook_deliveries.id`)
- `X-ModelMesh-Timestamp: <unix_epoch_seconds>`
- `X-ModelMesh-Signature: t=<timestamp>,v1=<hex_hmac_sha256(secret, f"{timestamp}.{raw_json_body}")>`

Outbox reliability guarantees:
- **Persistence & Terminal State:** Each delivery tracks `status` (`pending` -> `succeeded` or terminal `failed`), `attempts`, `max_attempts` (default `3`), `next_attempt_at`, `http_status`, `last_error`, `delivered_at`, `created_at`, and `updated_at`.
- **Bounded Concurrency & Backoff:** The in-process FastAPI `asyncio` dispatcher bounds concurrent HTTP deliveries with an `asyncio.Semaphore` (`MODELMESH_WEBHOOK_MAX_CONCURRENCY`, default `5`) and retries retryable failures (network errors, `429`, `5xx`) with exponential backoff (`base * 2^(attempts - 1)`) until `attempts >= max_attempts`, at which point `status` transitions to terminal `failed` (non-retryable `4xx` other than `429` also fails terminally immediately).
- **Explicit Delivery Idempotency:** Outbox insertion enforces `UNIQUE(webhook_endpoint_id, idempotency_key)`, and every retry of a row reuses the exact same `webhook_deliveries.id` in `X-ModelMesh-Delivery-ID` so downstream receivers can deduplicate safely.
- **SSRF Protection:** Delivery HTTP client reuses the M1 SSRF-validated, redirect-disabled `httpx.AsyncClient` with bounded timeout (`MODELMESH_WEBHOOK_TIMEOUT_SECONDS=5.0`).

---

## 7. Control Plane Dashboard & Automated Testing (`apps/dashboard`)

### 7.1 UI Extensions

- **Overview & Ledger:** Displays cache hit rate (`%` and estimated USD saved), endpoint breakdown (`chat`, `embeddings`, `responses`), and guardrail intervention count.
- **Inference Playground:** Mode selector (`Chat Completions`, `Responses API`, `Embeddings`) + cache toggle (`auto` / `bypass`) + live display of `X-ModelMesh-Cache-Status` and `X-ModelMesh-Guardrail-Action` headers.
- **Guardrails View:** Manage org/team guardrail policies (PII redaction, secret leak protection, blocked terms) and inspect metadata-only guardrail audit events.
- **Webhooks & Alerts View:** Configure signed HTTPS webhook endpoints, trigger test deliveries, and inspect delivery status/attempts.

### 7.2 Auth Boundaries & Automated Frontend Test Suite

- **Auth Boundary Guarantee:** Development session cookies (`MODELMESH_DEV_ADMIN_TOKEN` / local dev helper) **MUST NEVER become a production authentication bypass**:
  - In production mode (`NODE_ENV === 'production'` unless explicitly configured with real server-side admin/API-key validation, and never silently accepting an empty/forged dev cookie), unauthenticated requests to `/api/mesh/[...path]` without a valid `Authorization` / `X-API-Key` header fail closed with `401`.
  - `/api/mesh/session` never leaks `MODELMESH_DEV_ADMIN_TOKEN` or stored secrets in JSON bodies or client bundles.
- **Tooling:** `vitest`, `@testing-library/react`, `@testing-library/jest-dom`, `jsdom`.
- **Required test coverage in `apps/dashboard` (`pnpm test`):**
  1. **Auth boundary tests:** Missing credentials rejected (`401`) when dev fallback is disabled or in production mode; forged/malformed dev cookies ignored; server proxy strips/protects secrets and never exposes server env tokens in responses.
  2. **Server proxy route tests (`/api/mesh/[...path]`, `/api/mesh/session`):** Header forwarding, SSE pass-through, and upstream error status preservation.
  3. **Client library (`src/lib/client.ts`):** Request construction, typed error handling, and `X-ModelMesh-*` response header extraction.
  4. **UI component tests (`ControlPlaneApp` and subviews):** Populated and empty states, tab navigation, form validation, playground mode switching (`Chat`, `Responses`, `Embeddings`), cache toggle, and guardrail/webhook CRUD interactions.
- **CI integration:** `.github/workflows/ci.yml` executes `pnpm install --frozen-lockfile`, `pnpm lint`, `pnpm test`, and `pnpm build` for `apps/dashboard` on every push/PR.

---

## 8. Testable Acceptance Criteria

| ID | Criterion | Verification Method |
|---|---|---|
| `M2-AC-1` | `POST /v1/embeddings` performs pre-dispatch capability filtering across `openai` and `ollama`, never invokes Anthropic for embeddings, returns `400 model_capability_unsupported` on Anthropic-only tenant configs, and records `usage_ledger.endpoint_type = 'embeddings'`. | Unit + `httpx.MockTransport` call-count assertion tests |
| `M2-AC-2` | `POST /v1/responses` returns OpenAI Responses schema for JSON and SSE streaming across `openai`, `anthropic`, and `ollama` adapters, recording `endpoint_type = 'responses'`. | Unit + SSE streaming tests |
| `M2-AC-3` | Exact-match Redis cache keys include tenant (`organization_id`), endpoint, model, and normalized params+messages; guarantees zero cross-tenant hits; caches only non-streaming `temperature in (None, 0.0)` `200` responses (never errors or partials); and `X-ModelMesh-Cache: bypass` skips **both** reads and writes. | Live Redis + Postgres integration & negative cache tests |
| `M2-AC-4` | Deterministic guardrails (`audit`, `redact`, `block`) operate with zero external ML/API dependencies; `block` prevents upstream dispatch (`400 guardrail_violation`); `redact` masks PII/secrets before cache hashing and upstream dispatch; `guardrail_events`, logs, and Kafka events contain zero raw prompt or matched sensitive strings. | Security + unit + log/Kafka redaction tests |
| `M2-AC-5` | Crossing `budgets.alert_threshold_pct` or `100%` fires at most one `budget.threshold_reached` / `budget.exhausted` webhook per UTC window under concurrent load; `webhook_deliveries` persists `status`, `attempts`, `next_attempt_at`, `http_status`, timestamps, bounded semaphore concurrency, exponential backoff, terminal `failed` state, and `UNIQUE(webhook_endpoint_id, idempotency_key)` + stable `X-ModelMesh-Delivery-ID`. | Concurrency, retry-backoff, idempotency & HMAC signature tests |
| `M2-AC-6` | Webhook URL validator enforces SSRF protections and encrypts signing secrets in Postgres with AES-256-GCM; cross-tenant CRUD on guardrails/webhooks returns `403`/`404`. | Tenant-isolation + crypto security tests |
| `M2-AC-7` | Alembic migration `20270101_0003` upgrades cleanly from `20261225_0002`, downgrades cleanly back to `20261225_0002`, and re-upgrades on live PostgreSQL 17 without extensions. | Live migration round-trip test |
| `M2-AC-8` | Dashboard dev session cookies fail closed when disabled / in production mode and never leak server env tokens; `apps/dashboard` passes `pnpm lint`, `pnpm test`, and `pnpm build`; Python backend passes `ruff`, `mypy`, and full `pytest` suite. | Dashboard auth-boundary + Vitest suite + backend CI gates |

---

## 9. Proposed Implementation Task Breakdown (`M2-T1` – `M2-T9`)

| Task | Description | Primary Components |
|---|---|---|
| `M2-T1` | Config settings (`cache_*`, `webhook_*`, `max_embedding_batch_size`), ORM additions, and reversible migration `20270101_0003` | `config.py`, `orm.py`, `alembic/versions/` |
| `M2-T2` | Guardrail rule engine (`audit`/`redact`/`block`), PII/secret detectors, metadata-only Kafka & DB event emission | `guardrails.py`, `events.py`, `test_guardrails.py` |
| `M2-T3` | Redis exact-match inference cache with tenant-isolated SHA-256 keying and `HIT`/`MISS`/`BYPASS` semantics | `cache.py`, `test_cache.py` |
| `M2-T4` | Provider adapter extensions for `/v1/embeddings` (`openai`, `ollama`) and `/v1/responses` (`openai`, `anthropic`, `ollama`, JSON + SSE) | `providers/*`, `test_providers_m2.py` |
| `M2-T5` | Data-plane routes & inference orchestrator integration for `/v1/embeddings`, `/v1/responses`, guardrails, and cache | `data_routes.py`, `inference.py`, `middleware.py` |
| `M2-T6` | Budget alert threshold state tracking (`budget_alert_states`), SSRF-safe signed webhook endpoints, and async retry dispatcher | `webhooks.py`, `accounting.py`, `test_webhooks.py` |
| `M2-T7` | Tenant-scoped admin endpoints and Pydantic schemas for guardrails and webhooks | `repositories.py`, `schemas_admin.py`, `admin_routes.py` |
| `M2-T8` | Next.js dashboard updates (Guardrails, Webhooks, Playground Embeddings/Responses, Cache telemetry) + Vitest suite | `apps/dashboard/*` |
| `M2-T9` | Live Postgres/Redis/Kafka M2 integration tests, CI workflow update, `README.md` & M2 report | `test_m2_integration.py`, `.github/workflows/ci.yml`, `docs/` |

---

## 10. Locked Milestone 2 Architecture Decisions (ADR)

All six architectural decisions are **approved and locked** for Milestone 2 (`M2-T1`–`M2-T9`):

| # | Decision | Approved Direction | Milestone |
|---|---|---|---|
| 1 | **Cache strategy** | Redis 7.4 exact-match deterministic cache keyed by tenant, endpoint, model, and normalized request parameters/messages. No `pgvector`; PostgreSQL 17 remains extension-free. Never cache errors or partial responses. | M2 |
| 2 | **Cache eligibility & bypass** | Non-streaming only (`stream == false`) with `temperature is None` or `0.0`. `X-ModelMesh-Cache: bypass` skips **both** cache reads and cache writes. | M2 |
| 3 | **Embeddings capability** | `/v1/embeddings` performs pre-dispatch capability filtering and routes only to `openai` and `ollama`. Anthropic-only tenant mappings return `400 model_capability_unsupported` before provider invocation. | M2 |
| 4 | **Guardrails** | Zero-dependency deterministic detectors (regex, Luhn, deny-list, length bounds). No external ML weights or moderation API calls. Outcomes are structured/auditable without logging raw sensitive input. | M2 |
| 5 | **Webhooks** | Persisted `webhook_deliveries` outbox (`status`, `attempts`, `next_attempt_at`, `http_status`, `idempotency_key`, timestamps) with bounded `asyncio` semaphore concurrency, exponential backoff, terminal `failed` state, and explicit delivery idempotency inside FastAPI. No external broker/worker service. | M2 |
| 6 | **Dashboard auth & testing** | Operator API key + dev-gated session cookie (never a production auth bypass; OIDC & multi-user RBAC deferred to **M3**). Automated **Vitest + React Testing Library** (`pnpm test`) testing both auth boundaries and UI behavior in `apps/dashboard` and CI. | M2 Dashboard (M3 for OIDC/RBAC) |
