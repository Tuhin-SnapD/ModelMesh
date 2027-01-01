"""OpenAI-compatible data-plane schemas and inference execution orchestrator."""

import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any, Literal, cast
from uuid import UUID

import httpx
import structlog
from fastapi import Response
from fastapi.responses import JSONResponse, StreamingResponse
from opentelemetry import trace
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.contextvars import get_contextvars

from modelmesh_api import repositories as repo
from modelmesh_api.accounting import (
    BudgetReservation,
    UsageSettlementRequest,
    compute_cost_usd,
    reserve_budget,
    settle_usage,
)
from modelmesh_api.auth import AuthContext
from modelmesh_api.cache import InferenceCache, build_cache_key
from modelmesh_api.config import Settings
from modelmesh_api.db import DatabaseManager
from modelmesh_api.errors import (
    BadRequestError,
    ModelMeshError,
    NotFoundError,
    RateLimitExceededError,
    ServiceUnavailableError,
    UpstreamProviderError,
    build_error_payload,
)
from modelmesh_api.events import EventPublisher
from modelmesh_api.inference_pipeline import (
    enqueue_circuit_opened_webhook,
    evaluate_and_record_guardrails,
    lookup_cached_response,
    resolve_guardrail_policy_for_auth,
)
from modelmesh_api.middleware import (
    INFERENCE_REQUESTS_TOTAL,
    INFERENCE_TOKENS_TOTAL,
    PROVIDER_FAILOVERS_TOTAL,
)
from modelmesh_api.orm import Organization, Provider
from modelmesh_api.providers import (
    AdapterError,
    NormalizedChatChunk,
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedEmbeddingRequest,
    NormalizedMessage,
    NormalizedResponsesRequest,
    NormalizedUsage,
    ResolvedProvider,
    get_adapter,
)
from modelmesh_api.resilience import (
    CircuitBreakerStore,
    CircuitSnapshot,
    LatencyTracker,
    RateLimitResult,
    RedisRateLimiter,
)
from modelmesh_api.routing import (
    RankedCandidate,
    RoutingStrategy,
    filter_by_endpoint_capability,
    rank_candidates,
)
from modelmesh_api.security import SecretCipher

logger = structlog.get_logger(__name__)


class ChatMessageInput(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = Field(min_length=1)


class StreamOptions(BaseModel):
    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    model: str = Field(min_length=1, max_length=128)
    messages: list[ChatMessageInput] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1, le=128000)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    stop: list[str] | str | None = None
    stream: bool = False
    stream_options: StreamOptions | None = None
    user: str | None = None


def estimate_tokens_from_messages(messages: list[ChatMessageInput]) -> int:
    total_chars = sum(len(m.content) for m in messages)
    return max(1, total_chars // 4)


def _current_ids(request_id_fallback: str | None = None) -> tuple[str, str | None]:
    ctx_id = get_contextvars().get("request_id")
    req_id = str(ctx_id) if ctx_id else (request_id_fallback or uuid.uuid4().hex)
    span_ctx = trace.get_current_span().get_span_context()
    trace_id = format(span_ctx.trace_id, "032x") if span_ctx.is_valid else None
    return req_id, trace_id


def _normalize_stop(stop: list[str] | str | None) -> list[str] | None:
    if stop is None:
        return None
    return [stop] if isinstance(stop, str) else stop


def _resolve_provider(
    provider: Provider,
    settings: Settings,
) -> ResolvedProvider:
    api_key: str | None = None
    if provider.encrypted_api_key:
        api_key = SecretCipher(settings.encryption_key).decrypt(provider.encrypted_api_key)
    return ResolvedProvider(
        provider_id=provider.id,
        name=provider.name,
        provider_type=cast(Literal["openai", "anthropic", "ollama"], provider.provider_type),
        base_url=provider.base_url,
        api_key=api_key,
        config_json=provider.config_json,
        timeout_seconds=settings.provider_timeout_seconds,
    )


def _format_openai_response(
    *,
    response: NormalizedChatResponse,
    requested_model: str,
) -> dict[str, Any]:
    return {
        "id": response.id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": requested_model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": response.content},
                "finish_reason": response.finish_reason,
            }
        ],
        "usage": response.usage.model_dump(),
    }


def _format_sse_chunk(
    *,
    chunk: NormalizedChatChunk,
    requested_model: str,
    created: int,
) -> str:
    delta: dict[str, Any] = {}
    if chunk.delta_role is not None:
        delta["role"] = chunk.delta_role
    if chunk.delta_content:
        delta["content"] = chunk.delta_content

    payload: dict[str, Any] = {
        "id": chunk.id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": requested_model,
        "choices": [
            {
                "index": 0,
                "delta": delta,
                "finish_reason": chunk.finish_reason,
            }
        ],
    }
    return f"data: {json.dumps(payload)}\n\n"


def _format_sse_usage_chunk(
    *,
    chunk_id: str,
    requested_model: str,
    created: int,
    usage: NormalizedUsage,
) -> str:
    payload = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": requested_model,
        "choices": [],
        "usage": usage.model_dump(),
    }
    return f"data: {json.dumps(payload)}\n\n"


async def execute_chat_completion(
    *,
    payload: ChatCompletionRequest,
    auth: AuthContext,
    session: AsyncSession,
    db: DatabaseManager,
    settings: Settings,
    rate_limiter: RedisRateLimiter,
    circuit_breakers: CircuitBreakerStore,
    latency_tracker: LatencyTracker,
    http_client: httpx.AsyncClient,
    event_publisher: EventPublisher,
    inference_cache: InferenceCache | None = None,
    cache_header: str | None = None,
    strategy_override: str | None = None,
    request_id_header: str | None = None,
) -> Response:
    """Run guardrails, rate limit, cache, budget check, routing, inference, and settlement."""
    assert auth.organization_id is not None and auth.api_key_id is not None
    org_id = auth.organization_id
    api_key_id = auth.api_key_id
    req_id, trace_id = _current_ids(request_id_header)
    started_at = time.perf_counter()

    org = await session.get(Organization, org_id)
    if org is None:
        raise NotFoundError("Organization not found.")

    # Resolve routing policy & candidate routes
    policy = await repo.resolve_effective_routing_policy(
        session, org_id, auth.team_id, payload.model
    )
    strategy: RoutingStrategy = "balanced"
    if strategy_override in ("cost", "latency", "balanced", "priority"):
        strategy = cast(RoutingStrategy, strategy_override)
    elif policy is not None:
        strategy = cast(RoutingStrategy, policy.strategy)

    fallback_enabled = policy.fallback_enabled if policy is not None else True
    max_failovers = policy.max_failover_attempts if policy is not None else 2
    weights_json = policy.weights_json if policy is not None else None
    policy_cache_enabled = policy.cache_enabled if policy is not None else False
    cache_ttl_seconds = (
        policy.cache_ttl_seconds if policy is not None else settings.cache_default_ttl_seconds
    )

    guardrail_policy = await resolve_guardrail_policy_for_auth(session, auth)
    guardrail_res = await evaluate_and_record_guardrails(
        session=session,
        event_publisher=event_publisher,
        settings=settings,
        auth=auth,
        request_id=req_id,
        trace_id=trace_id,
        requested_model=payload.model,
        routing_strategy=strategy,
        endpoint_type="chat_completions",
        is_streaming=payload.stream,
        direction="input",
        texts=[m.content for m in payload.messages],
        policy=guardrail_policy,
        latency_ms=int((time.perf_counter() - started_at) * 1000),
    )
    effective_messages = [
        NormalizedMessage(role=m.role, content=txt)
        for m, txt in zip(payload.messages, guardrail_res.texts, strict=True)
    ]

    items = await repo.list_enabled_models_with_providers(session, org_id, payload.model)
    if not items:
        raise NotFoundError(
            f"Model '{payload.model}' is not configured for this organization.",
            code="model_not_found",
        )
    compatible_items = filter_by_endpoint_capability(items, "chat")
    if not compatible_items:
        raise BadRequestError(
            f"No configured provider for model '{payload.model}' supports chat completions.",
            code="model_capability_unsupported",
            param="model",
        )

    # Effective RPM / TPM from API key row (if overridden) or org defaults
    from modelmesh_api.orm import ApiKey

    key_row = await session.get(ApiKey, api_key_id)
    rpm_limit = (key_row.rate_limit_rpm if key_row else None) or org.default_rpm
    tpm_limit = (key_row.rate_limit_tpm if key_row else None) or org.default_tpm

    est_input_tokens = max(1, sum(len(m.content) for m in effective_messages) // 4)

    try:
        rl_result: RateLimitResult = await rate_limiter.check_and_consume(
            organization_id=org_id,
            api_key_id=api_key_id,
            rpm_limit=rpm_limit,
            tpm_limit=tpm_limit,
            estimated_tokens=est_input_tokens,
        )
    except ModelMeshError:
        raise

    if not rl_result.allowed:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="chat_completions",
            guardrail_action=guardrail_res.action,
            is_streaming=payload.stream,
            status="rate_limited",
            http_status=429,
            latency_ms=elapsed_ms,
            error_code="rate_limit_exceeded",
        )
        raise RateLimitExceededError(
            "Rate limit exceeded for API key.",
            code="rate_limit_exceeded",
            retry_after_seconds=rl_result.retry_after_seconds,
            headers={
                "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
                "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
            },
        )

    cache_key = build_cache_key(
        organization_id=org_id,
        endpoint_type="chat_completions",
        public_model=payload.model,
        canonical_payload={
            "messages": [{"role": m.role, "content": m.content} for m in effective_messages],
            "temperature": payload.temperature,
            "max_tokens": payload.max_tokens,
            "top_p": payload.top_p,
            "stop": _normalize_stop(payload.stop),
        },
    )
    cached_body, should_write_cache, cache_status = await lookup_cached_response(
        cache=inference_cache,
        settings=settings,
        policy_cache_enabled=policy_cache_enabled,
        cache_header=cache_header,
        stream=payload.stream,
        temperature=payload.temperature,
        cache_key=cache_key,
        endpoint_type="chat_completions",
    )
    if cached_body is not None:
        return await _serve_cache_hit(
            cached_body=cached_body,
            session=session,
            event_publisher=event_publisher,
            req_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="chat_completions",
            guardrail_action=guardrail_res.action,
            rl_result=rl_result,
            started_at=started_at,
        )

    # Rank candidates using live Redis circuit breaker states & EWMA latencies
    unique_provider_ids = list({p.id for _, p in compatible_items})
    circuits: dict[UUID, CircuitSnapshot] = {}
    for pid in unique_provider_ids:
        circuits[pid] = await circuit_breakers.get_state(org_id, pid)

    latencies = await latency_tracker.get_latencies(org_id, [m.id for m, _ in compatible_items])
    ranked = rank_candidates(
        compatible_items,
        strategy=strategy,
        circuit_snapshots=circuits,
        latencies_ms=latencies,
        weights_json=weights_json,
    )
    if not ranked:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="chat_completions",
            guardrail_action=guardrail_res.action,
            is_streaming=payload.stream,
            status="failed",
            http_status=503,
            latency_ms=elapsed_ms,
            error_code="no_healthy_providers",
        )
        raise ServiceUnavailableError(
            "All upstream providers for this model currently have open circuit breakers.",
            code="no_healthy_providers",
        )

    # Budget pre-check & concurrency-safe reservation based on worst-case ranked candidate
    est_output_reserve = min(payload.max_tokens or 256, 4096)
    max_estimated_cost = max(
        compute_cost_usd(
            prompt_tokens=est_input_tokens,
            completion_tokens=est_output_reserve,
            input_cost_per_1m_usd=cand.model.input_cost_per_1m_usd,
            output_cost_per_1m_usd=cand.model.output_cost_per_1m_usd,
        )
        for cand in ranked
    )

    try:
        reservation = await reserve_budget(
            session,
            organization_id=org_id,
            team_id=auth.team_id,
            estimated_cost_usd=max_estimated_cost,
        )
    except RateLimitExceededError as exc:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="chat_completions",
            guardrail_action=guardrail_res.action,
            is_streaming=payload.stream,
            status="budget_exceeded",
            http_status=429,
            latency_ms=elapsed_ms,
            error_code="budget_exceeded",
        )
        raise exc

    max_attempts = 1 + (max_failovers if fallback_enabled else 0)
    candidates_to_try = ranked[:max_attempts]

    include_usage = bool(payload.stream_options and payload.stream_options.include_usage)

    if not payload.stream:
        return await _execute_non_streaming(
            payload=payload,
            base_messages=effective_messages,
            candidates=candidates_to_try,
            settings=settings,
            http_client=http_client,
            session=session,
            auth=auth,
            rate_limiter=rate_limiter,
            circuit_breakers=circuit_breakers,
            latency_tracker=latency_tracker,
            event_publisher=event_publisher,
            inference_cache=inference_cache,
            cache_key=cache_key,
            should_write_cache=should_write_cache,
            cache_ttl_seconds=cache_ttl_seconds,
            cache_status=cache_status,
            guardrail_policy=guardrail_policy,
            input_guardrail_action=guardrail_res.action,
            reservation=reservation,
            req_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            strategy=strategy,
            est_input_tokens=est_input_tokens,
            rl_result=rl_result,
            started_at=started_at,
        )

    return await _execute_streaming(
        payload=payload,
        base_messages=effective_messages,
        include_usage=include_usage,
        candidates=candidates_to_try,
        settings=settings,
        http_client=http_client,
        db=db,
        session=session,
        rate_limiter=rate_limiter,
        circuit_breakers=circuit_breakers,
        latency_tracker=latency_tracker,
        event_publisher=event_publisher,
        input_guardrail_action=guardrail_res.action,
        reservation=reservation,
        req_id=req_id,
        trace_id=trace_id,
        org_id=org_id,
        team_id=auth.team_id,
        api_key_id=api_key_id,
        strategy=strategy,
        est_input_tokens=est_input_tokens,
        rl_result=rl_result,
        started_at=started_at,
    )


