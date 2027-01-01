"""Offline FastAPI M2 contract & security tests."""

import base64
import contextlib
import json
import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from modelmesh_api.auth import (
    AuthContext,
    get_db_session,
    require_inference_auth,
    require_org_admin,
)
from modelmesh_api.config import Settings
from modelmesh_api.data_routes import data_router
from modelmesh_api.errors import register_exception_handlers
from modelmesh_api.inference import (
    ChatCompletionRequest,
    ChatMessageInput,
    EmbeddingsRequest,
    execute_chat_completion,
    execute_embeddings,
)
from modelmesh_api.orm import (
    GuardrailPolicy,
    ModelCatalog,
    Organization,
    Provider,
    RoutingPolicy,
)
from modelmesh_api.resilience import RateLimitResult


class _FakeSession:
    def __init__(self, org: Organization) -> None:
        self._org = org
        self.added: list[Any] = []
        self.committed = 0

    async def get(self, model: type[Any], _pk: Any) -> Any:
        if model is Organization:
            return self._org
        return None

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.committed += 1

    async def rollback(self) -> None:
        return None


class _FakeRateLimiter:
    async def check_and_consume(self, **_kwargs: Any) -> RateLimitResult:
        return RateLimitResult(
            allowed=True,
            remaining_requests=99,
            remaining_tokens=99000,
            retry_after_seconds=0,
        )

    async def reconcile_tokens(self, **_kwargs: Any) -> None:
        return None


class _FakeCircuitStore:
    async def get_state(self, *_args: Any, **_kwargs: Any) -> Any:
        from modelmesh_api.resilience import CircuitSnapshot

        return CircuitSnapshot(state="CLOSED", failures=0, opened_until=0.0)

    async def try_acquire_probe(self, *_args: Any) -> bool:
        return True

    async def record_success(self, *_args: Any) -> None:
        return None

    async def record_failure(self, *_args: Any) -> Any:
        from modelmesh_api.resilience import CircuitSnapshot

        return CircuitSnapshot(state="CLOSED", failures=1, opened_until=0.0)


class _FakeLatencyTracker:
    async def get_latencies(self, _org: Any, mids: list[uuid.UUID]) -> dict[uuid.UUID, float]:
        return {m: 20.0 for m in mids}

    async def record_latency(self, *_args: Any) -> None:
        return None


class _FakePublisher:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def publish_inference_request(self, **kwargs: Any) -> None:
        self.events.append(("request", kwargs))

    async def publish_usage_recorded(self, **kwargs: Any) -> None:
        self.events.append(("usage", kwargs))

    async def publish_guardrail_event(self, **kwargs: Any) -> None:
        self.events.append(("guardrail", kwargs))


class _FakeCache:
    def __init__(self) -> None:
        self.store: dict[str, dict[str, Any]] = {}
        self.get_calls = 0
        self.set_calls = 0

    async def get_json(self, key: str, *, endpoint_type: str) -> dict[str, Any] | None:
        self.get_calls += 1
        return self.store.get(key)

    async def set_json(
        self, key: str, payload: dict[str, Any], *, ttl_seconds: int, endpoint_type: str
    ) -> None:
        self.set_calls += 1
        self.store[key] = payload


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        otel_enabled=False,
        encryption_key=base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"),
        allow_private_provider_urls=True,
        kafka_enabled=False,
        cache_enabled=True,
    )


