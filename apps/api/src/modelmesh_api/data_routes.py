"""OpenAI-compatible data-plane endpoints (/v1/models, /v1/chat/completions)."""

from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from modelmesh_api import repositories as repo
from modelmesh_api.auth import AuthContext, get_db_session, require_inference_auth
from modelmesh_api.cache import InferenceCache
from modelmesh_api.config import Settings
from modelmesh_api.db import DatabaseManager
from modelmesh_api.events import EventPublisher
from modelmesh_api.inference import (
    ChatCompletionRequest,
    EmbeddingsRequest,
    ResponsesRequest,
    execute_chat_completion,
    execute_embeddings,
    execute_responses,
)
from modelmesh_api.resilience import (
    CircuitBreakerStore,
    LatencyTracker,
    RedisRateLimiter,
)

data_router = APIRouter(prefix="/v1", tags=["inference"])


@data_router.get("/models")
async def list_models_openai(
    auth: Annotated[AuthContext, Depends(require_inference_auth)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, object]:
    """List enabled models scoped to the caller's organization in OpenAI format."""
    assert auth.organization_id is not None
    rows = await repo.list_enabled_models_with_providers(session, auth.organization_id)
    seen: dict[str, dict[str, object]] = {}
    for model, provider in rows:
        if model.public_model not in seen:
            seen[model.public_model] = {
                "id": model.public_model,
                "object": "model",
                "created": int(model.created_at.timestamp()),
                "owned_by": provider.provider_type,
            }
    return {"object": "list", "data": list(seen.values())}


@data_router.post("/chat/completions")
async def chat_completions(
    request: Request,
    payload: ChatCompletionRequest,
    auth: Annotated[AuthContext, Depends(require_inference_auth)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    x_modelmesh_routing_strategy: Annotated[
        str | None, Header(alias="X-ModelMesh-Routing-Strategy")
    ] = None,
    x_modelmesh_cache: Annotated[str | None, Header(alias="X-ModelMesh-Cache")] = None,
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> Response:
    """Execute an OpenAI-compatible chat completion with guardrails, cache, and routing."""
    settings: Settings = request.app.state.settings
    db: DatabaseManager = request.app.state.db
    rate_limiter: RedisRateLimiter = request.app.state.rate_limiter
    circuit_breakers: CircuitBreakerStore = request.app.state.circuit_breakers
    latency_tracker: LatencyTracker = request.app.state.latency_tracker
    http_client: httpx.AsyncClient = request.app.state.http_client
    event_publisher: EventPublisher = request.app.state.event_publisher
    inference_cache: InferenceCache | None = getattr(
        request.app.state, "inference_cache", None
    )

    return await execute_chat_completion(
        payload=payload,
        auth=auth,
        session=session,
        db=db,
        settings=settings,
        rate_limiter=rate_limiter,
        circuit_breakers=circuit_breakers,
        latency_tracker=latency_tracker,
        http_client=http_client,
        event_publisher=event_publisher,
        inference_cache=inference_cache,
        cache_header=x_modelmesh_cache,
        strategy_override=x_modelmesh_routing_strategy,
        request_id_header=x_request_id,
    )


@data_router.post("/embeddings")
async def create_embeddings(
    request: Request,
    payload: EmbeddingsRequest,
    auth: Annotated[AuthContext, Depends(require_inference_auth)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    x_modelmesh_routing_strategy: Annotated[
        str | None, Header(alias="X-ModelMesh-Routing-Strategy")
    ] = None,
    x_modelmesh_cache: Annotated[str | None, Header(alias="X-ModelMesh-Cache")] = None,
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> Response:
    """Execute OpenAI-compatible embeddings across OpenAI and Ollama providers."""
    settings: Settings = request.app.state.settings
    rate_limiter: RedisRateLimiter = request.app.state.rate_limiter
    circuit_breakers: CircuitBreakerStore = request.app.state.circuit_breakers
    latency_tracker: LatencyTracker = request.app.state.latency_tracker
    http_client: httpx.AsyncClient = request.app.state.http_client
    event_publisher: EventPublisher = request.app.state.event_publisher
    inference_cache: InferenceCache | None = getattr(
        request.app.state, "inference_cache", None
    )

    return await execute_embeddings(
        payload=payload,
        auth=auth,
        session=session,
        settings=settings,
        rate_limiter=rate_limiter,
        circuit_breakers=circuit_breakers,
        latency_tracker=latency_tracker,
        http_client=http_client,
        event_publisher=event_publisher,
        inference_cache=inference_cache,
        cache_header=x_modelmesh_cache,
        strategy_override=x_modelmesh_routing_strategy,
        request_id_header=x_request_id,
    )


@data_router.post("/responses")
async def create_responses(
    request: Request,
    payload: ResponsesRequest,
    auth: Annotated[AuthContext, Depends(require_inference_auth)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    x_modelmesh_routing_strategy: Annotated[
        str | None, Header(alias="X-ModelMesh-Routing-Strategy")
    ] = None,
    x_modelmesh_cache: Annotated[str | None, Header(alias="X-ModelMesh-Cache")] = None,
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> Response:
    """Execute OpenAI Responses API across OpenAI, Anthropic, and Ollama."""
    settings: Settings = request.app.state.settings
    db: DatabaseManager = request.app.state.db
    rate_limiter: RedisRateLimiter = request.app.state.rate_limiter
    circuit_breakers: CircuitBreakerStore = request.app.state.circuit_breakers
    latency_tracker: LatencyTracker = request.app.state.latency_tracker
    http_client: httpx.AsyncClient = request.app.state.http_client
    event_publisher: EventPublisher = request.app.state.event_publisher
    inference_cache: InferenceCache | None = getattr(
        request.app.state, "inference_cache", None
    )

    return await execute_responses(
        payload=payload,
        auth=auth,
        session=session,
        db=db,
        settings=settings,
        rate_limiter=rate_limiter,
        circuit_breakers=circuit_breakers,
        latency_tracker=latency_tracker,
        http_client=http_client,
        event_publisher=event_publisher,
        inference_cache=inference_cache,
        cache_header=x_modelmesh_cache,
        strategy_override=x_modelmesh_routing_strategy,
        request_id_header=x_request_id,
    )
