"""Tests for Prometheus /metrics endpoint."""

import httpx

from conftest import FakeHealthyDependency, build_test_settings
from modelmesh_api.main import create_app


async def test_metrics_endpoint_exposes_prometheus_output() -> None:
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
            live_resp = await client.get("/health/live")
            assert live_resp.status_code == 200
            metrics_resp = await client.get("/metrics")

    assert metrics_resp.status_code == 200
    assert "text/plain" in metrics_resp.headers["content-type"]
    body = metrics_resp.text
    assert "modelmesh_http_requests_total" in body
    assert "modelmesh_http_request_duration_seconds" in body
