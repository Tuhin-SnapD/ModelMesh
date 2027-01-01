"""Kafka-backed metadata event publishing for inference requests and usage."""

import asyncio
import contextlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

import structlog
from aiokafka import AIOKafkaProducer

from modelmesh_api.config import Settings
from modelmesh_api.middleware import KAFKA_PUBLISH_FAILURES_TOTAL

logger = structlog.get_logger(__name__)


class EventPublisher(Protocol):
    """Protocol for publishing non-sensitive inference and usage events."""

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def publish_inference_request(
        self,
        *,
        request_id: str,
        trace_id: str | None,
        organization_id: UUID,
        team_id: UUID | None,
        api_key_id: UUID,
        provider_id: UUID | None,
        model_id: UUID | None,
        requested_model: str,
        upstream_model: str | None,
        routing_strategy: str,
        is_streaming: bool,
        status: str,
        http_status: int,
        latency_ms: int,
        ttft_ms: int | None,
        failover_attempts: int,
        error_code: str | None,
        endpoint_type: str = "chat_completions",
        cache_hit: bool = False,
        guardrail_action: str = "none",
    ) -> None: ...

    async def publish_usage_recorded(
        self,
        *,
        request_id: str,
        trace_id: str | None,
        organization_id: UUID,
        team_id: UUID | None,
        api_key_id: UUID,
        provider_id: UUID | None,
        model_id: UUID | None,
        requested_model: str,
        upstream_model: str | None,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cost_usd: Decimal,
        usage_estimated: bool,
        endpoint_type: str = "chat_completions",
        cache_hit: bool = False,
    ) -> None: ...

    async def publish_guardrail_event(
        self,
        *,
        request_id: str,
        trace_id: str | None,
        organization_id: UUID,
        team_id: UUID | None,
        policy_id: UUID | None,
        direction: str,
        rule_code: str,
        action_taken: str,
        match_count: int,
    ) -> None: ...


class KafkaEventPublisher:
    """Async Kafka publisher using aiokafka without persisting prompts or credentials."""

    def __init__(self, settings: Settings) -> None:
        self._enabled = settings.kafka_enabled
        self._bootstrap_servers = settings.kafka_bootstrap_servers
        self._client_id = f"{settings.kafka_client_id}-events"
        self._request_timeout_ms = settings.kafka_request_timeout_ms
        self._requests_topic = settings.kafka_requests_topic
        self._usage_topic = settings.kafka_usage_topic
        self._guardrails_topic = settings.kafka_guardrails_topic
        self._producer: AIOKafkaProducer | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if not self._enabled:
            return
        async with self._lock:
            if self._producer is not None:
                return
            producer = AIOKafkaProducer(
                bootstrap_servers=self._bootstrap_servers,
                client_id=self._client_id,
                request_timeout_ms=self._request_timeout_ms,
                value_serializer=lambda v: json.dumps(v).encode("utf-8"),
                key_serializer=lambda k: k.encode("utf-8") if k else None,
            )
            try:
                await producer.start()
                self._producer = producer
            except Exception as exc:
                logger.warning(
                    "kafka_producer_start_deferred",
                    error_type=type(exc).__name__,
                )
                with contextlib.suppress(Exception):
                    await producer.stop()

    async def close(self) -> None:
        async with self._lock:
            if self._producer is not None:
                await self._producer.stop()
                self._producer = None

    async def _send(self, topic: str, key: str, payload: dict[str, object]) -> None:
        if not self._enabled:
            return
        if self._producer is None:
            await self.start()
        if self._producer is None:
            KAFKA_PUBLISH_FAILURES_TOTAL.labels(topic=topic).inc()
            return
        try:
            await self._producer.send_and_wait(topic, key=key, value=payload)
        except Exception as exc:
            KAFKA_PUBLISH_FAILURES_TOTAL.labels(topic=topic).inc()
            logger.warning(
                "kafka_event_publish_failed",
                topic=topic,
                error_type=type(exc).__name__,
            )

    async def publish_inference_request(
        self,
        *,
        request_id: str,
        trace_id: str | None,
        organization_id: UUID,
        team_id: UUID | None,
        api_key_id: UUID,
        provider_id: UUID | None,
        model_id: UUID | None,
        requested_model: str,
        upstream_model: str | None,
        routing_strategy: str,
        is_streaming: bool,
        status: str,
        http_status: int,
        latency_ms: int,
        ttft_ms: int | None,
        failover_attempts: int,
        error_code: str | None,
        endpoint_type: str = "chat_completions",
        cache_hit: bool = False,
        guardrail_action: str = "none",
    ) -> None:
        payload: dict[str, object] = {
            "event_type": "inference.request.completed",
            "schema_version": 2,
            "request_id": request_id,
            "trace_id": trace_id,
            "organization_id": str(organization_id),
            "team_id": str(team_id) if team_id else None,
            "api_key_id": str(api_key_id),
            "provider_id": str(provider_id) if provider_id else None,
            "model_id": str(model_id) if model_id else None,
            "requested_model": requested_model,
            "upstream_model": upstream_model,
            "routing_strategy": routing_strategy,
            "endpoint_type": endpoint_type,
            "is_streaming": is_streaming,
            "cache_hit": cache_hit,
            "guardrail_action": guardrail_action,
            "status": status,
            "http_status": http_status,
            "latency_ms": latency_ms,
            "ttft_ms": ttft_ms,
            "failover_attempts": failover_attempts,
            "error_code": error_code,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        await self._send(self._requests_topic, str(organization_id), payload)

    async def publish_usage_recorded(
        self,
        *,
        request_id: str,
        trace_id: str | None,
        organization_id: UUID,
        team_id: UUID | None,
        api_key_id: UUID,
        provider_id: UUID | None,
        model_id: UUID | None,
        requested_model: str,
        upstream_model: str | None,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cost_usd: Decimal,
        usage_estimated: bool,
        endpoint_type: str = "chat_completions",
        cache_hit: bool = False,
    ) -> None:
        payload: dict[str, object] = {
            "event_type": "usage.recorded",
            "schema_version": 2,
            "request_id": request_id,
            "trace_id": trace_id,
            "organization_id": str(organization_id),
            "team_id": str(team_id) if team_id else None,
            "api_key_id": str(api_key_id),
            "provider_id": str(provider_id) if provider_id else None,
            "model_id": str(model_id) if model_id else None,
            "requested_model": requested_model,
            "upstream_model": upstream_model,
            "endpoint_type": endpoint_type,
            "cache_hit": cache_hit,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cost_usd": str(cost_usd),
            "usage_estimated": usage_estimated,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        await self._send(self._usage_topic, str(organization_id), payload)

    async def publish_guardrail_event(
        self,
        *,
        request_id: str,
        trace_id: str | None,
        organization_id: UUID,
        team_id: UUID | None,
        policy_id: UUID | None,
        direction: str,
        rule_code: str,
        action_taken: str,
        match_count: int,
    ) -> None:
        payload: dict[str, object] = {
            "event_type": "guardrail.triggered",
            "schema_version": 1,
            "request_id": request_id,
            "trace_id": trace_id,
            "organization_id": str(organization_id),
            "team_id": str(team_id) if team_id else None,
            "policy_id": str(policy_id) if policy_id else None,
            "direction": direction,
            "rule_code": rule_code,
            "action_taken": action_taken,
            "match_count": match_count,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        await self._send(self._guardrails_topic, str(organization_id), payload)