async def _record_rejected_attempt(
    *,
    session: AsyncSession,
    event_publisher: EventPublisher,
    request_id: str,
    trace_id: str | None,
    org_id: UUID,
    team_id: UUID | None,
    api_key_id: UUID,
    requested_model: str,
    strategy: str,
    is_streaming: bool,
    status: str,
    http_status: int,
    latency_ms: int,
    error_code: str,
    endpoint_type: str = "chat_completions",
    guardrail_action: str = "none",
) -> None:
    await settle_usage(
        session,
        UsageSettlementRequest(
            request_id=request_id,
            trace_id=trace_id,
            organization_id=org_id,
            team_id=team_id,
            api_key_id=api_key_id,
            provider_id=None,
            model_id=None,
            requested_model=requested_model,
            upstream_model=None,
            routing_strategy=strategy,
            endpoint_type=endpoint_type,
            is_streaming=is_streaming,
            cache_hit=False,
            guardrail_action=guardrail_action,
            status=status,
            http_status=http_status,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            cost_usd=Decimal("0"),
            usage_estimated=False,
            latency_ms=latency_ms,
            ttft_ms=None,
            failover_attempts=0,
            error_code=error_code,
            reserved_budget_ids=(),
            reserved_usd=Decimal("0"),
        ),
    )
    INFERENCE_REQUESTS_TOTAL.labels(
        provider_type="none",
        routing_strategy=strategy,
        status=status,
        streaming=str(is_streaming).lower(),
    ).inc()
    await event_publisher.publish_inference_request(
        request_id=request_id,
        trace_id=trace_id,
        organization_id=org_id,
        team_id=team_id,
        api_key_id=api_key_id,
        provider_id=None,
        model_id=None,
        requested_model=requested_model,
        upstream_model=None,
        routing_strategy=strategy,
        endpoint_type=endpoint_type,
        is_streaming=is_streaming,
        cache_hit=False,
        guardrail_action=guardrail_action,
        status=status,
        http_status=http_status,
        latency_ms=latency_ms,
        ttft_ms=None,
        failover_attempts=0,
        error_code=error_code,
    )


async def _serve_cache_hit(
    *,
    cached_body: dict[str, Any],
    session: AsyncSession,
    event_publisher: EventPublisher,
    req_id: str,
    trace_id: str | None,
    org_id: UUID,
    team_id: UUID | None,
    api_key_id: UUID,
    requested_model: str,
    strategy: str,
    endpoint_type: Literal["chat_completions", "embeddings", "responses"],
    guardrail_action: str,
    rl_result: RateLimitResult,
    started_at: float,
) -> JSONResponse:
    usage_raw = cached_body.get("usage") or {}
    pt = int(usage_raw.get("prompt_tokens", usage_raw.get("input_tokens", 0)))
    ct = int(usage_raw.get("completion_tokens", usage_raw.get("output_tokens", 0)))
    tt = int(usage_raw.get("total_tokens", pt + ct))
    elapsed_ms = int((time.perf_counter() - started_at) * 1000)

    await settle_usage(
        session,
        UsageSettlementRequest(
            request_id=req_id,
            trace_id=trace_id,
            organization_id=org_id,
            team_id=team_id,
            api_key_id=api_key_id,
            provider_id=None,
            model_id=None,
            requested_model=requested_model,
            upstream_model=None,
            routing_strategy=strategy,
            endpoint_type=endpoint_type,
            is_streaming=False,
            cache_hit=True,
            guardrail_action=guardrail_action,
            status="succeeded",
            http_status=200,
            prompt_tokens=pt,
            completion_tokens=ct,
            total_tokens=tt,
            cost_usd=Decimal("0"),
            usage_estimated=False,
            latency_ms=elapsed_ms,
            ttft_ms=None,
            failover_attempts=0,
            error_code=None,
            reserved_budget_ids=(),
            reserved_usd=Decimal("0"),
        ),
    )
    INFERENCE_REQUESTS_TOTAL.labels(
        provider_type="cache",
        routing_strategy=strategy,
        status="succeeded",
        streaming="false",
    ).inc()
    await event_publisher.publish_inference_request(
        request_id=req_id,
        trace_id=trace_id,
        organization_id=org_id,
        team_id=team_id,
        api_key_id=api_key_id,
        provider_id=None,
        model_id=None,
        requested_model=requested_model,
        upstream_model=None,
        routing_strategy=strategy,
        endpoint_type=endpoint_type,
        is_streaming=False,
        cache_hit=True,
        guardrail_action=guardrail_action,
        status="succeeded",
        http_status=200,
        latency_ms=elapsed_ms,
        ttft_ms=None,
        failover_attempts=0,
        error_code=None,
    )
    await event_publisher.publish_usage_recorded(
        request_id=req_id,
        trace_id=trace_id,
        organization_id=org_id,
        team_id=team_id,
        api_key_id=api_key_id,
        provider_id=None,
        model_id=None,
        requested_model=requested_model,
        upstream_model=None,
        endpoint_type=endpoint_type,
        cache_hit=True,
        prompt_tokens=pt,
        completion_tokens=ct,
        total_tokens=tt,
        cost_usd=Decimal("0"),
        usage_estimated=False,
    )
    return JSONResponse(
        status_code=200,
        headers={
            "X-ModelMesh-Request-ID": req_id,
            "X-ModelMesh-Provider": "cache",
            "X-ModelMesh-Cache-Status": "HIT",
            "X-ModelMesh-Guardrail-Action": guardrail_action,
            "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
            "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
        },
        content=cached_body,
    )


