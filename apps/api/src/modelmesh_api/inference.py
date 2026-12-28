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
    NormalizedMessage,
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
from modelmesh_api.routing import RankedCandidate, RoutingStrategy, rank_candidates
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
    strategy_override: str | None = None,
    request_id_header: str | None = None,
) -> Response:
    """Run auth-verified rate limit, budget check, routing, inference, and settlement."""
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

    items = await repo.list_enabled_models_with_providers(session, org_id, payload.model)
    if not items:
        raise NotFoundError(
            f"Model '{payload.model}' is not configured for this organization.",
            code="model_not_found",
        )

    # Effective RPM / TPM from API key row (if overridden) or org defaults
    from modelmesh_api.orm import ApiKey

    key_row = await session.get(ApiKey, api_key_id)
    rpm_limit = (key_row.rate_limit_rpm if key_row else None) or org.default_rpm
    tpm_limit = (key_row.rate_limit_tpm if key_row else None) or org.default_tpm

    est_input_tokens = estimate_tokens_from_messages(payload.messages)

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

    # Rank candidates using live Redis circuit breaker states & EWMA latencies
    unique_provider_ids = list({p.id for _, p in items})
    circuits: dict[UUID, CircuitSnapshot] = {}
    for pid in unique_provider_ids:
        circuits[pid] = await circuit_breakers.get_state(org_id, pid)

    latencies = await latency_tracker.get_latencies(org_id, [m.id for m, _ in items])
    ranked = rank_candidates(
        items,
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
    base_messages = [NormalizedMessage(role=m.role, content=m.content) for m in payload.messages]

    if not payload.stream:
        return await _execute_non_streaming(
            payload=payload,
            base_messages=base_messages,
            candidates=candidates_to_try,
            settings=settings,
            http_client=http_client,
            session=session,
            rate_limiter=rate_limiter,
            circuit_breakers=circuit_breakers,
            latency_tracker=latency_tracker,
            event_publisher=event_publisher,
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
        base_messages=base_messages,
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
            is_streaming=is_streaming,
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
        is_streaming=is_streaming,
        status=status,
        http_status=http_status,
        latency_ms=latency_ms,
        ttft_ms=None,
        failover_attempts=0,
        error_code=error_code,
    )


async def _execute_non_streaming(
    *,
    payload: ChatCompletionRequest,
    base_messages: list[NormalizedMessage],
    candidates: list[RankedCandidate],
    settings: Settings,
    http_client: httpx.AsyncClient,
    session: AsyncSession,
    rate_limiter: RedisRateLimiter,
    circuit_breakers: CircuitBreakerStore,
    latency_tracker: LatencyTracker,
    event_publisher: EventPublisher,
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
                    is_streaming=False,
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
                is_streaming=False,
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
                prompt_tokens=resp.usage.prompt_tokens,
                completion_tokens=resp.usage.completion_tokens,
                total_tokens=resp.usage.total_tokens,
                cost_usd=cost,
                usage_estimated=False,
            )

            return JSONResponse(
                status_code=200,
                headers={
                    "X-ModelMesh-Provider": cand.provider.name,
                    "X-RateLimit-Remaining-Requests": str(rl_result.remaining_requests),
                    "X-RateLimit-Remaining-Tokens": str(rl_result.remaining_tokens),
                },
                content=_format_openai_response(
                    response=resp,
                    requested_model=payload.model,
                ),
            )
        except AdapterError as exc:
            last_error = exc
            if exc.trips_circuit:
                await circuit_breakers.record_failure(org_id, cand.provider.id)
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
            is_streaming=False,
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
        is_streaming=False,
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
                await circuit_breakers.record_failure(org_id, cand.provider.id)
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
            "X-ModelMesh-Provider": selected_cand.provider.name,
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
