"""Redis-backed rate limiting, circuit breakers, and EWMA latency tracking."""

import json
import time
from dataclasses import dataclass
from typing import Literal, cast
from uuid import UUID

import redis.asyncio as aioredis
import structlog
from redis.exceptions import RedisError

from modelmesh_api.errors import ServiceUnavailableError

logger = structlog.get_logger(__name__)

_RATE_LIMIT_LUA = """
local rpm_key = KEYS[1]
local tpm_key = KEYS[2]
local rpm_limit = tonumber(ARGV[1])
local tpm_limit = tonumber(ARGV[2])
local est_tokens = tonumber(ARGV[3])
local ttl_sec = tonumber(ARGV[4])

local curr_rpm = tonumber(redis.call('GET', rpm_key) or '0')
local curr_tpm = tonumber(redis.call('GET', tpm_key) or '0')

if (curr_rpm + 1) > rpm_limit or (curr_tpm + est_tokens) > tpm_limit then
    local rpm_rem = math.max(0, rpm_limit - curr_rpm)
    local tpm_rem = math.max(0, tpm_limit - curr_tpm)
    return {0, rpm_rem, tpm_rem}
end

local new_rpm = redis.call('INCR', rpm_key)
if new_rpm == 1 then
    redis.call('EXPIRE', rpm_key, ttl_sec)
end

local new_tpm = redis.call('INCRBY', tpm_key, est_tokens)
if new_tpm == est_tokens then
    redis.call('EXPIRE', tpm_key, ttl_sec)
end

return {1, math.max(0, rpm_limit - new_rpm), math.max(0, tpm_limit - new_tpm)}
"""


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    remaining_requests: int
    remaining_tokens: int
    retry_after_seconds: int


