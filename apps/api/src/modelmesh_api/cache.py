"""Redis exact-match deterministic inference cache with strict tenant isolation."""

import hashlib
import json
from typing import Any, Literal, cast
from uuid import UUID

import redis.asyncio as aioredis
import structlog
from redis.exceptions import RedisError

from modelmesh_api.middleware import CACHE_OPERATIONS_TOTAL

logger = structlog.get_logger(__name__)

CacheStatus = Literal["HIT", "MISS", "BYPASS"]


def is_cache_eligible(
    *,
    cache_enabled_global: bool,
    policy_cache_enabled: bool,
    cache_header: str | None,
    stream: bool,
    temperature: float | None,
) -> tuple[bool, bool]:
    """Return (eligible_for_read_write, explicit_bypass)."""
    if cache_header is not None and cache_header.strip().lower() == "bypass":
        return False, True
    if not cache_enabled_global or not policy_cache_enabled:
        return False, False
    if stream:
        return False, False
    if temperature is not None and temperature != 0.0:
        return False, False
    return True, False


def build_cache_key(
    *,
    organization_id: UUID,
    endpoint_type: Literal["chat_completions", "embeddings", "responses"],
    public_model: str,
    canonical_payload: dict[str, Any],
) -> str:
    """Build deterministic tenant-isolated SHA-256 Redis cache key."""
    serialized = json.dumps(
        canonical_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return f"mm:cache:v1:{organization_id}:{endpoint_type}:{public_model}:{digest}"


class InferenceCache:
    """Tenant-isolated Redis exact-match inference cache."""

    def __init__(self, client: aioredis.Redis) -> None:
        self._client = client

    async def get_json(
        self,
        key: str,
        *,
        endpoint_type: str,
    ) -> dict[str, Any] | None:
        try:
            raw = await cast(object, self._client.get(key))  # type: ignore[misc]
            if not raw:
                CACHE_OPERATIONS_TOTAL.labels(endpoint_type=endpoint_type, outcome="miss").inc()
                return None
            parsed = json.loads(str(raw))
            if isinstance(parsed, dict):
                CACHE_OPERATIONS_TOTAL.labels(endpoint_type=endpoint_type, outcome="hit").inc()
                return parsed
        except (RedisError, OSError, ValueError, TypeError) as exc:
            logger.warning(
                "inference_cache_read_failed",
                endpoint_type=endpoint_type,
                error_type=type(exc).__name__,
            )
        CACHE_OPERATIONS_TOTAL.labels(endpoint_type=endpoint_type, outcome="miss").inc()
        return None

    async def set_json(
        self,
        key: str,
        payload: dict[str, Any],
        *,
        ttl_seconds: int,
        endpoint_type: str,
    ) -> None:
        if ttl_seconds <= 0:
            return
        try:
            serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
            await cast(
                object,
                self._client.setex(key, ttl_seconds, serialized),  # type: ignore[misc]
            )
        except (RedisError, OSError, TypeError, ValueError) as exc:
            logger.warning(
                "inference_cache_write_failed",
                endpoint_type=endpoint_type,
                error_type=type(exc).__name__,
            )