async def _execute_non_streaming(
    *,
    payload: ChatCompletionRequest,
    base_messages: list[NormalizedMessage],
    candidates: list[RankedCandidate],
    settings: Settings,
    http_client: httpx.AsyncClient,
    session: AsyncSession,
    auth: AuthContext,
    rate_limiter: RedisRateLimiter,
    circuit_breakers: CircuitBreakerStore,
    latency_tracker: LatencyTracker,
    event_publisher: EventPublisher,
    inference_cache: InferenceCache | None,
    cache_key: str,
    should_write_cache: bool,
    cache_ttl_seconds: int,
    cache_status: str,
    guardrail_policy: Any,
    input_guardrail_action: str,
    reservation: BudgetReservation,
    req_id: str,
    trace_id: str | None,
    org_id: UUID,
    team_id: UUID | None,
    api_key_id: UUID,
    strategy: str,
    est_input_tokens: int,
    rl_result: RateLimitResult,
    started_at: float,
) -> JSONResponse:
    last_error: AdapterError | None = None
    failover_attempts = 0
    final_guardrail_action = input_guardrail_action

    for idx, cand in enumerate(candidates):
        if cand.circuit_state == "HALF_OPEN":
            acquired = await circuit_breakers.try_acquire_probe(org_id, cand.provider.id)
            if not acquired:
                continue

        resolved = _resolve_provider(cand.provider, settings)
        adapter = get_adapter(resolved.provider_type, http_client)
        norm_req = NormalizedChatRequest(
            model=cand.model.upstream_model,
            messages=base_messages,
            temperature=payload.temperature,
            max_tokens=payload.max_tokens,
            top_p=payload.top_p,
            stop=_normalize_stop(payload.stop),
            stream=False,
        )

        call_start = time.perf_counter()
        try:
            resp = await adapter.chat_completion(norm_req, resolved)
            call_ms = (time.perf_counter() - call_start) * 1000.0
            total_ms = int((time.perf_counter() - started_at) * 1000)

            await circuit_breakers.record_success(org_id, cand.provider.id)
            await latency_tracker.record_latency(org_id, cand.model.id, call_ms)

            if guardrail_policy is not None and guardrail_policy.apply_to_output:
                out_guard = await evaluate_and_record_guardrails(
                    session=session,
                    event_publisher=event_publisher,
                    settings=settings,
                    auth=auth,
                    request_id=req_id,
                    trace_id=trace_id,
                    requested_model=payload.model,
                    routing_strategy=strategy,
                    endpoint_type="chat_completions",
                    is_streaming=False,
                    direction="output",
                    texts=[resp.content],
                    policy=guardrail_policy,
                    latency_ms=total_ms,
                    reserved_budget_ids=reservation.budget_ids,
                    reserved_usd=reservation.reserved_usd,
                )
                if out_guard.action != "none":
                    final_guardrail_action = out_guard.action
                resp = resp.model_copy(update={"content": out_guard.texts[0]})

            token_delta = resp.usage.total_tokens - est_input_tokens
            if token_delta > 0:
                await rate_limiter.reconcile_tokens(
                    organization_id=org_id,
                    api_key_id=api_key_id,
                    token_delta=token_delta,
                )

            cost = compute_cost_usd(
                prompt_tokens=resp.usage.prompt_tokens,
                completion_tokens=resp.usage.completion_tokens,
                input_cost_per_1m_usd=cand.model.input_cost_per_1m_usd,
                output_cost_per_1m_usd=cand.model.output_cost_per_1m_usd,
            )

            await settle_usage(
                session,
                UsageSettlementRequest(
                    request_id=req_id,
                    trace_id=trace_id,
                    organization_id=org_id,
                    team_id=team_id,
                    api_key_id=api_key_id,
                    provider_id=cand.provider.id,
                    model_id=cand.model.id,
                    requested_model=payload.model,
                    upstream_model=cand.model.upstream_model,
                    routing_strategy=strategy,
                    endpoint_type="chat_completions",
                    is_streaming=False,
                    cache_hit=False,
                    guardrail_action=final_guardrail_action,
                    status="succeeded",
                    http_status=200,
                    prompt_tokens=resp.usage.prompt_tokens,
                    completion_tokens=resp.usage.completion_tokens,
                    total_tokens=resp.usage.total_tokens,
                    cost_usd=cost,
                    usage_estimated=False,
                    latency_ms=total_ms,
                    ttft_ms=None,
                    failover_attempts=failover_attempts,
                    error_code=None,
                    reserved_budget_ids=reservation.budget_ids,
                    reserved_usd=reservation.reserved_usd,
                    webhook_max_attempts=settings.webhook_max_attempts,
                ),
            )
            _emit_success_metrics_and_events(
                provider_type=resolved.provider_type,
                strategy=strategy,
                streaming=False,
                prompt_tokens=resp.usage.prompt_tokens,
                completion_tokens=resp.usage.completion_tokens,
            )
            await event_publisher.publish_inference_request(
                request_id=req_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=team_id,
                api_key_id=api_key_id,
                provider_id=cand.provider.id,
                model_id=cand.model.id,
                requested_model=payload.model,
                upstream_model=cand.model.upstream_model,
                routing_strategy=strategy,
                endpoint_type="chat_completions",
                is_streaming=False,
                cache_hit=False,
                guardrail_action=final_guardrail_action,
                status="succeeded",
                http_status=200,
                latency_ms=total_ms,
                ttft_ms=None,
                failover_attempts=failover_attempts,
                error_code=None,
            )
            await event_publisher.publish_usage_recorded(
                request_id=req_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=team_id,
                api_key_id=api_key_id,
                provider_id=cand.provider.id,
                model_id=cand.model.id,
                requested_model=payload.model,
                upstream_model=cand.model.upstream_model,
                endpoint_type="chat_completions",
                cache_hit=False,
                prompt_tokens=resp.usage.prompt_tokens,
                completion_tokens=resp.usage.completion_tokens,
                total_tokens=resp.usage.total_tokens,
                cost_usd=cost,
                usage_estimated=False,
            )

            body = _format_openai_response(
                response=resp,
                requested_model=payload.model,
            )
            if should_write_cache and inference_cache is not None:
                await inference_cache.set_json(
                    cache_key,
                    body,
                    ttl_seconds=cache_ttl_seconds,
                    endpoint_type="chat_completions",
                )

            return JSONResponse(
                status_code=200,
                headers={
                    "X-ModelMesh-Request-ID": req_id,
                    "X-ModelMesh-Provider": cand.provider.name,
                    "X-ModelMesh-Cache-Status": cache_status,
                    "X-ModelMesh-Guardrail-Action": final_guardrail_action,
                    "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
                    "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
                },
                content=body,
            )
        except AdapterError as exc:
            last_error = exc
            if exc.trips_circuit:
                snap = await circuit_breakers.record_failure(org_id, cand.provider.id)
                if cand.circuit_state != "OPEN" and snap.state == "OPEN":
                    await enqueue_circuit_opened_webhook(
                        session=session,
                        settings=settings,
                        organization_id=org_id,
                        provider_id=cand.provider.id,
                        provider_name=cand.provider.name,
                        provider_type=resolved.provider_type,
                        request_id=req_id,
                    )
            if not exc.retryable or idx == len(candidates) - 1:
                break
            failover_attempts += 1
            PROVIDER_FAILOVERS_TOTAL.labels(provider_type=resolved.provider_type).inc()

    # Release reservation and settle failure
    total_ms = int((time.perf_counter() - started_at) * 1000)
    err = last_error or AdapterError(
        "No available upstream provider succeeded.",
        status_code=503,
        code="no_healthy_providers",
        retryable=False,
        trips_circuit=False,
    )
    await settle_usage(
        session,
        UsageSettlementRequest(
            request_id=req_id,
            trace_id=trace_id,
            organization_id=org_id,
            team_id=team_id,
            api_key_id=api_key_id,
            provider_id=candidates[-1].provider.id if candidates else None,
            model_id=candidates[-1].model.id if candidates else None,
            requested_model=payload.model,
            upstream_model=candidates[-1].model.upstream_model if candidates else None,
            routing_strategy=strategy,
            endpoint_type="chat_completions",
            is_streaming=False,
            cache_hit=False,
            guardrail_action=final_guardrail_action,
            status="failed",
            http_status=err.status_code,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            cost_usd=Decimal("0"),
            usage_estimated=False,
            latency_ms=total_ms,
            ttft_ms=None,
            failover_attempts=failover_attempts,
            error_code=err.code,
            reserved_budget_ids=reservation.budget_ids,
            reserved_usd=reservation.reserved_usd,
            webhook_max_attempts=settings.webhook_max_attempts,
        ),
    )
    INFERENCE_REQUESTS_TOTAL.labels(
        provider_type=candidates[-1].provider.provider_type if candidates else "none",
        routing_strategy=strategy,
        status="failed",
        streaming="false",
    ).inc()
    await event_publisher.publish_inference_request(
        request_id=req_id,
        trace_id=trace_id,
        organization_id=org_id,
        team_id=team_id,
        api_key_id=api_key_id,
        provider_id=candidates[-1].provider.id if candidates else None,
        model_id=candidates[-1].model.id if candidates else None,
        requested_model=payload.model,
        upstream_model=candidates[-1].model.upstream_model if candidates else None,
        routing_strategy=strategy,
        endpoint_type="chat_completions",
        is_streaming=False,
        cache_hit=False,
        guardrail_action=final_guardrail_action,
        status="failed",
        http_status=err.status_code,
        latency_ms=total_ms,
        ttft_ms=None,
        failover_attempts=failover_attempts,
        error_code=err.code,
    )
    if err.status_code == 400:
        raise BadRequestError(err.message, code=err.code)
    if err.status_code == 404:
        raise NotFoundError(err.message, code=err.code)
    raise UpstreamProviderError(err.message, status_code=err.status_code, code=err.code)