class RedisRateLimiter:
    """Atomic Redis sliding-minute RPM/TPM rate limiter."""

    def __init__(self, client: aioredis.Redis, *, fail_open: bool = False) -> None:
        self._client = client
        self._fail_open = fail_open

    async def check_and_consume(
        self,
        *,
        organization_id: UUID,
        api_key_id: UUID,
        rpm_limit: int,
        tpm_limit: int,
        estimated_tokens: int,
        now_epoch: float | None = None,
    ) -> RateLimitResult:
        now = now_epoch if now_epoch is not None else time.time()
        minute_bucket = int(now // 60)
        retry_after = max(1, 60 - int(now % 60))
        rpm_key = f"mm:rl:rpm:{organization_id}:{api_key_id}:{minute_bucket}"
        tpm_key = f"mm:rl:tpm:{organization_id}:{api_key_id}:{minute_bucket}"

        try:
            raw = await cast(
                object,
                self._client.eval(  # type: ignore[misc]
                    _RATE_LIMIT_LUA,
                    2,
                    rpm_key,
                    tpm_key,
                    str(rpm_limit),
                    str(tpm_limit),
                    str(max(1, estimated_tokens)),
                    "65",
                ),
            )
            vals = list(cast(list[int], raw))
            allowed = bool(int(vals[0]))
            return RateLimitResult(
                allowed=allowed,
                remaining_requests=int(vals[1]),
                remaining_tokens=int(vals[2]),
                retry_after_seconds=0 if allowed else retry_after,
            )
        except (RedisError, OSError) as exc:
            logger.warning(
                "rate_limiter_redis_error",
                fail_open=self._fail_open,
                error_type=type(exc).__name__,
            )
            if self._fail_open:
                return RateLimitResult(
                    allowed=True,
                    remaining_requests=rpm_limit,
                    remaining_tokens=tpm_limit,
                    retry_after_seconds=0,
                )
            raise ServiceUnavailableError(
                "Rate limiter is temporarily unavailable.",
                code="rate_limiter_unavailable",
            ) from exc

    async def reconcile_tokens(
        self,
        *,
        organization_id: UUID,
        api_key_id: UUID,
        token_delta: int,
        now_epoch: float | None = None,
    ) -> None:
        if token_delta <= 0:
            return
        now = now_epoch if now_epoch is not None else time.time()
        minute_bucket = int(now // 60)
        tpm_key = f"mm:rl:tpm:{organization_id}:{api_key_id}:{minute_bucket}"
        try:
            await cast(object, self._client.incrby(tpm_key, token_delta))  # type: ignore[misc]
            await cast(object, self._client.expire(tpm_key, 65))  # type: ignore[misc]
        except (RedisError, OSError):
            return


CircuitState = Literal["CLOSED", "OPEN", "HALF_OPEN"]


@dataclass(frozen=True, slots=True)
class CircuitSnapshot:
    state: CircuitState
    failures: int
    opened_until: float


class CircuitBreakerStore:
    """Shared per-provider circuit breaker state stored in Redis."""

    def __init__(
        self,
        client: aioredis.Redis,
        *,
        failure_threshold: int = 5,
        recovery_seconds: int = 30,
    ) -> None:
        self._client = client
        self._failure_threshold = failure_threshold
        self._recovery_seconds = recovery_seconds

    @staticmethod
    def _key(organization_id: UUID, provider_id: UUID) -> str:
        return f"mm:cb:{organization_id}:{provider_id}"

    @staticmethod
    def _probe_key(organization_id: UUID, provider_id: UUID) -> str:
        return f"mm:cb:probe:{organization_id}:{provider_id}"

    async def get_state(
        self,
        organization_id: UUID,
        provider_id: UUID,
        *,
        now_epoch: float | None = None,
    ) -> CircuitSnapshot:
        now = now_epoch if now_epoch is not None else time.time()
        try:
            raw = await cast(
                object,
                self._client.get(self._key(organization_id, provider_id)),  # type: ignore[misc]
            )
            if not raw:
                return CircuitSnapshot(state="CLOSED", failures=0, opened_until=0.0)
            data = json.loads(str(raw))
            state = str(data.get("state", "CLOSED"))
            failures = int(data.get("failures", 0))
            opened_until = float(data.get("opened_until", 0.0))
            if state == "OPEN" and now >= opened_until:
                return CircuitSnapshot(
                    state="HALF_OPEN",
                    failures=failures,
                    opened_until=opened_until,
                )
            typed_state: CircuitState = (
                "OPEN" if state == "OPEN" else ("HALF_OPEN" if state == "HALF_OPEN" else "CLOSED")
            )
            return CircuitSnapshot(state=typed_state, failures=failures, opened_until=opened_until)
        except (RedisError, OSError, ValueError, TypeError):
            return CircuitSnapshot(state="CLOSED", failures=0, opened_until=0.0)

    async def try_acquire_probe(self, organization_id: UUID, provider_id: UUID) -> bool:
        try:
            acquired = await cast(
                object,
                self._client.set(  # type: ignore[misc]
                    self._probe_key(organization_id, provider_id),
                    "1",
                    nx=True,
                    ex=self._recovery_seconds,
                ),
            )
            return bool(acquired)
        except (RedisError, OSError):
            return True

    async def record_success(self, organization_id: UUID, provider_id: UUID) -> None:
        try:
            await cast(
                object,
                self._client.delete(  # type: ignore[misc]
                    self._key(organization_id, provider_id),
                    self._probe_key(organization_id, provider_id),
                ),
            )
        except (RedisError, OSError):
            return

    async def record_failure(
        self,
        organization_id: UUID,
        provider_id: UUID,
        *,
        now_epoch: float | None = None,
    ) -> CircuitSnapshot:
        now = now_epoch if now_epoch is not None else time.time()
        current = await self.get_state(organization_id, provider_id, now_epoch=now)
        failures = current.failures + 1
        if current.state == "HALF_OPEN" or failures >= self._failure_threshold:
            snap = CircuitSnapshot(
                state="OPEN",
                failures=failures,
                opened_until=now + self._recovery_seconds,
            )
        else:
            snap = CircuitSnapshot(state="CLOSED", failures=failures, opened_until=0.0)

        try:
            payload = json.dumps(
                {
                    "state": snap.state,
                    "failures": snap.failures,
                    "opened_until": snap.opened_until,
                }
            )
            await cast(
                object,
                self._client.set(  # type: ignore[misc]
                    self._key(organization_id, provider_id),
                    payload,
                    ex=max(60, self._recovery_seconds * 4),
                ),
            )
            await cast(
                object,
                self._client.delete(self._probe_key(organization_id, provider_id)),  # type: ignore[misc]
            )
        except (RedisError, OSError):
            pass
        return snap


class LatencyTracker:
    """EWMA latency tracking per tenant model route."""

    DEFAULT_LATENCY_MS = 250.0
    ALPHA = 0.3

    def __init__(self, client: aioredis.Redis) -> None:
        self._client = client

    @staticmethod
    def _key(organization_id: UUID, model_id: UUID) -> str:
        return f"mm:lat:{organization_id}:{model_id}"

    async def get_latencies(
        self, organization_id: UUID, model_ids: list[UUID]
    ) -> dict[UUID, float]:
        if not model_ids:
            return {}
        keys = [self._key(organization_id, mid) for mid in model_ids]
        try:
            values = cast(
                list[str | None],
                await cast(object, self._client.mget(keys)),  # type: ignore[misc]
            )
            result: dict[UUID, float] = {}
            for mid, raw in zip(model_ids, values, strict=True):
                result[mid] = float(raw) if raw is not None else self.DEFAULT_LATENCY_MS
            return result
        except (RedisError, OSError, ValueError):
            return {mid: self.DEFAULT_LATENCY_MS for mid in model_ids}

    async def record_latency(
        self, organization_id: UUID, model_id: UUID, latency_ms: float
    ) -> None:
        key = self._key(organization_id, model_id)
        try:
            prev_raw = await cast(object, self._client.get(key))  # type: ignore[misc]
            if prev_raw is None:
                ewma = max(1.0, float(latency_ms))
            else:
                ewma = self.ALPHA * max(1.0, float(latency_ms)) + (1.0 - self.ALPHA) * float(
                    str(prev_raw)
                )
            await cast(
                object,
                self._client.set(key, f"{ewma:.2f}", ex=86400),  # type: ignore[misc]
            )
        except (RedisError, OSError, ValueError):
            return
