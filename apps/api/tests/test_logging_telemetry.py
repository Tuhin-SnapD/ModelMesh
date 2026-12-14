"""Tests for FastAPI OpenTelemetry bootstrap and messaging/db managers."""

import httpx

from conftest import FakeHealthyDependency, build_test_settings
from modelmesh_api.db import DatabaseManager
from modelmesh_api.main import create_app
from modelmesh_api.messaging import KafkaManager, RedisManager


async def test_create_app_with_otel_enabled() -> None:
    healthy = FakeHealthyDependency()
    app = create_app(
        build_test_settings(otel_enabled=True, otel_exporter_otlp_endpoint=""),
        db_manager=healthy,
        redis_manager=healthy,
        kafka_manager=healthy,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


async def test_managers_instantiate_and_close_cleanly() -> None:
    settings = build_test_settings()
    db = DatabaseManager(settings)
    redis = RedisManager(settings)
    kafka = KafkaManager(settings)

    await kafka.close()
    await redis.close()
    await db.close()
