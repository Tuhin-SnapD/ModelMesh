"""Redis and Kafka connectivity managers for ModelMesh."""

from typing import cast

import redis.asyncio as aioredis
from aiokafka import AIOKafkaClient

from modelmesh_api.config import Settings


class RedisManager:
    """Manages async Redis client connectivity."""

    def __init__(self, settings: Settings) -> None:
        self._client: aioredis.Redis = aioredis.from_url(  # type: ignore[no-untyped-call]
            settings.redis_url,
            decode_responses=True,
        )

    @property
    def client(self) -> aioredis.Redis:
        return self._client

    async def ping(self) -> None:
        """Verify Redis connectivity."""
        result = await cast(object, self._client.ping())  # type: ignore[misc]
        if result is not True and result != "PONG":
            raise ConnectionError(f"Unexpected Redis PING response: {result!r}")

    async def close(self) -> None:
        """Close the Redis client and release connections."""
        await self._client.aclose()


class KafkaManager:
    """Manages Apache Kafka bootstrap connectivity checks."""

    def __init__(self, settings: Settings) -> None:
        self._bootstrap_servers = settings.kafka_bootstrap_servers
        self._client_id = settings.kafka_client_id
        self._request_timeout_ms = settings.kafka_request_timeout_ms

    async def ping(self) -> None:
        """Verify Kafka cluster connectivity by bootstrapping and fetching metadata."""
        client = AIOKafkaClient(
            bootstrap_servers=self._bootstrap_servers,
            client_id=self._client_id,
            request_timeout_ms=self._request_timeout_ms,
        )
        try:
            await client.bootstrap()
            await client.fetch_all_metadata()
        finally:
            await client.close()

    async def close(self) -> None:
        """No persistent Kafka connections are held during Milestone 0."""
        return None
