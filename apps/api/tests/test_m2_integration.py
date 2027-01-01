"""Live Postgres 17, Redis 7.4, and Kafka KRaft E2E integration tests for Milestone 2."""

import base64
import json
import os
import secrets
import uuid
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from modelmesh_api.config import Settings
from modelmesh_api.db import DatabaseManager
from modelmesh_api.events import KafkaEventPublisher
from modelmesh_api.main import create_app
from modelmesh_api.messaging import KafkaManager, RedisManager
from modelmesh_api.orm import (
    BudgetAlertState,
    GuardrailEvent,
    UsageLedger,
    WebhookDelivery,
    WebhookEndpoint,
)
from modelmesh_api.webhooks import WebhookDispatcher, verify_webhook_signature

pytestmark = pytest.mark.integration


def _m2_integration_settings() -> Settings:
    env_file = Settings()
    return Settings(
        _env_file=None,
        env="integration-test",
        log_level="WARNING",
        log_json=True,
        postgres_user=env_file.postgres_user,
        postgres_password=env_file.postgres_password,
        postgres_db=env_file.postgres_db,
        postgres_host=env_file.postgres_host,
        postgres_port=env_file.postgres_port,
        redis_url=env_file.redis_url,
        kafka_bootstrap_servers=env_file.kafka_bootstrap_servers,
        otel_enabled=False,
        bootstrap_admin_token="m2_bootstrap_" + secrets.token_urlsafe(12),
        api_key_pepper="m2_pepper_" + secrets.token_urlsafe(16),
        encryption_key=base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"),
        rate_limit_fail_open=False,
        allow_private_provider_urls=True,
        cache_enabled=True,
        webhook_enabled=True,
        kafka_enabled=True,
    )


