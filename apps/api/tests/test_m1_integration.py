"""End-to-end M1 integration tests against live PostgreSQL 17, Redis 7.4, and Kafka."""

import asyncio
import base64
import json
import os
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from aiokafka import AIOKafkaConsumer
from sqlalchemy import select

from modelmesh_api.accounting import UsageSettlementRequest, reserve_budget, settle_usage
from modelmesh_api.config import Settings
from modelmesh_api.db import DatabaseManager
from modelmesh_api.events import KafkaEventPublisher
from modelmesh_api.main import create_app
from modelmesh_api.messaging import KafkaManager, RedisManager
from modelmesh_api.orm import Budget, Provider, UsageLedger

pytestmark = pytest.mark.integration


def _integration_settings() -> Settings:
    """Build deterministic settings targeting local Docker Compose services."""
    env_file_settings = Settings()
    return Settings(
        _env_file=None,
        env="integration-test",
        log_level="WARNING",
        log_json=True,
        postgres_user=env_file_settings.postgres_user,
        postgres_password=env_file_settings.postgres_password,
        postgres_db=env_file_settings.postgres_db,
        postgres_host=env_file_settings.postgres_host,
        postgres_port=env_file_settings.postgres_port,
        redis_url=env_file_settings.redis_url,
        kafka_bootstrap_servers=env_file_settings.kafka_bootstrap_servers,
        otel_enabled=False,
        bootstrap_admin_token="test_bootstrap_" + secrets.token_urlsafe(12),
        api_key_pepper="test_pepper_" + secrets.token_urlsafe(16),
        encryption_key=base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"),
        rate_limit_fail_open=False,
        allow_private_provider_urls=True,
        circuit_breaker_failure_threshold=2,
        circuit_breaker_recovery_seconds=30,
        kafka_enabled=True,
    )


