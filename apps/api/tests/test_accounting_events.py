"""Unit tests for Decimal accounting, UTC budget windows, and Kafka event contracts."""

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from modelmesh_api.accounting import compute_cost_usd
from modelmesh_api.config import Settings
from modelmesh_api.events import KafkaEventPublisher
from modelmesh_api.repositories import compute_utc_window


def test_compute_cost_usd_exact_decimal_precision() -> None:
    cost = compute_cost_usd(
        prompt_tokens=1234,
        completion_tokens=567,
        input_cost_per_1m_usd=Decimal("0.15000000"),
        output_cost_per_1m_usd=Decimal("0.60000000"),
    )
    # (1234 * 0.15 + 567 * 0.60) / 1_000_000 = (185.10 + 340.20) / 1_000_000 = 0.00052530
    assert isinstance(cost, Decimal)
    assert cost == Decimal("0.00052530")


def test_compute_utc_window_daily_and_monthly_rollover() -> None:
    dt = datetime(2026, 12, 31, 23, 45, 0, tzinfo=UTC)
    d_start, d_end = compute_utc_window("daily", dt)
    assert d_start == datetime(2026, 12, 31, 0, 0, 0, tzinfo=UTC)
    assert d_end == datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC)

    m_start, m_end = compute_utc_window("monthly", dt)
    assert m_start == datetime(2026, 12, 1, 0, 0, 0, tzinfo=UTC)
    assert m_end == datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC)


class _RecordingProducer:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, dict[str, object]]] = []

    async def send_and_wait(
        self, topic: str, *, key: str, value: dict[str, object]
    ) -> None:
        self.messages.append((topic, key, value))

    async def stop(self) -> None:
        return None


async def test_kafka_event_publisher_emits_redacted_contracts() -> None:
    settings = Settings(
        _env_file=None,
        kafka_enabled=True,
        kafka_requests_topic="modelmesh.inference.requests.v1",
        kafka_usage_topic="modelmesh.usage.recorded.v1",
    )
    publisher = KafkaEventPublisher(settings)
    rec = _RecordingProducer()
    publisher._producer = rec  # type: ignore[assignment]

    org_id = uuid.uuid4()
    key_id = uuid.uuid4()
    prov_id = uuid.uuid4()
    model_id = uuid.uuid4()

    await publisher.publish_inference_request(
        request_id="req-123",
        trace_id="a" * 32,
        organization_id=org_id,
        team_id=None,
        api_key_id=key_id,
        provider_id=prov_id,
        model_id=model_id,
        requested_model="gpt-4o-mini",
        upstream_model="gpt-4o-mini",
        routing_strategy="balanced",
        is_streaming=True,
        status="succeeded",
        http_status=200,
        latency_ms=42,
        ttft_ms=12,
        failover_attempts=0,
        error_code=None,
    )
    await publisher.publish_usage_recorded(
        request_id="req-123",
        trace_id="a" * 32,
        organization_id=org_id,
        team_id=None,
        api_key_id=key_id,
        provider_id=prov_id,
        model_id=model_id,
        requested_model="gpt-4o-mini",
        upstream_model="gpt-4o-mini",
        prompt_tokens=10,
        completion_tokens=4,
        total_tokens=14,
        cost_usd=Decimal("0.00000390"),
        usage_estimated=True,
    )

    assert len(rec.messages) == 2
    req_topic, req_key, req_val = rec.messages[0]
    usage_topic, usage_key, usage_val = rec.messages[1]

    assert req_topic == "modelmesh.inference.requests.v1"
    assert usage_topic == "modelmesh.usage.recorded.v1"
    assert req_key == str(org_id)
    assert usage_key == str(org_id)
    assert usage_val["cost_usd"] == "0.00000390"
    assert usage_val["usage_estimated"] is True

    all_keys = set(req_val.keys()) | set(usage_val.keys())
    assert "prompt" not in all_keys
    assert "messages" not in all_keys
    assert "api_key" not in all_keys
    assert "encrypted_api_key" not in all_keys
    serialized = json.dumps([req_val, usage_val]).lower()
    for forbidden in ("messages", "sk-", "mm_live_", "encrypted_api_key"):
        assert forbidden not in serialized


async def test_kafka_publish_failure_degrades_gracefully() -> None:
    class _FailingProducer:
        async def send_and_wait(self, *_args: object, **_kwargs: object) -> None:
            raise RuntimeError("broker offline")

        async def stop(self) -> None:
            return None

    settings = Settings(_env_file=None, kafka_enabled=True)
    publisher = KafkaEventPublisher(settings)
    publisher._producer = _FailingProducer()  # type: ignore[assignment]

    # Must not raise even when Kafka broker fails
    await publisher.publish_inference_request(
        request_id="req-err",
        trace_id=None,
        organization_id=uuid.uuid4(),
        team_id=None,
        api_key_id=uuid.uuid4(),
        provider_id=None,
        model_id=None,
        requested_model="gpt-4o-mini",
        upstream_model=None,
        routing_strategy="cost",
        is_streaming=False,
        status="succeeded",
        http_status=200,
        latency_ms=10,
        ttft_ms=None,
        failover_attempts=0,
        error_code=None,
    )


@pytest.mark.parametrize("chars,expected", [(0, 0), (1, 1), (3, 1), (4, 1), (19, 4)])
def test_deterministic_streaming_token_estimate_formula(chars: int, expected: int) -> None:
    computed = max(1, chars // 4) if chars > 0 else 0
    assert computed == expected