async def test_embeddings_anthropic_only_fails_before_provider_dispatch() -> None:
    org_id = uuid.uuid4()
    org = Organization(
        id=org_id, name="Acme", slug="acme", status="active", default_rpm=100, default_tpm=10000
    )
    session = _FakeSession(org)
    auth = AuthContext(
        auth_kind="api_key",
        organization_id=org_id,
        team_id=None,
        api_key_id=uuid.uuid4(),
        scopes=frozenset({"inference:execute"}),
    )

    anth_prov = Provider(
        id=uuid.uuid4(),
        organization_id=org_id,
        name="anth",
        provider_type="anthropic",
        base_url="https://api.anthropic.test",
        priority=10,
        status="active",
    )
    anth_model = ModelCatalog(
        id=uuid.uuid4(),
        organization_id=org_id,
        provider_id=anth_prov.id,
        public_model="claude-alias",
        upstream_model="claude-3-5-haiku",
        capabilities={"endpoints": ["chat", "responses"]},
        input_cost_per_1m_usd=Decimal("1"),
        output_cost_per_1m_usd=Decimal("2"),
        weight=100,
        is_enabled=True,
        created_at=datetime.now(UTC),
    )

    upstream_calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal upstream_calls
        upstream_calls += 1
        return httpx.Response(500)

    app = FastAPI()
    app.state.settings = _settings()
    app.state.rate_limiter = _FakeRateLimiter()
    app.state.circuit_breakers = _FakeCircuitStore()
    app.state.latency_tracker = _FakeLatencyTracker()
    app.state.event_publisher = _FakePublisher()
    app.state.inference_cache = _FakeCache()
    register_exception_handlers(app)
    app.include_router(data_router)
    app.dependency_overrides[require_inference_auth] = lambda: auth
    app.dependency_overrides[get_db_session] = lambda: session

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        app.state.http_client = http_client
        with (
            patch(
                "modelmesh_api.inference.repo.resolve_effective_routing_policy",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "modelmesh_api.inference_pipeline.repo.resolve_effective_guardrail_policy",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "modelmesh_api.inference.repo.list_enabled_models_with_providers",
                new=AsyncMock(return_value=[(anth_model, anth_prov)]),
            ),
            patch("modelmesh_api.inference.settle_usage", new=AsyncMock()),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                r = await client.post(
                    "/v1/embeddings",
                    json={"model": "claude-alias", "input": "hello"},
                )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "model_capability_unsupported"
    assert upstream_calls == 0  # Capability check ran BEFORE any upstream HTTP dispatch


async def test_cache_bypass_and_redact_before_cache_and_upstream() -> None:
    org_id = uuid.uuid4()
    org = Organization(
        id=org_id, name="Acme", slug="acme", status="active", default_rpm=100, default_tpm=10000
    )
    session = _FakeSession(org)
    auth = AuthContext(
        auth_kind="api_key",
        organization_id=org_id,
        team_id=None,
        api_key_id=uuid.uuid4(),
        scopes=frozenset({"inference:execute"}),
    )
    oai_prov = Provider(
        id=uuid.uuid4(),
        organization_id=org_id,
        name="oai",
        provider_type="openai",
        base_url="https://api.openai.test",
        priority=10,
        status="active",
    )
    oai_model = ModelCatalog(
        id=uuid.uuid4(),
        organization_id=org_id,
        provider_id=oai_prov.id,
        public_model="mesh-gpt",
        upstream_model="gpt-4o-mini",
        capabilities={"endpoints": ["chat", "embeddings", "responses"]},
        input_cost_per_1m_usd=Decimal("0.15"),
        output_cost_per_1m_usd=Decimal("0.60"),
        weight=100,
        is_enabled=True,
        created_at=datetime.now(UTC),
    )
    pol = RoutingPolicy(
        id=uuid.uuid4(),
        organization_id=org_id,
        team_id=None,
        name="cached",
        model_pattern="*",
        strategy="cost",
        fallback_enabled=True,
        max_failover_attempts=1,
        weights_json={},
        cache_enabled=True,
        cache_ttl_seconds=120,
        is_active=True,
    )
    gr_pol = GuardrailPolicy(
        id=uuid.uuid4(),
        organization_id=org_id,
        team_id=None,
        name="redact-pii",
        mode="redact",
        apply_to_output=False,
        rules_json={"pii_email": True},
        is_active=True,
    )
    cache = _FakeCache()
    seen_upstream_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_upstream_bodies.append(body)
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-test-1",
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "ok-chat"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4},
                },
            )
        if body.get("input") == ["trigger-error"]:
            return httpx.Response(503, json={"error": "boom"})
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": body["model"],
                "data": [{"index": 0, "embedding": [0.1, 0.2]}],
                "usage": {"prompt_tokens": 3, "total_tokens": 3},
            },
        )

    settings = _settings()
    pub = _FakePublisher()
    from modelmesh_api.accounting import BudgetReservation

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        with (
            patch(
                "modelmesh_api.inference.repo.resolve_effective_routing_policy",
                new=AsyncMock(return_value=pol),
            ),
            patch(
                "modelmesh_api.inference_pipeline.repo.resolve_effective_guardrail_policy",
                new=AsyncMock(return_value=gr_pol),
            ),
            patch(
                "modelmesh_api.inference.repo.list_enabled_models_with_providers",
                new=AsyncMock(return_value=[(oai_model, oai_prov)]),
            ),
            patch(
                "modelmesh_api.inference.reserve_budget",
                new=AsyncMock(return_value=BudgetReservation((), Decimal("0"))),
            ),
            patch("modelmesh_api.inference.settle_usage", new=AsyncMock()),
        ):
            # 1. Bypass skips BOTH reads and writes
            r_bypass = await execute_embeddings(
                payload=EmbeddingsRequest(model="mesh-gpt", input="Contact alice@example.com"),
                auth=auth,
                session=session,  # type: ignore[arg-type]
                settings=settings,
                rate_limiter=_FakeRateLimiter(),  # type: ignore[arg-type]
                circuit_breakers=_FakeCircuitStore(),  # type: ignore[arg-type]
                latency_tracker=_FakeLatencyTracker(),  # type: ignore[arg-type]
                http_client=http_client,
                event_publisher=pub,
                inference_cache=cache,  # type: ignore[arg-type]
                cache_header="bypass",
            )
            assert isinstance(r_bypass, JSONResponse)
            assert r_bypass.headers["X-ModelMesh-Cache-Status"] == "BYPASS"
            assert r_bypass.headers["X-ModelMesh-Guardrail-Action"] == "redact"
            assert cache.get_calls == 0
            assert cache.set_calls == 0
            assert seen_upstream_bodies[0]["input"] == ["Contact [REDACTED:PII_EMAIL]"]

            # 2. Normal request -> MISS then HIT, and error response is NEVER cached
            r_miss = await execute_embeddings(
                payload=EmbeddingsRequest(model="mesh-gpt", input="Contact bob@example.com"),
                auth=auth,
                session=session,  # type: ignore[arg-type]
                settings=settings,
                rate_limiter=_FakeRateLimiter(),  # type: ignore[arg-type]
                circuit_breakers=_FakeCircuitStore(),  # type: ignore[arg-type]
                latency_tracker=_FakeLatencyTracker(),  # type: ignore[arg-type]
                http_client=http_client,
                event_publisher=pub,
                inference_cache=cache,  # type: ignore[arg-type]
            )
            assert r_miss.headers["X-ModelMesh-Cache-Status"] == "MISS"
            assert cache.set_calls == 1

            r_hit = await execute_embeddings(
                payload=EmbeddingsRequest(model="mesh-gpt", input="Contact bob@example.com"),
                auth=auth,
                session=session,  # type: ignore[arg-type]
                settings=settings,
                rate_limiter=_FakeRateLimiter(),  # type: ignore[arg-type]
                circuit_breakers=_FakeCircuitStore(),  # type: ignore[arg-type]
                latency_tracker=_FakeLatencyTracker(),  # type: ignore[arg-type]
                http_client=http_client,
                event_publisher=pub,
                inference_cache=cache,  # type: ignore[arg-type]
            )
            assert r_hit.headers["X-ModelMesh-Cache-Status"] == "HIT"
            assert r_hit.headers["X-ModelMesh-Provider"] == "cache"
            assert len(seen_upstream_bodies) == 2  # Upstream NOT called on cache HIT

            # 3. Upstream 503 error must NEVER populate cache
            with contextlib.suppress(Exception):
                await execute_embeddings(
                    payload=EmbeddingsRequest(model="mesh-gpt", input="trigger-error"),
                    auth=auth,
                    session=session,  # type: ignore[arg-type]
                    settings=settings,
                    rate_limiter=_FakeRateLimiter(),  # type: ignore[arg-type]
                    circuit_breakers=_FakeCircuitStore(),  # type: ignore[arg-type]
                    latency_tracker=_FakeLatencyTracker(),  # type: ignore[arg-type]
                    http_client=http_client,
                    event_publisher=pub,
                    inference_cache=cache,  # type: ignore[arg-type]
                )
            assert cache.set_calls == 1

            # 4. Non-zero temperature chat skips cache reads & writes
            from modelmesh_api.db import DatabaseManager

            chat_res = await execute_chat_completion(
                payload=ChatCompletionRequest(
                    model="mesh-gpt",
                    messages=[ChatMessageInput(role="user", content="hi")],
                    temperature=0.7,
                ),
                auth=auth,
                session=session,  # type: ignore[arg-type]
                db=DatabaseManager(_settings()),
                settings=settings,
                rate_limiter=_FakeRateLimiter(),  # type: ignore[arg-type]
                circuit_breakers=_FakeCircuitStore(),  # type: ignore[arg-type]
                latency_tracker=_FakeLatencyTracker(),  # type: ignore[arg-type]
                http_client=http_client,
                event_publisher=pub,
                inference_cache=cache,  # type: ignore[arg-type]
            )
            assert chat_res.headers["X-ModelMesh-Cache-Status"] == "BYPASS"
            assert cache.set_calls == 1


async def test_cross_tenant_admin_guardrail_and_webhook_isolation() -> None:
    from modelmesh_api.admin_routes import admin_router

    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    auth_a = AuthContext(
        auth_kind="api_key",
        organization_id=org_a,
        team_id=None,
        api_key_id=uuid.uuid4(),
        scopes=frozenset({"org:admin"}),
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(admin_router)
    app.dependency_overrides[require_org_admin] = lambda: auth_a
    app.dependency_overrides[get_db_session] = lambda: _FakeSession(
        Organization(id=org_a, name="A", slug="a")
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        r_gr = await client.get(f"/v1/admin/organizations/{org_b}/guardrails")
        r_wh = await client.get(f"/v1/admin/organizations/{org_b}/webhooks")
        assert r_gr.status_code == 403
        assert r_gr.json()["error"]["code"] == "cross_tenant_forbidden"
        assert r_wh.status_code == 403
        assert r_wh.json()["error"]["code"] == "cross_tenant_forbidden"
