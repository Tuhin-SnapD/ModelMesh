"""Tests for /health/live and /health/ready endpoints and correlation headers."""

import httpx
import pytest

from conftest import (
    FakeFailingDependency,
    FakeHealthyDependency,
    FakeSlowDependency,
    build_test_settings,
)
from modelmesh_api.main import create_app


async def test_liveness_succeeds_even_when_all_dependencies_fail() -> None:
    failing = FakeFailingDependency(ConnectionError("postgresql://user:secret@db/app"))
    app = create_app(
        build_test_settings(),
        db_manager=failing,
        redis_manager=failing,
        kafka_manager=failing,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/health/live",
                headers={"X-Request-ID": "corr-live-1"},
            )

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "modelmesh-api"}
    assert response.headers["x-request-id"] == "corr-live-1"


async def test_liveness_generates_request_id_when_absent() -> None:
    healthy = FakeHealthyDependency()
    app = create_app(
        build_test_settings(),
        db_manager=healthy,
        redis_manager=healthy,
        kafka_manager=healthy,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health/live")

    assert response.status_code == 200
    assert len(response.headers["x-request-id"]) == 32


async def test_readiness_returns_200_when_all_dependencies_healthy() -> None:
    db = FakeHealthyDependency()
    redis = FakeHealthyDependency()
    kafka = FakeHealthyDependency()
    app = create_app(
        build_test_settings(),
        db_manager=db,
        redis_manager=redis,
        kafka_manager=kafka,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health/ready")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert set(payload["checks"].keys()) == {"postgres", "redis", "kafka"}
    assert all(check["status"] == "ok" for check in payload["checks"].values())
    assert db.closed and redis.closed and kafka.closed


@pytest.mark.parametrize("failing_name", ["postgres", "redis", "kafka"])
async def test_readiness_returns_503_when_any_dependency_fails(
    failing_name: str,
) -> None:
    healthy = FakeHealthyDependency()
    failing = FakeFailingDependency(ConnectionRefusedError("secret-host-refused"))

    app = create_app(
        build_test_settings(),
        db_manager=failing if failing_name == "postgres" else healthy,
        redis_manager=failing if failing_name == "redis" else healthy,
        kafka_manager=failing if failing_name == "kafka" else healthy,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health/ready")

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["checks"][failing_name]["status"] == "error"
    assert payload["checks"][failing_name]["error"] == "ConnectionRefusedError"
    assert "secret-host-refused" not in response.text


async def test_readiness_times_out_slow_dependency() -> None:
    healthy = FakeHealthyDependency()
    slow = FakeSlowDependency(delay_seconds=1.0)
    app = create_app(
        build_test_settings(readiness_timeout_seconds=0.15),
        db_manager=healthy,
        redis_manager=slow,
        kafka_manager=healthy,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health/ready")

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["checks"]["redis"]["status"] == "error"
    assert payload["checks"]["redis"]["error"] == "TimeoutError"