async def _execute_streaming(
    *,
    payload: ChatCompletionRequest,
    base_messages: list[NormalizedMessage],
    include_usage: bool,
    candidates: list[RankedCandidate],
    settings: Settings,
    http_client: httpx.AsyncClient,
    db: DatabaseManager,
    session: AsyncSession,
    rate_limiter: RedisRateLimiter,
    circuit_breakers: CircuitBreakerStore,
    latency_tracker: LatencyTracker,
    event_publisher: EventPublisher,
    input_guardrail_action: str,
    reservation: BudgetReservation,
    req_id: str,
    trace_id: str | None,
    org_id: UUID,
    team_id: UUID | None,
    api_key_id: UUID,
    strategy: str,
    est_input_tokens: int,
    rl_result: RateLimitResult,
    started_at: float,
) -> StreamingResponse:
    """Open upstream stream and await the first chunk BEFORE committing HTTP 200 SSE."""
    selected_cand: RankedCandidate | None = None
    selected_stream: AsyncIterator[NormalizedChatChunk] | None = None
    first_chunk: NormalizedChatChunk | None = None
    last_error: AdapterError | None = None
    failover_attempts = 0

    for idx, cand in enumerate(candidates):
        if cand.circuit_state == "HALF_OPEN":
            acquired = await circuit_breakers.try_acquire_probe(org_id, cand.provider.id)
            if not acquired:
                continue

        resolved = _resolve_provider(cand.provider, settings)
        adapter = get_adapter(resolved.provider_type, http_client)
        norm_req = NormalizedChatRequest(
            model=cand.model.upstream_model,
            messages=base_messages,
            temperature=payload.temperature,
            max_tokens=payload.max_tokens,
            top_p=payload.top_p,
            stop=_normalize_stop(payload.stop),
            stream=True,
            include_usage=include_usage,
        )
        stream_iter = adapter.stream_chat_completion(norm_req, resolved)
        try:
            first_chunk = await anext(stream_iter)
            selected_cand = cand
            selected_stream = stream_iter
            break
        except StopAsyncIteration:
            selected_cand = cand
            selected_stream = stream_iter
            first_chunk = NormalizedChatChunk(
                id=f"chatcmpl-{uuid.uuid4().hex[:12]}",
                model=cand.model.upstream_model,
                delta_role="assistant",
                finish_reason="stop",
            )
            break
        except AdapterError as exc:
            last_error = exc
            aclose = getattr(stream_iter, "aclose", None)
            if callable(aclose):
                await aclose()
            if exc.trips_circuit:
                snap = await circuit_breakers.record_failure(org_id, cand.provider.id)
                if cand.circuit_state != "OPEN" and snap.state == "OPEN":
                    await enqueue_circuit_opened_webhook(
                        session=session,
                        settings=settings,
                        organization_id=org_id,
                        provider_id=cand.provider.id,
                        provider_name=cand.provider.name,
                        provider_type=resolved.provider_type,
                        request_id=req_id,
                    )
            if not exc.retryable or idx == len(candidates) - 1:
                break
            failover_attempts += 1
            PROVIDER_FAILOVERS_TOTAL.labels(provider_type=resolved.provider_type).inc()

    if selected_cand is None or selected_stream is None or first_chunk is None:
        total_ms = int((time.perf_counter() - started_at) * 1000)
        err = last_error or AdapterError(
            "No available upstream provider succeeded.",
            status_code=503,
            code="no_healthy_providers",
            retryable=False,
            trips_circuit=False,
        )
        await settle_usage(
            session,
            UsageSettlementRequest(
                request_id=req_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=team_id,
                api_key_id=api_key_id,
                provider_id=candidates[-1].provider.id if candidates else None,
                model_id=candidates[-1].model.id if candidates else None,
                requested_model=payload.model,
                upstream_model=candidates[-1].model.upstream_model if candidates else None,
                routing_strategy=strategy,
                is_streaming=True,
                status="failed",
                http_status=err.status_code,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                cost_usd=Decimal("0"),
                usage_estimated=False,
                latency_ms=total_ms,
                ttft_ms=None,
                failover_attempts=failover_attempts,
                error_code=err.code,
                reserved_budget_ids=reservation.budget_ids,
                reserved_usd=reservation.reserved_usd,
            ),
        )
        INFERENCE_REQUESTS_TOTAL.labels(
            provider_type=candidates[-1].provider.provider_type if candidates else "none",
            routing_strategy=strategy,
            status="failed",
            streaming="true",
        ).inc()
        await event_publisher.publish_inference_request(
            request_id=req_id,
            trace_id=trace_id,
            organization_id=org_id,
            team_id=team_id,
            api_key_id=api_key_id,
            provider_id=candidates[-1].provider.id if candidates else None,
            model_id=candidates[-1].model.id if candidates else None,
            requested_model=payload.model,
            upstream_model=candidates[-1].model.upstream_model if candidates else None,
            routing_strategy=strategy,
            is_streaming=True,
            status="failed",
            http_status=err.status_code,
            latency_ms=total_ms,
            ttft_ms=None,
            failover_attempts=failover_attempts,
            error_code=err.code,
        )
        raise UpstreamProviderError(err.message, status_code=err.status_code, code=err.code)

    created_ts = int(time.time())
    ttft_ms = int((time.perf_counter() - started_at) * 1000)

    async def sse_generator() -> AsyncIterator[str]:
        nonlocal selected_cand, selected_stream, first_chunk
        assert selected_cand is not None and selected_stream is not None and first_chunk is not None

        reported_usage: NormalizedUsage | None = first_chunk.usage
        completion_chars = len(first_chunk.delta_content)
        stream_id = first_chunk.id
        status_str = "succeeded"
        http_status_code = 200
        err_code: str | None = None

        try:
            if first_chunk.delta_role or first_chunk.delta_content or first_chunk.finish_reason:
                yield _format_sse_chunk(
                    chunk=first_chunk,
                    requested_model=payload.model,
                    created=created_ts,
                )

            async for chunk in selected_stream:
                stream_id = chunk.id or stream_id
                if chunk.usage is not None:
                    reported_usage = chunk.usage
                completion_chars += len(chunk.delta_content)
                if chunk.delta_role or chunk.delta_content or chunk.finish_reason:
                    yield _format_sse_chunk(
                        chunk=chunk,
                        requested_model=payload.model,
                        created=created_ts,
                    )

            usage_estimated = False
            if reported_usage is not None:
                final_usage = reported_usage
            else:
                usage_estimated = True
                est_completion = max(1, completion_chars // 4) if completion_chars > 0 else 0
                final_usage = NormalizedUsage(
                    prompt_tokens=est_input_tokens,
                    completion_tokens=est_completion,
                    total_tokens=est_input_tokens + est_completion,
                )

            if include_usage:
                yield _format_sse_usage_chunk(
                    chunk_id=stream_id,
                    requested_model=payload.model,
                    created=created_ts,
                    usage=final_usage,
                )
            yield "data: [DONE]\n\n"
        except AdapterError as exc:
            # Mid-stream failure after response bytes started: emit error chunk, never failover
            status_str = "failed"
            http_status_code = exc.status_code
            err_code = exc.code
            if exc.trips_circuit:
                await circuit_breakers.record_failure(org_id, selected_cand.provider.id)
            err_payload = build_error_payload(
                message=exc.message,
                error_type="upstream_error",
                code=exc.code,
                request_id=req_id,
            )
            yield f"data: {json.dumps(err_payload)}\n\n"
            yield "data: [DONE]\n\n"
            usage_estimated = True
            est_completion = max(1, completion_chars // 4) if completion_chars > 0 else 0
            final_usage = NormalizedUsage(
                prompt_tokens=est_input_tokens,
                completion_tokens=est_completion,
                total_tokens=est_input_tokens + est_completion,
            )
        except Exception as exc:
            status_str = "failed"
            http_status_code = 502
            err_code = type(exc).__name__
            usage_estimated = True
            est_completion = max(1, completion_chars // 4) if completion_chars > 0 else 0
            final_usage = NormalizedUsage(
                prompt_tokens=est_input_tokens,
                completion_tokens=est_completion,
                total_tokens=est_input_tokens + est_completion,
            )
        finally:
            aclose = getattr(selected_stream, "aclose", None)
            if callable(aclose):
                with contextlib.suppress(Exception):
                    await aclose()

            total_ms = int((time.perf_counter() - started_at) * 1000)
            if status_str == "succeeded":
                await circuit_breakers.record_success(org_id, selected_cand.provider.id)
                await latency_tracker.record_latency(
                    org_id, selected_cand.model.id, float(total_ms)
                )

            token_delta = final_usage.total_tokens - est_input_tokens
            if token_delta > 0:
                await rate_limiter.reconcile_tokens(
                    organization_id=org_id,
                    api_key_id=api_key_id,
                    token_delta=token_delta,
                )

            cost = compute_cost_usd(
                prompt_tokens=final_usage.prompt_tokens,
                completion_tokens=final_usage.completion_tokens,
                input_cost_per_1m_usd=selected_cand.model.input_cost_per_1m_usd,
                output_cost_per_1m_usd=selected_cand.model.output_cost_per_1m_usd,
            )

            async with db.session_factory() as settle_session:
                await settle_usage(
                    settle_session,
                    UsageSettlementRequest(
                        request_id=req_id,
                        trace_id=trace_id,
                        organization_id=org_id,
                        team_id=team_id,
                        api_key_id=api_key_id,
                        provider_id=selected_cand.provider.id,
                        model_id=selected_cand.model.id,
                        requested_model=payload.model,
                        upstream_model=selected_cand.model.upstream_model,
                        routing_strategy=strategy,
                        is_streaming=True,
                        status=status_str,
                        http_status=http_status_code,
                        prompt_tokens=final_usage.prompt_tokens,
                        completion_tokens=final_usage.completion_tokens,
                        total_tokens=final_usage.total_tokens,
                        cost_usd=cost,
                        usage_estimated=usage_estimated,
                        latency_ms=total_ms,
                        ttft_ms=ttft_ms,
                        failover_attempts=failover_attempts,
                        error_code=err_code,
                        reserved_budget_ids=reservation.budget_ids,
                        reserved_usd=reservation.reserved_usd,
                    ),
                )

            if status_str == "succeeded":
                _emit_success_metrics_and_events(
                    provider_type=selected_cand.provider.provider_type,
                    strategy=strategy,
                    streaming=True,
                    prompt_tokens=final_usage.prompt_tokens,
                    completion_tokens=final_usage.completion_tokens,
                )
            else:
                INFERENCE_REQUESTS_TOTAL.labels(
                    provider_type=selected_cand.provider.provider_type,
                    routing_strategy=strategy,
                    status="failed",
                    streaming="true",
                ).inc()

            await event_publisher.publish_inference_request(
                request_id=req_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=team_id,
                api_key_id=api_key_id,
                provider_id=selected_cand.provider.id,
                model_id=selected_cand.model.id,
                requested_model=payload.model,
                upstream_model=selected_cand.model.upstream_model,
                routing_strategy=strategy,
                is_streaming=True,
                status=status_str,
                http_status=http_status_code,
                latency_ms=total_ms,
                ttft_ms=ttft_ms,
                failover_attempts=failover_attempts,
                error_code=err_code,
            )
            if status_str == "succeeded":
                await event_publisher.publish_usage_recorded(
                    request_id=req_id,
                    trace_id=trace_id,
                    organization_id=org_id,
                    team_id=team_id,
                    api_key_id=api_key_id,
                    provider_id=selected_cand.provider.id,
                    model_id=selected_cand.model.id,
                    requested_model=payload.model,
                    upstream_model=selected_cand.model.upstream_model,
                    prompt_tokens=final_usage.prompt_tokens,
                    completion_tokens=final_usage.completion_tokens,
                    total_tokens=final_usage.total_tokens,
                    cost_usd=cost,
                    usage_estimated=usage_estimated,
                )

    return StreamingResponse(
        sse_generator(),
        status_code=200,
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "X-ModelMesh-Request-ID": req_id,
            "X-ModelMesh-Provider": selected_cand.provider.name,
            "X-ModelMesh-Cache-Status": "BYPASS",
            "X-ModelMesh-Guardrail-Action": input_guardrail_action,
            "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
            "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
        },
    )


class EmbeddingsRequest(BaseModel):
    model: str = Field(min_length=1, max_length=128)
    input: str | list[str]
    encoding_format: Literal["float", "base64"] | None = None
    dimensions: int | None = Field(default=None, ge=1, le=8192)
    user: str | None = None


class ResponsesInputMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = Field(min_length=1)


class ResponsesRequest(BaseModel):
    model: str = Field(min_length=1, max_length=128)
    input: str | list[ResponsesInputMessage]
    instructions: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_output_tokens: int | None = Field(default=None, ge=1, le=128000)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    stream: bool = False
    user: str | None = None


async def execute_embeddings(
    *,
    payload: EmbeddingsRequest,
    auth: AuthContext,
    session: AsyncSession,
    settings: Settings,
    rate_limiter: RedisRateLimiter,
    circuit_breakers: CircuitBreakerStore,
    latency_tracker: LatencyTracker,
    http_client: httpx.AsyncClient,
    event_publisher: EventPublisher,
    inference_cache: InferenceCache | None = None,
    cache_header: str | None = None,
    strategy_override: str | None = None,
    request_id_header: str | None = None,
) -> Response:
    """Execute OpenAI-compatible /v1/embeddings with pre-dispatch capability filtering."""
    assert auth.organization_id is not None and auth.api_key_id is not None
    org_id = auth.organization_id
    team_id = auth.team_id
    api_key_id = auth.api_key_id
    req_id, trace_id = _current_ids(request_id_header)
    started_at = time.perf_counter()

    raw_inputs = [payload.input] if isinstance(payload.input, str) else list(payload.input)
    if not raw_inputs or any(not item for item in raw_inputs):
        raise BadRequestError(
            "Embedding input must be a non-empty string or list of non-empty strings.",
            code="invalid_request",
            param="input",
        )
    if len(raw_inputs) > settings.max_embedding_batch_size:
        raise BadRequestError(
            f"Embedding batch size exceeds limit of {settings.max_embedding_batch_size}.",
            code="batch_size_exceeded",
            param="input",
        )

    org = await session.get(Organization, org_id)
    if org is None:
        raise NotFoundError("Organization not found.")

    policy = await repo.resolve_effective_routing_policy(
        session, org_id, auth.team_id, payload.model
    )
    strategy: RoutingStrategy = "balanced"
    if strategy_override in ("cost", "latency", "balanced", "priority"):
        strategy = cast(RoutingStrategy, strategy_override)
    elif policy is not None:
        strategy = cast(RoutingStrategy, policy.strategy)

    fallback_enabled = policy.fallback_enabled if policy is not None else True
    max_failovers = policy.max_failover_attempts if policy is not None else 2
    weights_json = policy.weights_json if policy is not None else None
    policy_cache_enabled = policy.cache_enabled if policy is not None else False
    cache_ttl_seconds = (
        policy.cache_ttl_seconds if policy is not None else settings.cache_default_ttl_seconds
    )

    guardrail_policy = await resolve_guardrail_policy_for_auth(session, auth)
    guardrail_res = await evaluate_and_record_guardrails(
        session=session,
        event_publisher=event_publisher,
        settings=settings,
        auth=auth,
        request_id=req_id,
        trace_id=trace_id,
        requested_model=payload.model,
        routing_strategy=strategy,
        endpoint_type="embeddings",
        is_streaming=False,
        direction="input",
        texts=raw_inputs,
        policy=guardrail_policy,
        latency_ms=int((time.perf_counter() - started_at) * 1000),
    )
    effective_inputs = guardrail_res.texts

    items = await repo.list_enabled_models_with_providers(session, org_id, payload.model)
    if not items:
        raise NotFoundError(
            f"Model '{payload.model}' is not configured for this organization.",
            code="model_not_found",
        )

    compatible_items = filter_by_endpoint_capability(items, "embeddings")
    if not compatible_items:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="embeddings",
            guardrail_action=guardrail_res.action,
            is_streaming=False,
            status="failed",
            http_status=400,
            latency_ms=elapsed_ms,
            error_code="model_capability_unsupported",
        )
        raise BadRequestError(
            f"Model '{payload.model}' has no enabled OpenAI/Ollama provider supporting embeddings.",
            code="model_capability_unsupported",
            param="model",
        )

    from modelmesh_api.orm import ApiKey

    key_row = await session.get(ApiKey, api_key_id)
    rpm_limit = (key_row.rate_limit_rpm if key_row else None) or org.default_rpm
    tpm_limit = (key_row.rate_limit_tpm if key_row else None) or org.default_tpm
    est_input_tokens = max(1, sum(len(t) for t in effective_inputs) // 4)

    rl_result = await rate_limiter.check_and_consume(
        organization_id=org_id,
        api_key_id=api_key_id,
        rpm_limit=rpm_limit,
        tpm_limit=tpm_limit,
        estimated_tokens=est_input_tokens,
    )
    if not rl_result.allowed:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="embeddings",
            guardrail_action=guardrail_res.action,
            is_streaming=False,
            status="rate_limited",
            http_status=429,
            latency_ms=elapsed_ms,
            error_code="rate_limit_exceeded",
        )
        raise RateLimitExceededError(
            "Rate limit exceeded for API key.",
            code="rate_limit_exceeded",
            retry_after_seconds=rl_result.retry_after_seconds,
            headers={
                "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
                "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
            },
        )

    cache_key = build_cache_key(
        organization_id=org_id,
        endpoint_type="embeddings",
        public_model=payload.model,
        canonical_payload={
            "input": effective_inputs,
            "encoding_format": payload.encoding_format,
            "dimensions": payload.dimensions,
        },
    )
    cached_body, should_write_cache, cache_status = await lookup_cached_response(
        cache=inference_cache,
        settings=settings,
        policy_cache_enabled=policy_cache_enabled,
        cache_header=cache_header,
        stream=False,
        temperature=None,
        cache_key=cache_key,
        endpoint_type="embeddings",
    )
    if cached_body is not None:
        return await _serve_cache_hit(
            cached_body=cached_body,
            session=session,
            event_publisher=event_publisher,
            req_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="embeddings",
            guardrail_action=guardrail_res.action,
            rl_result=rl_result,
            started_at=started_at,
        )

    unique_provider_ids = list({p.id for _, p in compatible_items})
    circuits = {
        pid: await circuit_breakers.get_state(org_id, pid) for pid in unique_provider_ids
    }
    latencies = await latency_tracker.get_latencies(org_id, [m.id for m, _ in compatible_items])
    ranked = rank_candidates(
        compatible_items,
        strategy=strategy,
        circuit_snapshots=circuits,
        latencies_ms=latencies,
        weights_json=weights_json,
    )
    if not ranked:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="embeddings",
            guardrail_action=guardrail_res.action,
            is_streaming=False,
            status="failed",
            http_status=503,
            latency_ms=elapsed_ms,
            error_code="no_healthy_providers",
        )
        raise ServiceUnavailableError(
            "All upstream providers for this model currently have open circuit breakers.",
            code="no_healthy_providers",
        )

    max_estimated_cost = max(
        compute_cost_usd(
            prompt_tokens=est_input_tokens,
            completion_tokens=0,
            input_cost_per_1m_usd=cand.model.input_cost_per_1m_usd,
            output_cost_per_1m_usd=Decimal("0"),
        )
        for cand in ranked
    )
    try:
        reservation = await reserve_budget(
            session,
            organization_id=org_id,
            team_id=auth.team_id,
            estimated_cost_usd=max_estimated_cost,
        )
    except RateLimitExceededError as exc:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="embeddings",
            guardrail_action=guardrail_res.action,
            is_streaming=False,
            status="budget_exceeded",
            http_status=429,
            latency_ms=elapsed_ms,
            error_code="budget_exceeded",
        )
        raise exc

    max_attempts = 1 + (max_failovers if fallback_enabled else 0)
    candidates = ranked[:max_attempts]
    last_error: AdapterError | None = None
    failover_attempts = 0

    for idx, cand in enumerate(candidates):
        if cand.circuit_state == "HALF_OPEN" and not await circuit_breakers.try_acquire_probe(
            org_id, cand.provider.id
        ):
            continue

        resolved = _resolve_provider(cand.provider, settings)
        adapter = get_adapter(resolved.provider_type, http_client)
        emb_req = NormalizedEmbeddingRequest(
            model=cand.model.upstream_model,
            inputs=effective_inputs,
            encoding_format=payload.encoding_format,
            dimensions=payload.dimensions,
        )
        call_start = time.perf_counter()
        try:
            resp = await adapter.create_embeddings(emb_req, resolved)
            call_ms = (time.perf_counter() - call_start) * 1000.0
            total_ms = int((time.perf_counter() - started_at) * 1000)
            await circuit_breakers.record_success(org_id, cand.provider.id)
            await latency_tracker.record_latency(org_id, cand.model.id, call_ms)

            token_delta = resp.total_tokens - est_input_tokens
            if token_delta > 0:
                await rate_limiter.reconcile_tokens(
                    organization_id=org_id,
                    api_key_id=api_key_id,
                    token_delta=token_delta,
                )

            cost = compute_cost_usd(
                prompt_tokens=resp.prompt_tokens,
                completion_tokens=0,
                input_cost_per_1m_usd=cand.model.input_cost_per_1m_usd,
                output_cost_per_1m_usd=Decimal("0"),
            )
            await settle_usage(
                session,
                UsageSettlementRequest(
                    request_id=req_id,
                    trace_id=trace_id,
                    organization_id=org_id,
                    team_id=team_id,
                    api_key_id=api_key_id,
                    provider_id=cand.provider.id,
                    model_id=cand.model.id,
                    requested_model=payload.model,
                    upstream_model=cand.model.upstream_model,
                    routing_strategy=strategy,
                    endpoint_type="embeddings",
                    is_streaming=False,
                    cache_hit=False,
                    guardrail_action=guardrail_res.action,
                    status="succeeded",
                    http_status=200,
                    prompt_tokens=resp.prompt_tokens,
                    completion_tokens=0,
                    total_tokens=resp.total_tokens,
                    cost_usd=cost,
                    usage_estimated=resp.usage_estimated,
                    latency_ms=total_ms,
                    ttft_ms=None,
                    failover_attempts=failover_attempts,
                    error_code=None,
                    reserved_budget_ids=reservation.budget_ids,
                    reserved_usd=reservation.reserved_usd,
                    webhook_max_attempts=settings.webhook_max_attempts,
                ),
            )
            _emit_success_metrics_and_events(
                provider_type=resolved.provider_type,
                strategy=strategy,
                streaming=False,
                prompt_tokens=resp.prompt_tokens,
                completion_tokens=0,
            )
            await event_publisher.publish_inference_request(
                request_id=req_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=team_id,
                api_key_id=api_key_id,
                provider_id=cand.provider.id,
                model_id=cand.model.id,
                requested_model=payload.model,
                upstream_model=cand.model.upstream_model,
                routing_strategy=strategy,
                endpoint_type="embeddings",
                is_streaming=False,
                cache_hit=False,
                guardrail_action=guardrail_res.action,
                status="succeeded",
                http_status=200,
                latency_ms=total_ms,
                ttft_ms=None,
                failover_attempts=failover_attempts,
                error_code=None,
            )
            await event_publisher.publish_usage_recorded(
                request_id=req_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=team_id,
                api_key_id=api_key_id,
                provider_id=cand.provider.id,
                model_id=cand.model.id,
                requested_model=payload.model,
                upstream_model=cand.model.upstream_model,
                endpoint_type="embeddings",
                cache_hit=False,
                prompt_tokens=resp.prompt_tokens,
                completion_tokens=0,
                total_tokens=resp.total_tokens,
                cost_usd=cost,
                usage_estimated=resp.usage_estimated,
            )

            body: dict[str, Any] = {
                "object": "list",
                "data": [
                    {
                        "object": "embedding",
                        "index": item.index,
                        "embedding": item.embedding,
                    }
                    for item in resp.data
                ],
                "model": payload.model,
                "usage": {
                    "prompt_tokens": resp.prompt_tokens,
                    "total_tokens": resp.total_tokens,
                },
            }
            if should_write_cache and inference_cache is not None:
                await inference_cache.set_json(
                    cache_key,
                    body,
                    ttl_seconds=cache_ttl_seconds,
                    endpoint_type="embeddings",
                )
            return JSONResponse(
                status_code=200,
                headers={
                    "X-ModelMesh-Request-ID": req_id,
                    "X-ModelMesh-Provider": cand.provider.name,
                    "X-ModelMesh-Cache-Status": cache_status,
                    "X-ModelMesh-Guardrail-Action": guardrail_res.action,
                    "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
                    "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
                },
                content=body,
            )
        except AdapterError as exc:
            last_error = exc
            if exc.trips_circuit:
                snap = await circuit_breakers.record_failure(org_id, cand.provider.id)
                if cand.circuit_state != "OPEN" and snap.state == "OPEN":
                    await enqueue_circuit_opened_webhook(
                        session=session,
                        settings=settings,
                        organization_id=org_id,
                        provider_id=cand.provider.id,
                        provider_name=cand.provider.name,
                        provider_type=resolved.provider_type,
                        request_id=req_id,
                    )
            if not exc.retryable or idx == len(candidates) - 1:
                break
            failover_attempts += 1
            PROVIDER_FAILOVERS_TOTAL.labels(provider_type=resolved.provider_type).inc()

    total_ms = int((time.perf_counter() - started_at) * 1000)
    err = last_error or AdapterError(
        "No available upstream provider succeeded.",
        status_code=503,
        code="no_healthy_providers",
        retryable=False,
        trips_circuit=False,
    )
    await settle_usage(
        session,
        UsageSettlementRequest(
            request_id=req_id,
            trace_id=trace_id,
            organization_id=org_id,
            team_id=team_id,
            api_key_id=api_key_id,
            provider_id=candidates[-1].provider.id if candidates else None,
            model_id=candidates[-1].model.id if candidates else None,
            requested_model=payload.model,
            upstream_model=candidates[-1].model.upstream_model if candidates else None,
            routing_strategy=strategy,
            endpoint_type="embeddings",
            is_streaming=False,
            cache_hit=False,
            guardrail_action=guardrail_res.action,
            status="failed",
            http_status=err.status_code,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            cost_usd=Decimal("0"),
            usage_estimated=False,
            latency_ms=total_ms,
            ttft_ms=None,
            failover_attempts=failover_attempts,
            error_code=err.code,
            reserved_budget_ids=reservation.budget_ids,
            reserved_usd=reservation.reserved_usd,
            webhook_max_attempts=settings.webhook_max_attempts,
        ),
    )
    INFERENCE_REQUESTS_TOTAL.labels(
        provider_type=candidates[-1].provider.provider_type if candidates else "none",
        routing_strategy=strategy,
        status="failed",
        streaming="false",
    ).inc()
    if err.status_code == 400:
        raise BadRequestError(err.message, code=err.code)
    if err.status_code == 404:
        raise NotFoundError(err.message, code=err.code)
    raise UpstreamProviderError(err.message, status_code=err.status_code, code=err.code)


