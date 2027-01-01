"""Shared M2 inference pipeline helpers: guardrails, cache keys, ledger, and webhook hooks."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from modelmesh_api import repositories as repo
from modelmesh_api.accounting import UsageSettlementRequest, settle_usage
from modelmesh_api.auth import AuthContext
from modelmesh_api.cache import CacheStatus, InferenceCache, is_cache_eligible
from modelmesh_api.config import Settings
from modelmesh_api.errors import GuardrailViolationError
from modelmesh_api.events import EventPublisher
from modelmesh_api.guardrails import GuardrailMode, evaluate_guardrail_texts
from modelmesh_api.middleware import GUARDRAIL_EVENTS_TOTAL, INFERENCE_REQUESTS_TOTAL
from modelmesh_api.orm import GuardrailEvent, GuardrailPolicy
from modelmesh_api.webhooks import enqueue_webhook_event

logger = structlog.get_logger(__name__)

EndpointType = Literal["chat_completions", "embeddings", "responses"]


@dataclass(frozen=True, slots=True)
class GuardrailCheckOutcome:
    policy: GuardrailPolicy | None
    action: Literal["none", "audit", "redact", "block"]
    texts: list[str]


async def evaluate_and_record_guardrails(
    *,
    session: AsyncSession,
    event_publisher: EventPublisher,
    settings: Settings,
    auth: AuthContext,
    request_id: str,
    trace_id: str | None,
    requested_model: str,
    routing_strategy: str,
    endpoint_type: EndpointType,
    is_streaming: bool,
    direction: Literal["input", "output"],
    texts: list[str],
    policy: GuardrailPolicy | None,
    latency_ms: int,
    reserved_budget_ids: tuple[UUID, ...] = (),
    reserved_usd: Decimal = Decimal("0"),
) -> GuardrailCheckOutcome:
    """Run active guardrail policy, persist metadata-only audit rows, and enforce blocks."""
    if policy is None or not policy.is_active:
        return GuardrailCheckOutcome(policy=policy, action="none", texts=list(texts))

    mode: GuardrailMode = (
        "block"
        if policy.mode == "block"
        else ("redact" if policy.mode == "redact" else "audit")
    )
    eval_res = evaluate_guardrail_texts(
        texts,
        mode=mode,
        rules_json=policy.rules_json or {},
    )
    if eval_res.action_taken == "none" or not eval_res.matches:
        return GuardrailCheckOutcome(policy=policy, action="none", texts=list(texts))

    assert auth.organization_id is not None and auth.api_key_id is not None
    org_id = auth.organization_id

    for match in eval_res.matches:
        session.add(
            GuardrailEvent(
                request_id=request_id,
                organization_id=org_id,
                team_id=auth.team_id,
                policy_id=policy.id,
                direction=direction,
                rule_code=match.rule_code,
                action_taken=eval_res.action_taken,
                match_count=match.match_count,
            )
        )
        GUARDRAIL_EVENTS_TOTAL.labels(
            direction=direction,
            action_taken=eval_res.action_taken,
            rule_code=match.rule_code,
        ).inc()

    if eval_res.blocked:
        await settle_usage(
            session,
            UsageSettlementRequest(
                request_id=request_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=auth.team_id,
                api_key_id=auth.api_key_id,
                provider_id=None,
                model_id=None,
                requested_model=requested_model,
                upstream_model=None,
                routing_strategy=routing_strategy,
                endpoint_type=endpoint_type,
                is_streaming=is_streaming,
                cache_hit=False,
                guardrail_action="block",
                status="failed",
                http_status=400,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                cost_usd=Decimal("0"),
                usage_estimated=False,
                latency_ms=latency_ms,
                ttft_ms=None,
                failover_attempts=0,
                error_code="guardrail_violation",
                reserved_budget_ids=reserved_budget_ids,
                reserved_usd=reserved_usd,
                webhook_max_attempts=settings.webhook_max_attempts,
            ),
        )
        await enqueue_webhook_event(
            session,
            organization_id=org_id,
            event_type="guardrail.blocked",
            idempotency_source_key=request_id,
            payload={
                "event_type": "guardrail.blocked",
                "request_id": request_id,
                "organization_id": str(org_id),
                "team_id": str(auth.team_id) if auth.team_id else None,
                "endpoint_type": endpoint_type,
                "requested_model": requested_model,
                "direction": direction,
                "rules": [m.rule_code for m in eval_res.matches],
            },
            max_attempts=settings.webhook_max_attempts,
        )
        await session.commit()
        INFERENCE_REQUESTS_TOTAL.labels(
            provider_type="none",
            routing_strategy=routing_strategy,
            status="failed",
            streaming=str(is_streaming).lower(),
        ).inc()
        await event_publisher.publish_inference_request(
            request_id=request_id,
            trace_id=trace_id,
            organization_id=org_id,
            team_id=auth.team_id,
            api_key_id=auth.api_key_id,
            provider_id=None,
            model_id=None,
            requested_model=requested_model,
            upstream_model=None,
            routing_strategy=routing_strategy,
            endpoint_type=endpoint_type,
            is_streaming=is_streaming,
            cache_hit=False,
            guardrail_action="block",
            status="failed",
            http_status=400,
            latency_ms=latency_ms,
            ttft_ms=None,
            failover_attempts=0,
            error_code="guardrail_violation",
        )
    else:
        await session.commit()

    for match in eval_res.matches:
        await event_publisher.publish_guardrail_event(
            request_id=request_id,
            trace_id=trace_id,
            organization_id=org_id,
            team_id=auth.team_id,
            policy_id=policy.id,
            direction=direction,
            rule_code=match.rule_code,
            action_taken=eval_res.action_taken,
            match_count=match.match_count,
        )

    if eval_res.blocked:
        raise GuardrailViolationError(rule_codes=[m.rule_code for m in eval_res.matches])

    return GuardrailCheckOutcome(
        policy=policy,
        action=eval_res.action_taken,
        texts=eval_res.texts,
    )


async def resolve_guardrail_policy_for_auth(
    session: AsyncSession, auth: AuthContext
) -> GuardrailPolicy | None:
    assert auth.organization_id is not None
    return await repo.resolve_effective_guardrail_policy(
        session, auth.organization_id, auth.team_id
    )


async def lookup_cached_response(
    *,
    cache: InferenceCache | None,
    settings: Settings,
    policy_cache_enabled: bool,
    cache_header: str | None,
    stream: bool,
    temperature: float | None,
    cache_key: str,
    endpoint_type: EndpointType,
) -> tuple[dict[str, Any] | None, bool, CacheStatus]:
    """Return (cached_payload, should_write_on_success, initial_cache_status)."""
    eligible, bypass = is_cache_eligible(
        cache_enabled_global=settings.cache_enabled,
        policy_cache_enabled=policy_cache_enabled,
        cache_header=cache_header,
        stream=stream,
        temperature=temperature,
    )
    if bypass or not eligible or cache is None:
        return None, False, "BYPASS"

    cached = await cache.get_json(cache_key, endpoint_type=endpoint_type)
    if cached is not None:
        return cached, False, "HIT"
    return None, True, "MISS"


async def enqueue_circuit_opened_webhook(
    *,
    session: AsyncSession,
    settings: Settings,
    organization_id: UUID,
    provider_id: UUID,
    provider_name: str,
    provider_type: str,
    request_id: str,
) -> None:
    await enqueue_webhook_event(
        session,
        organization_id=organization_id,
        event_type="circuit.opened",
        idempotency_source_key=f"{provider_id}:{request_id}",
        payload={
            "event_type": "circuit.opened",
            "organization_id": str(organization_id),
            "provider_id": str(provider_id),
            "provider_name": provider_name,
            "provider_type": provider_type,
            "request_id": request_id,
        },
        max_attempts=settings.webhook_max_attempts,
    )
    await session.commit()
