"""Unit tests for rate limiting, circuit breakers, EWMA latency, and routing."""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from modelmesh_api.errors import ServiceUnavailableError
from modelmesh_api.orm import ModelCatalog, Provider
from modelmesh_api.resilience import (
    CircuitBreakerStore,
    CircuitSnapshot,
    LatencyTracker,
    RedisRateLimiter,
)
from modelmesh_api.routing import rank_candidates


class InMemoryRedisStub:
    """Minimal async Redis stub for deterministic unit testing of resilience logic."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.store: dict[str, str] = {}

    async def eval(self, _script: str, _numkeys: int, *args: Any) -> list[int]:
        if self.fail:
            raise RedisConnectionError("redis down")
        rpm_key, tpm_key = str(args[0]), str(args[1])
        rpm_limit, tpm_limit, est_tokens = int(args[2]), int(args[3]), int(args[4])
        curr_rpm = int(self.store.get(rpm_key, "0"))
        curr_tpm = int(self.store.get(tpm_key, "0"))
        if curr_rpm + 1 > rpm_limit or curr_tpm + est_tokens > tpm_limit:
            return [0, max(0, rpm_limit - curr_rpm), max(0, tpm_limit - curr_tpm)]
        self.store[rpm_key] = str(curr_rpm + 1)
        self.store[tpm_key] = str(curr_tpm + est_tokens)
        return [1, max(0, rpm_limit - (curr_rpm + 1)), max(0, tpm_limit - (curr_tpm + est_tokens))]

    async def get(self, key: str) -> str | None:
        if self.fail:
            raise RedisConnectionError("redis down")
        return self.store.get(key)

    async def mget(self, keys: list[str]) -> list[str | None]:
        if self.fail:
            raise RedisConnectionError("redis down")
        return [self.store.get(k) for k in keys]

    async def set(
        self, key: str, value: str, *, nx: bool = False, ex: int | None = None
    ) -> bool:
        if self.fail:
            raise RedisConnectionError("redis down")
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def delete(self, *keys: str) -> int:
        for k in keys:
            self.store.pop(k, None)
        return len(keys)

    async def incrby(self, key: str, amount: int) -> int:
        val = int(self.store.get(key, "0")) + amount
        self.store[key] = str(val)
        return val

    async def expire(self, _key: str, _ttl: int) -> bool:
        return True


async def test_rate_limiter_enforces_rpm_and_tpm() -> None:
    redis = InMemoryRedisStub()
    limiter = RedisRateLimiter(redis, fail_open=False)  # type: ignore[arg-type]
    org_id, key_id = uuid.uuid4(), uuid.uuid4()

    res1 = await limiter.check_and_consume(
        organization_id=org_id,
        api_key_id=key_id,
        rpm_limit=2,
        tpm_limit=100,
        estimated_tokens=60,
        now_epoch=1200.0,
    )
    assert res1.allowed is True
    assert res1.remaining_requests == 1
    assert res1.remaining_tokens == 40

    # Second call breaches TPM (60 + 60 > 100)
    res2 = await limiter.check_and_consume(
        organization_id=org_id,
        api_key_id=key_id,
        rpm_limit=2,
        tpm_limit=100,
        estimated_tokens=60,
        now_epoch=1205.0,
    )
    assert res2.allowed is False
    assert res2.retry_after_seconds == 55


async def test_rate_limiter_fails_closed_by_default_on_redis_outage() -> None:
    redis = InMemoryRedisStub(fail=True)
    org_id, key_id = uuid.uuid4(), uuid.uuid4()

    closed = RedisRateLimiter(redis, fail_open=False)  # type: ignore[arg-type]
    with pytest.raises(ServiceUnavailableError) as exc_info:
        await closed.check_and_consume(
            organization_id=org_id,
            api_key_id=key_id,
            rpm_limit=10,
            tpm_limit=1000,
            estimated_tokens=10,
        )
    assert exc_info.value.code == "rate_limiter_unavailable"

    open_limiter = RedisRateLimiter(redis, fail_open=True)  # type: ignore[arg-type]
    res = await open_limiter.check_and_consume(
        organization_id=org_id,
        api_key_id=key_id,
        rpm_limit=10,
        tpm_limit=1000,
        estimated_tokens=10,
    )
    assert res.allowed is True


async def test_circuit_breaker_lifecycle_closed_open_half_open_closed() -> None:
    redis = InMemoryRedisStub()
    cb = CircuitBreakerStore(
        redis,  # type: ignore[arg-type]
        failure_threshold=2,
        recovery_seconds=30,
    )
    org_id, prov_id = uuid.uuid4(), uuid.uuid4()

    snap0 = await cb.get_state(org_id, prov_id, now_epoch=100.0)
    assert snap0.state == "CLOSED"

    snap1 = await cb.record_failure(org_id, prov_id, now_epoch=101.0)
    assert snap1.state == "CLOSED"

    snap2 = await cb.record_failure(org_id, prov_id, now_epoch=102.0)
    assert snap2.state == "OPEN"

    # During cooldown, remains OPEN
    snap3 = await cb.get_state(org_id, prov_id, now_epoch=120.0)
    assert snap3.state == "OPEN"

    # After cooldown, transitions to HALF_OPEN and permits single probe
    snap4 = await cb.get_state(org_id, prov_id, now_epoch=135.0)
    assert snap4.state == "HALF_OPEN"
    assert await cb.try_acquire_probe(org_id, prov_id) is True
    assert await cb.try_acquire_probe(org_id, prov_id) is False

    # Success closes circuit
    await cb.record_success(org_id, prov_id)
    snap5 = await cb.get_state(org_id, prov_id, now_epoch=136.0)
    assert snap5.state == "CLOSED"


async def test_ewma_latency_tracker() -> None:
    redis = InMemoryRedisStub()
    tracker = LatencyTracker(redis)  # type: ignore[arg-type]
    org_id, m_id = uuid.uuid4(), uuid.uuid4()

    await tracker.record_latency(org_id, m_id, 100.0)
    await tracker.record_latency(org_id, m_id, 200.0)
    lats = await tracker.get_latencies(org_id, [m_id])
    # 0.3 * 200 + 0.7 * 100 = 130.0
    assert lats[m_id] == pytest.approx(130.0)


def _mk_candidate(
    org_id: uuid.UUID,
    name: str,
    *,
    priority: int,
    input_cost: str,
    output_cost: str,
) -> tuple[ModelCatalog, Provider]:
    p = Provider(
        id=uuid.uuid4(),
        organization_id=org_id,
        name=name,
        provider_type="openai",
        base_url="https://api.openai.com",
        priority=priority,
        status="active",
        config_json={},
    )
    m = ModelCatalog(
        id=uuid.uuid4(),
        organization_id=org_id,
        provider_id=p.id,
        public_model="smart-model",
        upstream_model="gpt-4o-mini",
        capabilities={},
        input_cost_per_1m_usd=Decimal(input_cost),
        output_cost_per_1m_usd=Decimal(output_cost),
        weight=100,
        is_enabled=True,
    )
    return m, p


def test_routing_strategies_and_open_circuit_exclusion() -> None:
    org_id = uuid.uuid4()
    cheap_slow = _mk_candidate(
        org_id, "cheap-slow", priority=20, input_cost="0.10", output_cost="0.20"
    )
    fast_pricy = _mk_candidate(
        org_id, "fast-pricy", priority=10, input_cost="1.00", output_cost="2.00"
    )
    balanced_mid = _mk_candidate(
        org_id, "balanced", priority=30, input_cost="0.20", output_cost="0.30"
    )

    items = [cheap_slow, fast_pricy, balanced_mid]
    latencies = {
        cheap_slow[0].id: 800.0,
        fast_pricy[0].id: 50.0,
        balanced_mid[0].id: 120.0,
    }
    circuits: dict[uuid.UUID, CircuitSnapshot] = {}

    cost_ranked = rank_candidates(
        items, strategy="cost", circuit_snapshots=circuits, latencies_ms=latencies
    )
    assert [c.provider.name for c in cost_ranked] == ["cheap-slow", "balanced", "fast-pricy"]

    lat_ranked = rank_candidates(
        items, strategy="latency", circuit_snapshots=circuits, latencies_ms=latencies
    )
    assert [c.provider.name for c in lat_ranked] == ["fast-pricy", "balanced", "cheap-slow"]

    prio_ranked = rank_candidates(
        items, strategy="priority", circuit_snapshots=circuits, latencies_ms=latencies
    )
    assert [c.provider.name for c in prio_ranked] == ["fast-pricy", "cheap-slow", "balanced"]

    bal_ranked = rank_candidates(
        items, strategy="balanced", circuit_snapshots=circuits, latencies_ms=latencies
    )
    assert bal_ranked[0].provider.name == "balanced"

    # Open circuit excludes provider
    circuits[balanced_mid[1].id] = CircuitSnapshot(state="OPEN", failures=5, opened_until=9999.0)
    filtered = rank_candidates(
        items, strategy="balanced", circuit_snapshots=circuits, latencies_ms=latencies
    )
    assert "balanced" not in [c.provider.name for c in filtered]