def _format_responses_body(
    *, response: NormalizedChatResponse, requested_model: str
) -> dict[str, Any]:
    return {
        "id": response.id if response.id.startswith("resp_") else f"resp_{response.id}",
        "object": "response",
        "created_at": int(time.time()),
        "status": "completed",
        "model": requested_model,
        "output": [
            {
                "id": f"msg_{uuid.uuid4().hex[:12]}",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [
                    {
                        "type": "output_text",
                        "text": response.content,
                    }
                ],
            }
        ],
        "usage": {
            "input_tokens": response.usage.prompt_tokens,
            "output_tokens": response.usage.completion_tokens,
            "total_tokens": response.usage.total_tokens,
        },
    }


async def execute_responses(
    *,
    payload: ResponsesRequest,
    auth: AuthContext,
    session: AsyncSession,
    db: DatabaseManager,
    settings: Settings,
    rate_limiter: RedisRateLimiter,
    circuit_breakers: CircuitBreakerStore,
    latency_tracker: LatencyTracker,
    http_client: httpx.AsyncClient,
    event_publisher: EventPublisher,
    inference_cache: InferenceCache | None = None,
    cache_header: str | None = None,
    strategy_override: str | None = None,
    request_id_header: str | None = None,
) -> Response:
    """Execute OpenAI Responses API (/v1/responses) across OpenAI, Anthropic, and Ollama."""
    assert auth.organization_id is not None and auth.api_key_id is not None
    org_id = auth.organization_id
    team_id = auth.team_id
    api_key_id = auth.api_key_id
    req_id, trace_id = _current_ids(request_id_header)
    started_at = time.perf_counter()

    if isinstance(payload.input, str):
        if not payload.input:
            raise BadRequestError("input must be non-empty.", code="invalid_request", param="input")
        raw_messages = [NormalizedMessage(role="user", content=payload.input)]
    else:
        if not payload.input:
            raise BadRequestError("input must be non-empty.", code="invalid_request", param="input")
        raw_messages = [NormalizedMessage(role=m.role, content=m.content) for m in payload.input]

    org = await session.get(Organization, org_id)
    if org is None:
        raise NotFoundError("Organization not found.")

    policy = await repo.resolve_effective_routing_policy(
        session, org_id, auth.team_id, payload.model
    )
    strategy: RoutingStrategy = "balanced"
    if strategy_override in ("cost", "latency", "balanced", "priority"):
        strategy = cast(RoutingStrategy, strategy_override)
    elif policy is not None:
        strategy = cast(RoutingStrategy, policy.strategy)

    fallback_enabled = policy.fallback_enabled if policy is not None else True
    max_failovers = policy.max_failover_attempts if policy is not None else 2
    weights_json = policy.weights_json if policy is not None else None
    policy_cache_enabled = policy.cache_enabled if policy is not None else False
    cache_ttl_seconds = (
        policy.cache_ttl_seconds if policy is not None else settings.cache_default_ttl_seconds
    )

    guardrail_policy = await resolve_guardrail_policy_for_auth(session, auth)
    texts_to_check = ([payload.instructions] if payload.instructions else []) + [
        m.content for m in raw_messages
    ]
    guardrail_res = await evaluate_and_record_guardrails(
        session=session,
        event_publisher=event_publisher,
        settings=settings,
        auth=auth,
        request_id=req_id,
        trace_id=trace_id,
        requested_model=payload.model,
        routing_strategy=strategy,
        endpoint_type="responses",
        is_streaming=payload.stream,
        direction="input",
        texts=texts_to_check,
        policy=guardrail_policy,
        latency_ms=int((time.perf_counter() - started_at) * 1000),
    )
    idx_offset = 1 if payload.instructions else 0
    effective_instructions = guardrail_res.texts[0] if payload.instructions else None
    effective_messages = [
        NormalizedMessage(role=m.role, content=txt)
        for m, txt in zip(raw_messages, guardrail_res.texts[idx_offset:], strict=True)
    ]

    items = await repo.list_enabled_models_with_providers(session, org_id, payload.model)
    if not items:
        raise NotFoundError(
            f"Model '{payload.model}' is not configured for this organization.",
            code="model_not_found",
        )
    compatible_items = filter_by_endpoint_capability(items, "responses")
    if not compatible_items:
        raise BadRequestError(
            f"No configured provider for model '{payload.model}' supports /v1/responses.",
            code="model_capability_unsupported",
            param="model",
        )

    from modelmesh_api.orm import ApiKey

    key_row = await session.get(ApiKey, api_key_id)
    rpm_limit = (key_row.rate_limit_rpm if key_row else None) or org.default_rpm
    tpm_limit = (key_row.rate_limit_tpm if key_row else None) or org.default_tpm
    est_chars = len(effective_instructions or "") + sum(len(m.content) for m in effective_messages)
    est_input_tokens = max(1, est_chars // 4)

    rl_result = await rate_limiter.check_and_consume(
        organization_id=org_id,
        api_key_id=api_key_id,
        rpm_limit=rpm_limit,
        tpm_limit=tpm_limit,
        estimated_tokens=est_input_tokens,
    )
    if not rl_result.allowed:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="responses",
            guardrail_action=guardrail_res.action,
            is_streaming=payload.stream,
            status="rate_limited",
            http_status=429,
            latency_ms=elapsed_ms,
            error_code="rate_limit_exceeded",
        )
        raise RateLimitExceededError(
            "Rate limit exceeded for API key.",
            code="rate_limit_exceeded",
            retry_after_seconds=rl_result.retry_after_seconds,
            headers={
                "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
                "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
            },
        )

    cache_key = build_cache_key(
        organization_id=org_id,
        endpoint_type="responses",
        public_model=payload.model,
        canonical_payload={
            "messages": [{"role": m.role, "content": m.content} for m in effective_messages],
            "instructions": effective_instructions,
            "temperature": payload.temperature,
            "max_output_tokens": payload.max_output_tokens,
            "top_p": payload.top_p,
        },
    )
    cached_body, should_write_cache, cache_status = await lookup_cached_response(
        cache=inference_cache,
        settings=settings,
        policy_cache_enabled=policy_cache_enabled,
        cache_header=cache_header,
        stream=payload.stream,
        temperature=payload.temperature,
        cache_key=cache_key,
        endpoint_type="responses",
    )
    if cached_body is not None:
        return await _serve_cache_hit(
            cached_body=cached_body,
            session=session,
            event_publisher=event_publisher,
            req_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="responses",
            guardrail_action=guardrail_res.action,
            rl_result=rl_result,
            started_at=started_at,
        )

    unique_provider_ids = list({p.id for _, p in compatible_items})
    circuits = {
        pid: await circuit_breakers.get_state(org_id, pid) for pid in unique_provider_ids
    }
    latencies = await latency_tracker.get_latencies(org_id, [m.id for m, _ in compatible_items])
    ranked = rank_candidates(
        compatible_items,
        strategy=strategy,
        circuit_snapshots=circuits,
        latencies_ms=latencies,
        weights_json=weights_json,
    )
    if not ranked:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="responses",
            guardrail_action=guardrail_res.action,
            is_streaming=payload.stream,
            status="failed",
            http_status=503,
            latency_ms=elapsed_ms,
            error_code="no_healthy_providers",
        )
        raise ServiceUnavailableError(
            "All upstream providers for this model currently have open circuit breakers.",
            code="no_healthy_providers",
        )

    est_output_reserve = min(payload.max_output_tokens or 256, 4096)
    max_estimated_cost = max(
        compute_cost_usd(
            prompt_tokens=est_input_tokens,
            completion_tokens=est_output_reserve,
            input_cost_per_1m_usd=cand.model.input_cost_per_1m_usd,
            output_cost_per_1m_usd=cand.model.output_cost_per_1m_usd,
        )
        for cand in ranked
    )
    try:
        reservation = await reserve_budget(
            session,
            organization_id=org_id,
            team_id=auth.team_id,
            estimated_cost_usd=max_estimated_cost,
        )
    except RateLimitExceededError as exc:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        await _record_rejected_attempt(
            session=session,
            event_publisher=event_publisher,
            request_id=req_id,
            trace_id=trace_id,
            org_id=org_id,
            team_id=auth.team_id,
            api_key_id=api_key_id,
            requested_model=payload.model,
            strategy=strategy,
            endpoint_type="responses",
            guardrail_action=guardrail_res.action,
            is_streaming=payload.stream,
            status="budget_exceeded",
            http_status=429,
            latency_ms=elapsed_ms,
            error_code="budget_exceeded",
        )
        raise exc

    max_attempts = 1 + (max_failovers if fallback_enabled else 0)
    candidates = ranked[:max_attempts]
    last_error: AdapterError | None = None
    failover_attempts = 0
    final_guardrail_action = guardrail_res.action

    if not payload.stream:
        for idx, cand in enumerate(candidates):
            if cand.circuit_state == "HALF_OPEN" and not await circuit_breakers.try_acquire_probe(
                org_id, cand.provider.id
            ):
                continue
            resolved = _resolve_provider(cand.provider, settings)
            adapter = get_adapter(resolved.provider_type, http_client)
            resp_req = NormalizedResponsesRequest(
                model=cand.model.upstream_model,
                messages=effective_messages,
                instructions=effective_instructions,
                temperature=payload.temperature,
                max_output_tokens=payload.max_output_tokens,
                top_p=payload.top_p,
                stream=False,
            )
            call_start = time.perf_counter()
            try:
                resp = await adapter.create_response(resp_req, resolved)
                call_ms = (time.perf_counter() - call_start) * 1000.0
                total_ms = int((time.perf_counter() - started_at) * 1000)
                await circuit_breakers.record_success(org_id, cand.provider.id)
                await latency_tracker.record_latency(org_id, cand.model.id, call_ms)

                if guardrail_policy is not None and guardrail_policy.apply_to_output:
                    out_guard = await evaluate_and_record_guardrails(
                        session=session,
                        event_publisher=event_publisher,
                        settings=settings,
                        auth=auth,
                        request_id=req_id,
                        trace_id=trace_id,
                        requested_model=payload.model,
                        routing_strategy=strategy,
                        endpoint_type="responses",
                        is_streaming=False,
                        direction="output",
                        texts=[resp.content],
                        policy=guardrail_policy,
                        latency_ms=total_ms,
                        reserved_budget_ids=reservation.budget_ids,
                        reserved_usd=reservation.reserved_usd,
                    )
                    if out_guard.action != "none":
                        final_guardrail_action = out_guard.action
                    resp = resp.model_copy(update={"content": out_guard.texts[0]})

                token_delta = resp.usage.total_tokens - est_input_tokens
                if token_delta > 0:
                    await rate_limiter.reconcile_tokens(
                        organization_id=org_id,
                        api_key_id=api_key_id,
                        token_delta=token_delta,
                    )
                cost = compute_cost_usd(
                    prompt_tokens=resp.usage.prompt_tokens,
                    completion_tokens=resp.usage.completion_tokens,
                    input_cost_per_1m_usd=cand.model.input_cost_per_1m_usd,
                    output_cost_per_1m_usd=cand.model.output_cost_per_1m_usd,
                )
                await settle_usage(
                    session,
                    UsageSettlementRequest(
                        request_id=req_id,
                        trace_id=trace_id,
                        organization_id=org_id,
                        team_id=team_id,
                        api_key_id=api_key_id,
                        provider_id=cand.provider.id,
                        model_id=cand.model.id,
                        requested_model=payload.model,
                        upstream_model=cand.model.upstream_model,
                        routing_strategy=strategy,
                        endpoint_type="responses",
                        is_streaming=False,
                        cache_hit=False,
                        guardrail_action=final_guardrail_action,
                        status="succeeded",
                        http_status=200,
                        prompt_tokens=resp.usage.prompt_tokens,
                        completion_tokens=resp.usage.completion_tokens,
                        total_tokens=resp.usage.total_tokens,
                        cost_usd=cost,
                        usage_estimated=False,
                        latency_ms=total_ms,
                        ttft_ms=None,
                        failover_attempts=failover_attempts,
                        error_code=None,
                        reserved_budget_ids=reservation.budget_ids,
                        reserved_usd=reservation.reserved_usd,
                        webhook_max_attempts=settings.webhook_max_attempts,
                    ),
                )
                _emit_success_metrics_and_events(
                    provider_type=resolved.provider_type,
                    strategy=strategy,
                    streaming=False,
                    prompt_tokens=resp.usage.prompt_tokens,
                    completion_tokens=resp.usage.completion_tokens,
                )
                await event_publisher.publish_inference_request(
                    request_id=req_id,
                    trace_id=trace_id,
                    organization_id=org_id,
                    team_id=team_id,
                    api_key_id=api_key_id,
                    provider_id=cand.provider.id,
                    model_id=cand.model.id,
                    requested_model=payload.model,
                    upstream_model=cand.model.upstream_model,
                    routing_strategy=strategy,
                    endpoint_type="responses",
                    is_streaming=False,
                    cache_hit=False,
                    guardrail_action=final_guardrail_action,
                    status="succeeded",
                    http_status=200,
                    latency_ms=total_ms,
                    ttft_ms=None,
                    failover_attempts=failover_attempts,
                    error_code=None,
                )
                await event_publisher.publish_usage_recorded(
                    request_id=req_id,
                    trace_id=trace_id,
                    organization_id=org_id,
                    team_id=team_id,
                    api_key_id=api_key_id,
                    provider_id=cand.provider.id,
                    model_id=cand.model.id,
                    requested_model=payload.model,
                    upstream_model=cand.model.upstream_model,
                    endpoint_type="responses",
                    cache_hit=False,
                    prompt_tokens=resp.usage.prompt_tokens,
                    completion_tokens=resp.usage.completion_tokens,
                    total_tokens=resp.usage.total_tokens,
                    cost_usd=cost,
                    usage_estimated=False,
                )
                body = _format_responses_body(response=resp, requested_model=payload.model)
                if should_write_cache and inference_cache is not None:
                    await inference_cache.set_json(
                        cache_key,
                        body,
                        ttl_seconds=cache_ttl_seconds,
                        endpoint_type="responses",
                    )
                return JSONResponse(
                    status_code=200,
                    headers={
                        "X-ModelMesh-Request-ID": req_id,
                        "X-ModelMesh-Provider": cand.provider.name,
                        "X-ModelMesh-Cache-Status": cache_status,
                        "X-ModelMesh-Guardrail-Action": final_guardrail_action,
                        "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
                        "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
                    },
                    content=body,
                )
            except AdapterError as exc:
                last_error = exc
                if exc.trips_circuit:
                    snap = await circuit_breakers.record_failure(org_id, cand.provider.id)
                    if cand.circuit_state != "OPEN" and snap.state == "OPEN":
                        await enqueue_circuit_opened_webhook(
                            session=session,
                            settings=settings,
                            organization_id=org_id,
                            provider_id=cand.provider.id,
                            provider_name=cand.provider.name,
                            provider_type=resolved.provider_type,
                            request_id=req_id,
                        )
                if not exc.retryable or idx == len(candidates) - 1:
                    break
                failover_attempts += 1
                PROVIDER_FAILOVERS_TOTAL.labels(provider_type=resolved.provider_type).inc()

        total_ms = int((time.perf_counter() - started_at) * 1000)
        err = last_error or AdapterError(
            "No available upstream provider succeeded.",
            status_code=503,
            code="no_healthy_providers",
            retryable=False,
            trips_circuit=False,
        )
        await settle_usage(
            session,
            UsageSettlementRequest(
                request_id=req_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=team_id,
                api_key_id=api_key_id,
                provider_id=candidates[-1].provider.id if candidates else None,
                model_id=candidates[-1].model.id if candidates else None,
                requested_model=payload.model,
                upstream_model=candidates[-1].model.upstream_model if candidates else None,
                routing_strategy=strategy,
                endpoint_type="responses",
                is_streaming=False,
                cache_hit=False,
                guardrail_action=final_guardrail_action,
                status="failed",
                http_status=err.status_code,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                cost_usd=Decimal("0"),
                usage_estimated=False,
                latency_ms=total_ms,
                ttft_ms=None,
                failover_attempts=failover_attempts,
                error_code=err.code,
                reserved_budget_ids=reservation.budget_ids,
                reserved_usd=reservation.reserved_usd,
                webhook_max_attempts=settings.webhook_max_attempts,
            ),
        )
        if err.status_code == 400:
            raise BadRequestError(err.message, code=err.code)
        if err.status_code == 404:
            raise NotFoundError(err.message, code=err.code)
        raise UpstreamProviderError(err.message, status_code=err.status_code, code=err.code)

    selected_cand: RankedCandidate | None = None
    selected_stream: AsyncIterator[NormalizedChatChunk] | None = None
    first_chunk: NormalizedChatChunk | None = None

    for idx, cand in enumerate(candidates):
        if cand.circuit_state == "HALF_OPEN" and not await circuit_breakers.try_acquire_probe(
            org_id, cand.provider.id
        ):
            continue
        resolved = _resolve_provider(cand.provider, settings)
        adapter = get_adapter(resolved.provider_type, http_client)
        resp_req = NormalizedResponsesRequest(
            model=cand.model.upstream_model,
            messages=effective_messages,
            instructions=effective_instructions,
            temperature=payload.temperature,
            max_output_tokens=payload.max_output_tokens,
            top_p=payload.top_p,
            stream=True,
        )
        stream_iter = adapter.stream_response(resp_req, resolved)
        try:
            first_chunk = await anext(stream_iter)
            selected_cand = cand
            selected_stream = stream_iter
            break
        except StopAsyncIteration:
            selected_cand = cand
            selected_stream = stream_iter
            first_chunk = NormalizedChatChunk(
                id=f"resp_{uuid.uuid4().hex[:12]}",
                model=cand.model.upstream_model,
                delta_role="assistant",
                finish_reason="stop",
            )
            break
        except AdapterError as exc:
            last_error = exc
            aclose = getattr(stream_iter, "aclose", None)
            if callable(aclose):
                await aclose()
            if exc.trips_circuit:
                snap = await circuit_breakers.record_failure(org_id, cand.provider.id)
                if cand.circuit_state != "OPEN" and snap.state == "OPEN":
                    await enqueue_circuit_opened_webhook(
                        session=session,
                        settings=settings,
                        organization_id=org_id,
                        provider_id=cand.provider.id,
                        provider_name=cand.provider.name,
                        provider_type=resolved.provider_type,
                        request_id=req_id,
                    )
            if not exc.retryable or idx == len(candidates) - 1:
                break
            failover_attempts += 1
            PROVIDER_FAILOVERS_TOTAL.labels(provider_type=resolved.provider_type).inc()

    if selected_cand is None or selected_stream is None or first_chunk is None:
        total_ms = int((time.perf_counter() - started_at) * 1000)
        err = last_error or AdapterError(
            "No available upstream provider succeeded.",
            status_code=503,
            code="no_healthy_providers",
            retryable=False,
            trips_circuit=False,
        )
        await settle_usage(
            session,
            UsageSettlementRequest(
                request_id=req_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=team_id,
                api_key_id=api_key_id,
                provider_id=candidates[-1].provider.id if candidates else None,
                model_id=candidates[-1].model.id if candidates else None,
                requested_model=payload.model,
                upstream_model=candidates[-1].model.upstream_model if candidates else None,
                routing_strategy=strategy,
                endpoint_type="responses",
                is_streaming=True,
                cache_hit=False,
                guardrail_action=guardrail_res.action,
                status="failed",
                http_status=err.status_code,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                cost_usd=Decimal("0"),
                usage_estimated=False,
                latency_ms=total_ms,
                ttft_ms=None,
                failover_attempts=failover_attempts,
                error_code=err.code,
                reserved_budget_ids=reservation.budget_ids,
                reserved_usd=reservation.reserved_usd,
                webhook_max_attempts=settings.webhook_max_attempts,
            ),
        )
        raise UpstreamProviderError(err.message, status_code=err.status_code, code=err.code)

    ttft_ms = int((time.perf_counter() - started_at) * 1000)

    async def responses_sse_generator() -> AsyncIterator[str]:
        assert selected_cand is not None and selected_stream is not None and first_chunk is not None
        resp_id = first_chunk.id if first_chunk.id.startswith("resp_") else f"resp_{first_chunk.id}"
        reported_usage: NormalizedUsage | None = first_chunk.usage
        completion_chars = len(first_chunk.delta_content)
        status_str = "succeeded"
        http_status_code = 200
        err_code: str | None = None

        created_ev = {
            "type": "response.created",
            "response": {"id": resp_id, "object": "response", "model": payload.model},
        }
        yield f"event: response.created\ndata: {json.dumps(created_ev)}\n\n"
        try:
            if first_chunk.delta_content:
                ev = {"type": "response.output_text.delta", "delta": first_chunk.delta_content}
                yield f"event: response.output_text.delta\ndata: {json.dumps(ev)}\n\n"

            async for chunk in selected_stream:
                if chunk.usage is not None:
                    reported_usage = chunk.usage
                completion_chars += len(chunk.delta_content)
                if chunk.delta_content:
                    ev = {"type": "response.output_text.delta", "delta": chunk.delta_content}
                    yield f"event: response.output_text.delta\ndata: {json.dumps(ev)}\n\n"

            usage_estimated = False
            if reported_usage is not None:
                final_usage = reported_usage
            else:
                usage_estimated = True
                est_completion = max(1, completion_chars // 4) if completion_chars > 0 else 0
                final_usage = NormalizedUsage(
                    prompt_tokens=est_input_tokens,
                    completion_tokens=est_completion,
                    total_tokens=est_input_tokens + est_completion,
                )

            completed_ev = {
                "type": "response.completed",
                "response": {
                    "id": resp_id,
                    "object": "response",
                    "status": "completed",
                    "model": payload.model,
                    "usage": {
                        "input_tokens": final_usage.prompt_tokens,
                        "output_tokens": final_usage.completion_tokens,
                        "total_tokens": final_usage.total_tokens,
                    },
                },
            }
            yield f"event: response.completed\ndata: {json.dumps(completed_ev)}\n\n"
            yield "data: [DONE]\n\n"
        except AdapterError as exc:
            status_str = "failed"
            http_status_code = exc.status_code
            err_code = exc.code
            if exc.trips_circuit:
                await circuit_breakers.record_failure(org_id, selected_cand.provider.id)
            err_payload = build_error_payload(
                message=exc.message,
                error_type="upstream_error",
                code=exc.code,
                request_id=req_id,
            )
            yield f"data: {json.dumps(err_payload)}\n\n"
            yield "data: [DONE]\n\n"
            usage_estimated = True
            est_completion = max(1, completion_chars // 4) if completion_chars > 0 else 0
            final_usage = NormalizedUsage(
                prompt_tokens=est_input_tokens,
                completion_tokens=est_completion,
                total_tokens=est_input_tokens + est_completion,
            )
        finally:
            aclose = getattr(selected_stream, "aclose", None)
            if callable(aclose):
                with contextlib.suppress(Exception):
                    await aclose()
            total_ms = int((time.perf_counter() - started_at) * 1000)
            if status_str == "succeeded":
                await circuit_breakers.record_success(org_id, selected_cand.provider.id)
                await latency_tracker.record_latency(
                    org_id, selected_cand.model.id, float(total_ms)
                )
            token_delta = final_usage.total_tokens - est_input_tokens
            if token_delta > 0:
                await rate_limiter.reconcile_tokens(
                    organization_id=org_id,
                    api_key_id=api_key_id,
                    token_delta=token_delta,
                )
            cost = compute_cost_usd(
                prompt_tokens=final_usage.prompt_tokens,
                completion_tokens=final_usage.completion_tokens,
                input_cost_per_1m_usd=selected_cand.model.input_cost_per_1m_usd,
                output_cost_per_1m_usd=selected_cand.model.output_cost_per_1m_usd,
            )
            async with db.session_factory() as settle_session:
                await settle_usage(
                    settle_session,
                    UsageSettlementRequest(
                        request_id=req_id,
                        trace_id=trace_id,
                        organization_id=org_id,
                        team_id=team_id,
                        api_key_id=api_key_id,
                        provider_id=selected_cand.provider.id,
                        model_id=selected_cand.model.id,
                        requested_model=payload.model,
                        upstream_model=selected_cand.model.upstream_model,
                        routing_strategy=strategy,
                        endpoint_type="responses",
                        is_streaming=True,
                        cache_hit=False,
                        guardrail_action=guardrail_res.action,
                        status=status_str,
                        http_status=http_status_code,
                        prompt_tokens=final_usage.prompt_tokens,
                        completion_tokens=final_usage.completion_tokens,
                        total_tokens=final_usage.total_tokens,
                        cost_usd=cost,
                        usage_estimated=usage_estimated,
                        latency_ms=total_ms,
                        ttft_ms=ttft_ms,
                        failover_attempts=failover_attempts,
                        error_code=err_code,
                        reserved_budget_ids=reservation.budget_ids,
                        reserved_usd=reservation.reserved_usd,
                        webhook_max_attempts=settings.webhook_max_attempts,
                    ),
                )
            if status_str == "succeeded":
                _emit_success_metrics_and_events(
                    provider_type=selected_cand.provider.provider_type,
                    strategy=strategy,
                    streaming=True,
                    prompt_tokens=final_usage.prompt_tokens,
                    completion_tokens=final_usage.completion_tokens,
                )
            await event_publisher.publish_inference_request(
                request_id=req_id,
                trace_id=trace_id,
                organization_id=org_id,
                team_id=team_id,
                api_key_id=api_key_id,
                provider_id=selected_cand.provider.id,
                model_id=selected_cand.model.id,
                requested_model=payload.model,
                upstream_model=selected_cand.model.upstream_model,
                routing_strategy=strategy,
                endpoint_type="responses",
                is_streaming=True,
                cache_hit=False,
                guardrail_action=guardrail_res.action,
                status=status_str,
                http_status=http_status_code,
                latency_ms=total_ms,
                ttft_ms=ttft_ms,
                failover_attempts=failover_attempts,
                error_code=err_code,
            )

    return StreamingResponse(
        responses_sse_generator(),
        status_code=200,
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "X-ModelMesh-Request-ID": req_id,
            "X-ModelMesh-Provider": selected_cand.provider.name,
            "X-ModelMesh-Cache-Status": "BYPASS",
            "X-ModelMesh-Guardrail-Action": guardrail_res.action,
            "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
            "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
        },
    )


def _emit_success_metrics_and_events(
    *,
    provider_type: str,
    strategy: str,
    streaming: bool,
    prompt_tokens: int,
    completion_tokens: int,
) -> None:
    INFERENCE_REQUESTS_TOTAL.labels(
        provider_type=provider_type,
        routing_strategy=strategy,
        status="succeeded",
        streaming=str(streaming).lower(),
    ).inc()
    INFERENCE_TOKENS_TOTAL.labels(provider_type=provider_type, token_type="prompt").inc(
        prompt_tokens
    )
    INFERENCE_TOKENS_TOTAL.labels(provider_type=provider_type, token_type="completion").inc(
        completion_tokens
    )