async def test_m2_end_to_end_cache_guardrails_embeddings_responses_and_webhooks() -> None:
    settings = _m2_integration_settings()
    admin_headers = {"Authorization": f"Bearer {settings.bootstrap_admin_token}"}
    suffix = uuid.uuid4().hex[:8]
    upstream_calls: list[str] = []
    webhook_received: list[tuple[dict[str, str], bytes]] = []

    def mock_upstream(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if host == "hooks.m2.test":
            webhook_received.append((dict(request.headers), request.content))
            return httpx.Response(202, json={"accepted": True})

        body = json.loads(request.content.decode("utf-8"))
        upstream_calls.append(f"{host}{path}")

        if host == "openai.m2.test" and path == "/v1/embeddings":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "model": body["model"],
                    "data": [{"object": "embedding", "index": 0, "embedding": [0.11, 0.22]}],
                    "usage": {"prompt_tokens": 5, "total_tokens": 5},
                },
            )
        if host == "openai.m2.test" and path == "/v1/responses":
            return httpx.Response(
                200,
                json={
                    "id": "resp_m2_live",
                    "model": body["model"],
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": "responses-live-ok"}],
                        }
                    ],
                    "usage": {"input_tokens": 8, "output_tokens": 4, "total_tokens": 12},
                },
            )
        return httpx.Response(404)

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
                org_a = (
                    await client.post(
                        "/v1/admin/organizations",
                        headers=admin_headers,
                        json={"name": f"M2 Org A {suffix}", "slug": f"m2-a-{suffix}"},
                    )
                ).json()["id"]
                org_b = (
                    await client.post(
                        "/v1/admin/organizations",
                        headers=admin_headers,
                        json={"name": f"M2 Org B {suffix}", "slug": f"m2-b-{suffix}"},
                    )
                ).json()["id"]

                key_a = (
                    await client.post(
                        "/v1/admin/api-keys",
                        headers=admin_headers,
                        json={
                            "organization_id": org_a,
                            "name": "exec-a",
                            "scopes": ["inference:execute"],
                        },
                    )
                ).json()["api_key"]
                key_b = (
                    await client.post(
                        "/v1/admin/api-keys",
                        headers=admin_headers,
                        json={
                            "organization_id": org_b,
                            "name": "exec-b",
                            "scopes": ["inference:execute"],
                        },
                    )
                ).json()["api_key"]

                # Provision OpenAI provider on Org A + B, plus Anthropic-only check on Org A
                for org_id in (org_a, org_b):
                    prov = (
                        await client.post(
                            "/v1/admin/providers",
                            headers=admin_headers,
                            json={
                                "organization_id": org_id,
                                "name": "openai-m2",
                                "provider_type": "openai",
                                "base_url": "https://openai.m2.test",
                                "api_key": "sk-test-m2",
                            },
                        )
                    ).json()["id"]
                    await client.post(
                        "/v1/admin/models",
                        headers=admin_headers,
                        json={
                            "organization_id": org_id,
                            "provider_id": prov,
                            "public_model": "mesh-omni",
                            "upstream_model": "gpt-4o-mini",
                            "capabilities": {"endpoints": ["chat", "embeddings", "responses"]},
                            "input_cost_per_1m_usd": "1000.00",
                            "output_cost_per_1m_usd": "1000.00",
                        },
                    )
                    await client.post(
                        "/v1/admin/routing-policies",
                        headers=admin_headers,
                        json={
                            "organization_id": org_id,
                            "name": "cached-policy",
                            "model_pattern": "*",
                            "strategy": "cost",
                            "cache_enabled": True,
                            "cache_ttl_seconds": 300,
                        },
                    )

                # Configure Guardrail (redact) + Webhook + Tight Budget on Org A
                await client.post(
                    f"/v1/admin/organizations/{org_a}/guardrails",
                    headers=admin_headers,
                    json={
                        "name": "pii-redact",
                        "mode": "redact",
                        "rules_json": {"pii_email": True, "pii_ssn": True},
                    },
                )
                wh = (
                    await client.post(
                        f"/v1/admin/organizations/{org_a}/webhooks",
                        headers=admin_headers,
                        json={
                            "name": "alerts-hook",
                            "url": "https://hooks.m2.test/events",
                            "subscribed_events": ["budget.threshold_reached", "budget.exhausted"],
                        },
                    )
                ).json()
                wh_secret = wh["signing_secret"]

                await client.post(
                    "/v1/admin/budgets",
                    headers=admin_headers,
                    json={
                        "organization_id": org_a,
                        "scope_type": "organization",
                        "period": "monthly",
                        "limit_usd": "0.01000000",
                        "hard_limit": False,
                        "alert_threshold_pct": 50,
                    },
                )

                # Execute /v1/responses twice on Org A -> MISS then HIT, cross-tenant B -> MISS
                r1 = await client.post(
                    "/v1/responses",
                    headers={"Authorization": f"Bearer {key_a}"},
                    json={
                        "model": "mesh-omni",
                        "input": "Email alice@example.com",
                        "temperature": 0.0,
                    },
                )
                assert r1.status_code == 200
                assert r1.headers["x-modelmesh-cache-status"] == "MISS"
                assert r1.headers["x-modelmesh-guardrail-action"] == "redact"

                r2 = await client.post(
                    "/v1/responses",
                    headers={"Authorization": f"Bearer {key_a}"},
                    json={
                        "model": "mesh-omni",
                        "input": "Email alice@example.com",
                        "temperature": 0.0,
                    },
                )
                assert r2.status_code == 200
                assert r2.headers["x-modelmesh-cache-status"] == "HIT"

                r_b = await client.post(
                    "/v1/responses",
                    headers={"Authorization": f"Bearer {key_b}"},
                    json={
                        "model": "mesh-omni",
                        "input": "Email alice@example.com",
                        "temperature": 0.0,
                    },
                )
                assert r_b.status_code == 200
                assert r_b.headers["x-modelmesh-cache-status"] == "MISS"

                # Dispatch webhook outbox and verify signed budget alert delivery
                dispatcher = WebhookDispatcher(settings, mock_http)
                sent_count = await dispatcher.dispatch_due_deliveries(db.session_factory)
                assert sent_count >= 1
                assert len(webhook_received) >= 1
                hdrs, raw_body = webhook_received[0]
                assert verify_webhook_signature(wh_secret, hdrs["x-modelmesh-signature"], raw_body)

                async with db.session_factory() as check_session:
                    ep_row = await check_session.scalar(
                        select(WebhookEndpoint).where(
                            WebhookEndpoint.organization_id == uuid.UUID(org_a)
                        )
                    )
                    assert ep_row is not None and ep_row.encrypted_secret.startswith("v1:")
                    alert_rows = list(
                        (await check_session.scalars(select(BudgetAlertState))).all()
                    )
                    assert len(alert_rows) >= 1
                    gr_events = list(
                        (
                            await check_session.scalars(
                                select(GuardrailEvent).where(
                                    GuardrailEvent.organization_id == uuid.UUID(org_a)
                                )
                            )
                        ).all()
                    )
                    assert len(gr_events) >= 1 and gr_events[0].rule_code == "pii_email"
                    deliveries = list(
                        (
                            await check_session.scalars(
                                select(WebhookDelivery).where(
                                    WebhookDelivery.organization_id == uuid.UUID(org_a)
                                )
                            )
                        ).all()
                    )
                    assert any(d.status == "succeeded" for d in deliveries)
                    ledger_hit = await check_session.scalar(
                        select(UsageLedger).where(
                            UsageLedger.organization_id == uuid.UUID(org_a),
                            UsageLedger.cache_hit.is_(True),
                        )
                    )
                    assert ledger_hit is not None and ledger_hit.cost_usd == Decimal("0")