async def test_m1_end_to_end_live_postgres_redis_kafka() -> None:
    settings = _integration_settings()
    admin_headers = {"Authorization": f"Bearer {settings.bootstrap_admin_token}"}
    unique_suffix = uuid.uuid4().hex[:8]

    primary_failures = 0

    def mock_upstream(request: httpx.Request) -> httpx.Response:
        nonlocal primary_failures
        host = request.url.host
        path = request.url.path
        body = json.loads(request.content.decode("utf-8"))

        if host == "primary.mock.test":
            primary_failures += 1
            return httpx.Response(503, json={"error": "primary unavailable"})

        if host == "backup.mock.test" and path == "/v1/chat/completions":
            if not body.get("stream"):
                return httpx.Response(
                    200,
                    json={
                        "id": f"chatcmpl-{uuid.uuid4().hex[:8]}",
                        "model": body["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "ok-backup"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 10,
                            "completion_tokens": 5,
                            "total_tokens": 15,
                        },
                    },
                )
            sse_events = [
                {
                    "id": "c-stream-1",
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": ""},
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "c-stream-1",
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": "streamed-ok"},
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "c-stream-1",
                    "model": body["model"],
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                },
                {
                    "id": "c-stream-1",
                    "model": body["model"],
                    "choices": [],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11},
                },
            ]
            sse = "".join(f"data: {json.dumps(ev)}\n\n" for ev in sse_events) + "data: [DONE]\n\n"
            return httpx.Response(
                200, content=sse.encode(), headers={"content-type": "text/event-stream"}
            )

        if host == "anthropic.mock.test" and path == "/v1/messages":
            return httpx.Response(
                200,
                json={
                    "id": "msg_123",
                    "model": body["model"],
                    "content": [{"type": "text", "text": "anthropic-ok"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 12, "output_tokens": 4},
                },
            )

        if host == "ollama.mock.test" and path == "/api/chat":
            # Streaming Ollama omitting usage tokens to exercise deterministic fallback estimate
            chunk1 = json.dumps(
                {
                    "model": "llama3.2",
                    "message": {"role": "assistant", "content": "hello world!"},
                    "done": False,
                }
            )
            chunk2 = json.dumps(
                {
                    "model": "llama3.2",
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                }
            )
            ndjson = f"{chunk1}\n{chunk2}\n"
            return httpx.Response(200, content=ndjson.encode())

        return httpx.Response(404, json={"error": "unmatched mock route"})

    db = DatabaseManager(settings)
    redis = RedisManager(settings)
    kafka = KafkaManager(settings)
    publisher = KafkaEventPublisher(settings)

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_upstream)) as mock_http:
        app = create_app(
            settings,
            db_manager=db,
            redis_manager=redis,
            kafka_manager=kafka,
            http_client=mock_http,
            event_publisher=publisher,
        )

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                # 1. Health & Readiness against live Postgres, Redis, Kafka
                live_r = await client.get("/health/live")
                assert live_r.status_code == 200
                ready_r = await client.get("/health/ready")
                assert ready_r.status_code == 200
                assert ready_r.json()["status"] == "ok"

                # 2. Create two isolated organizations
                org_a = (
                    await client.post(
                        "/v1/admin/organizations",
                        headers=admin_headers,
                        json={"name": "Org A", "slug": f"org-a-{unique_suffix}"},
                    )
                ).json()
                org_b = (
                    await client.post(
                        "/v1/admin/organizations",
                        headers=admin_headers,
                        json={"name": "Org B", "slug": f"org-b-{unique_suffix}"},
                    )
                ).json()
                org_a_id = org_a["id"]
                org_b_id = org_b["id"]

                team_a = (
                    await client.post(
                        f"/v1/admin/organizations/{org_a_id}/teams",
                        headers=admin_headers,
                        json={"name": "Core Team", "slug": "core"},
                    )
                ).json()

                # 3. API keys lifecycle: admin key, inference key, rotate, revoke
                key_admin_a = (
                    await client.post(
                        "/v1/admin/api-keys",
                        headers=admin_headers,
                        json={
                            "organization_id": org_a_id,
                            "name": "admin-a",
                            "scopes": ["org:admin"],
                        },
                    )
                ).json()
                key_inf_a = (
                    await client.post(
                        "/v1/admin/api-keys",
                        headers=admin_headers,
                        json={
                            "organization_id": org_a_id,
                            "team_id": team_a["id"],
                            "name": "inf-a",
                            "scopes": ["inference:execute"],
                            "rate_limit_rpm": 5,
                            "rate_limit_tpm": 5000,
                        },
                    )
                ).json()
                key_inf_b = (
                    await client.post(
                        "/v1/admin/api-keys",
                        headers=admin_headers,
                        json={
                            "organization_id": org_b_id,
                            "name": "inf-b",
                            "scopes": ["inference:execute"],
                        },
                    )
                ).json()

                # Cross-tenant admin isolation check
                cross_resp = await client.get(
                    f"/v1/admin/providers?organization_id={org_b_id}",
                    headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                )
                assert cross_resp.status_code == 403
                assert cross_resp.json()["error"]["code"] == "cross_tenant_forbidden"

                # Rotate & Revoke check
                rotated = (
                    await client.post(
                        f"/v1/admin/api-keys/{key_inf_a['id']}/rotate",
                        headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                    )
                ).json()
                old_auth = {"Authorization": f"Bearer {key_inf_a['api_key']}"}
                new_auth = {"Authorization": f"Bearer {rotated['api_key']}"}
                assert (await client.get("/v1/models", headers=old_auth)).status_code == 401

                # 4. Register providers (encrypted keys) and models
                prov_primary = (
                    await client.post(
                        "/v1/admin/providers",
                        headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                        json={
                            "name": "openai-primary",
                            "provider_type": "openai",
                            "base_url": "https://primary.mock.test",
                            "api_key": "sk-secret-primary",
                            "priority": 10,
                        },
                    )
                ).json()
                prov_backup = (
                    await client.post(
                        "/v1/admin/providers",
                        headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                        json={
                            "name": "openai-backup",
                            "provider_type": "openai",
                            "base_url": "https://backup.mock.test",
                            "api_key": "sk-secret-backup",
                            "priority": 20,
                        },
                    )
                ).json()
                prov_anth = (
                    await client.post(
                        "/v1/admin/providers",
                        headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                        json={
                            "name": "anthropic-main",
                            "provider_type": "anthropic",
                            "base_url": "https://anthropic.mock.test",
                            "api_key": "sk-ant-secret",
                            "priority": 30,
                        },
                    )
                ).json()
                prov_ollama = (
                    await client.post(
                        "/v1/admin/providers",
                        headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                        json={
                            "name": "local-ollama",
                            "provider_type": "ollama",
                            "base_url": "http://ollama.mock.test:11434",
                            "priority": 40,
                        },
                    )
                ).json()

                # Verify provider key encrypted at rest in Postgres
                async with db.session_factory() as s:
                    p_row = await s.scalar(
                        select(Provider).where(Provider.id == uuid.UUID(prov_primary["id"]))
                    )
                    assert p_row is not None
                    assert p_row.encrypted_api_key is not None
                    assert p_row.encrypted_api_key.startswith("v1:")
                    assert "sk-secret-primary" not in p_row.encrypted_api_key

                # Register models
                await client.post(
                    "/v1/admin/models",
                    headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                    json={
                        "provider_id": prov_primary["id"],
                        "public_model": "mesh-gpt",
                        "upstream_model": "gpt-4o-mini",
                        "input_cost_per_1m_usd": "1.00000000",
                        "output_cost_per_1m_usd": "2.00000000",
                    },
                )
                await client.post(
                    "/v1/admin/models",
                    headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                    json={
                        "provider_id": prov_backup["id"],
                        "public_model": "mesh-gpt",
                        "upstream_model": "gpt-4o-mini",
                        "input_cost_per_1m_usd": "2.00000000",
                        "output_cost_per_1m_usd": "4.00000000",
                    },
                )
                await client.post(
                    "/v1/admin/models",
                    headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                    json={
                        "provider_id": prov_anth["id"],
                        "public_model": "mesh-claude",
                        "upstream_model": "claude-sonnet-4-5",
                        "input_cost_per_1m_usd": "3.00000000",
                        "output_cost_per_1m_usd": "15.00000000",
                    },
                )
                await client.post(
                    "/v1/admin/models",
                    headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                    json={
                        "provider_id": prov_ollama["id"],
                        "public_model": "mesh-local",
                        "upstream_model": "llama3.2",
                        "input_cost_per_1m_usd": "0",
                        "output_cost_per_1m_usd": "0",
                    },
                )

                # Priority routing policy
                await client.post(
                    "/v1/admin/routing-policies",
                    headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                    json={
                        "name": "default-priority",
                        "model_pattern": "*",
                        "strategy": "priority",
                        "fallback_enabled": True,
                        "max_failover_attempts": 2,
                    },
                )

                # Org budget ($1.00)
                await client.post(
                    "/v1/admin/budgets",
                    headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                    json={
                        "scope_type": "organization",
                        "period": "monthly",
                        "limit_usd": "1.00000000",
                        "hard_limit": True,
                    },
                )

                # Tenant isolation on /v1/models and /v1/chat/completions
                models_b = await client.get(
                    "/v1/models",
                    headers={"Authorization": f"Bearer {key_inf_b['api_key']}"},
                )
                assert models_b.json()["data"] == []
                cross_inf = await client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {key_inf_b['api_key']}"},
                    json={"model": "mesh-gpt", "messages": [{"role": "user", "content": "hi"}]},
                )
                assert cross_inf.status_code == 404

                # 5. Failover non-streaming inference (primary 503 -> backup 200)
                req1_id = f"req-failover-{unique_suffix}"
                comp1 = await client.post(
                    "/v1/chat/completions",
                    headers={**new_auth, "X-Request-ID": req1_id},
                    json={"model": "mesh-gpt", "messages": [{"role": "user", "content": "ping"}]},
                )
                assert comp1.status_code == 200
                assert comp1.headers["x-modelmesh-provider"] == "openai-backup"
                assert comp1.json()["choices"][0]["message"]["content"] == "ok-backup"

                # 6. Streaming inference (primary fails again -> trips circuit OPEN; backup streams)
                req2_id = f"req-stream-{unique_suffix}"
                comp2 = await client.post(
                    "/v1/chat/completions",
                    headers={**new_auth, "X-Request-ID": req2_id},
                    json={
                        "model": "mesh-gpt",
                        "messages": [{"role": "user", "content": "stream"}],
                        "stream": True,
                        "stream_options": {"include_usage": True},
                    },
                )
                assert comp2.status_code == 200
                assert comp2.headers["x-modelmesh-provider"] == "openai-backup"
                assert "streamed-ok" in comp2.text
                assert "data: [DONE]" in comp2.text
                assert primary_failures == 2  # 2 consecutive 503s tripped circuit

                # 7. Circuit breaker OPEN skips primary on 3rd request
                req3_id = f"req-cb-open-{unique_suffix}"
                comp3 = await client.post(
                    "/v1/chat/completions",
                    headers={**new_auth, "X-Request-ID": req3_id},
                    json={"model": "mesh-gpt", "messages": [{"role": "user", "content": "again"}]},
                )
                assert comp3.status_code == 200
                assert primary_failures == 2  # primary was NOT called while OPEN

                # 8. Anthropic + Ollama fallback-estimated streaming usage
                comp4 = await client.post(
                    "/v1/chat/completions",
                    headers={**new_auth, "X-Request-ID": f"req-anth-{unique_suffix}"},
                    json={"model": "mesh-claude", "messages": [{"role": "user", "content": "hi"}]},
                )
                assert comp4.status_code == 200
                assert comp4.json()["choices"][0]["message"]["content"] == "anthropic-ok"

                req5_id = f"req-ollama-{unique_suffix}"
                comp5 = await client.post(
                    "/v1/chat/completions",
                    headers={**new_auth, "X-Request-ID": req5_id},
                    json={
                        "model": "mesh-local",
                        "messages": [{"role": "user", "content": "12345678"}],
                        "stream": True,
                        "stream_options": {"include_usage": True},
                    },
                )
                assert comp5.status_code == 200
                assert "hello world!" in comp5.text

                # 9. Rate limit breach on 6th request (limit_rpm=5)
                comp6 = await client.post(
                    "/v1/chat/completions",
                    headers={**new_auth, "X-Request-ID": f"req-rl-{unique_suffix}"},
                    json={"model": "mesh-local", "messages": [{"role": "user", "content": "over"}]},
                )
                assert comp6.status_code == 429
                assert comp6.json()["error"]["code"] == "rate_limit_exceeded"
                assert int(comp6.headers["retry-after"]) >= 1

                # Verify usage_ledger entries including Ollama usage_estimated=True & idempotency
                async with db.session_factory() as s:
                    ollama_row = await s.scalar(
                        select(UsageLedger).where(UsageLedger.request_id == req5_id)
                    )
                    assert ollama_row is not None
                    assert ollama_row.usage_estimated is True
                    assert ollama_row.completion_tokens == 3  # len("hello world!") == 12 // 4 == 3

                    # Duplicate settlement must be idempotent
                    dup = await settle_usage(
                        s,
                        UsageSettlementRequest(
                            request_id=req1_id,
                            trace_id=None,
                            organization_id=uuid.UUID(org_a_id),
                            team_id=uuid.UUID(team_a["id"]),
                            api_key_id=uuid.UUID(rotated["id"]),
                            provider_id=uuid.UUID(prov_backup["id"]),
                            model_id=None,
                            requested_model="mesh-gpt",
                            upstream_model="gpt-4o-mini",
                            routing_strategy="priority",
                            is_streaming=False,
                            status="succeeded",
                            http_status=200,
                            prompt_tokens=10,
                            completion_tokens=5,
                            total_tokens=15,
                            cost_usd=Decimal("0.50000000"),
                            usage_estimated=False,
                            latency_ms=1,
                            ttft_ms=None,
                            failover_attempts=0,
                            error_code=None,
                            reserved_budget_ids=(),
                            reserved_usd=Decimal("0"),
                        ),
                    )
                    assert dup.created is False

                # 10. Verify concurrent budget reservation & lazy rollover in live Postgres
                async with db.session_factory() as s:
                    expired_org = (
                        await client.post(
                            "/v1/admin/organizations",
                            headers=admin_headers,
                            json={"name": "Rollover Org", "slug": f"roll-{unique_suffix}"},
                        )
                    ).json()
                    roll_org_id = uuid.UUID(expired_org["id"])
                    now = datetime.now(UTC)
                    past_start = now - timedelta(days=40)
                    past_end = now - timedelta(days=10)
                    s.add(
                        Budget(
                            organization_id=roll_org_id,
                            team_id=None,
                            scope_type="organization",
                            period="monthly",
                            period_start=past_start,
                            period_end=past_end,
                            limit_usd=Decimal("0.01000000"),
                            reserved_usd=Decimal("0"),
                            spent_usd=Decimal("0.00999999"),
                            hard_limit=True,
                            alert_threshold_pct=80,
                        )
                    )
                    await s.commit()

                async def _try_reserve() -> bool:
                    async with db.session_factory() as rs:
                        try:
                            await reserve_budget(
                                rs,
                                organization_id=roll_org_id,
                                team_id=None,
                                estimated_cost_usd=Decimal("0.00400000"),
                            )
                            return True
                        except Exception:
                            return False

                # 4 concurrent $0.004 reservations against $0.010 rolled-over window => 2 win
                outcomes = await asyncio.gather(*(_try_reserve() for _ in range(4)))
                assert sum(outcomes) == 2

                # 11. Revoke admin/rotated key and verify rejection
                await client.post(
                    f"/v1/admin/api-keys/{rotated['id']}/revoke",
                    headers={"Authorization": f"Bearer {key_admin_a['api_key']}"},
                )
                assert (await client.get("/v1/models", headers=new_auth)).status_code == 401

                # 12. Metrics endpoint exposes M1 metrics
                metrics_resp = await client.get("/metrics")
                assert metrics_resp.status_code == 200
                assert "modelmesh_inference_requests_total" in metrics_resp.text
                assert "modelmesh_provider_failovers_total" in metrics_resp.text

                # 13. Verify real Kafka events published & redacted
                consumer = AIOKafkaConsumer(
                    settings.kafka_requests_topic,
                    settings.kafka_usage_topic,
                    bootstrap_servers=settings.kafka_bootstrap_servers,
                    auto_offset_reset="earliest",
                    consumer_timeout_ms=3000,
                )
                await consumer.start()
                try:
                    seen_req_ids: set[str] = set()
                    async with asyncio.timeout(15):
                        async for msg in consumer:
                            data = json.loads(msg.value.decode("utf-8"))
                            if data.get("organization_id") == org_a_id:
                                seen_req_ids.add(str(data.get("request_id")))
                                raw_lower = msg.value.decode("utf-8").lower()
                                assert "sk-secret" not in raw_lower
                                assert "12345678" not in raw_lower
                                if req1_id in seen_req_ids and req5_id in seen_req_ids:
                                    break
                    assert req1_id in seen_req_ids
                    assert req5_id in seen_req_ids
                finally:
                    await consumer.stop()
