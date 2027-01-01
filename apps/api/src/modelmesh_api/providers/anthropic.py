"""Anthropic Messages API adapter (/v1/messages) with SSE normalization."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

import httpx

from modelmesh_api.providers.base import (
    build_endpoint_url,
    classify_http_error,
    classify_transport_error,
    iter_sse_events,
    normalize_finish_reason,
)
from modelmesh_api.providers.schemas import (
    NonRetryableAdapterError,
    NormalizedChatChunk,
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedEmbeddingRequest,
    NormalizedEmbeddingResponse,
    NormalizedMessage,
    NormalizedResponsesRequest,
    NormalizedUsage,
    ResolvedProvider,
    RetryableAdapterError,
)


class AnthropicAdapter:
    """Adapter translating OpenAI-style chat requests to Anthropic /v1/messages."""

    provider_type: Literal["anthropic"] = "anthropic"

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    def _headers(self, provider: ResolvedProvider) -> dict[str, str]:
        version = str(provider.config_json.get("anthropic_version") or "2023-06-01")
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": version,
        }
        if provider.api_key:
            headers["x-api-key"] = provider.api_key
        return headers

    def _payload(self, request: NormalizedChatRequest, *, stream: bool) -> dict[str, Any]:
        system_parts = [m.content for m in request.messages if m.role == "system"]
        turns = [
            {
                "role": "assistant" if m.role == "assistant" else "user",
                "content": m.content,
            }
            for m in request.messages
            if m.role != "system"
        ]
        default_max = 4096
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": turns,
            "max_tokens": request.max_tokens or default_max,
            "stream": stream,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.stop is not None:
            payload["stop_sequences"] = request.stop
        return payload

    async def chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> NormalizedChatResponse:
        url = build_endpoint_url(provider.base_url, "/v1/messages", "/messages")
        try:
            response = await self._client.post(
                url,
                headers=self._headers(provider),
                json=self._payload(request, stream=False),
                timeout=provider.timeout_seconds,
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            raise classify_transport_error(exc, provider.name) from exc

        if response.status_code >= 300:
            raise classify_http_error(response.status_code, provider.name)

        try:
            data = response.json()
            text_blocks = [
                str(block.get("text") or "")
                for block in (data.get("content") or [])
                if block.get("type") == "text"
            ]
            usage_raw = data.get("usage") or {}
            prompt_tokens = int(usage_raw.get("input_tokens", 0))
            completion_tokens = int(usage_raw.get("output_tokens", 0))
            return NormalizedChatResponse(
                id=str(data.get("id") or f"msg_{uuid.uuid4().hex[:12]}"),
                model=str(data.get("model") or request.model),
                content="".join(text_blocks),
                finish_reason=normalize_finish_reason(data.get("stop_reason")),
                usage=NormalizedUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                ),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RetryableAdapterError(
                f"Malformed response from Anthropic provider '{provider.name}'."
            ) from exc

    async def stream_chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> AsyncIterator[NormalizedChatChunk]:
        url = build_endpoint_url(provider.base_url, "/v1/messages", "/messages")
        try:
            async with self._client.stream(
                "POST",
                url,
                headers=self._headers(provider),
                json=self._payload(request, stream=True),
                timeout=provider.timeout_seconds,
                follow_redirects=False,
            ) as response:
                if response.status_code >= 300:
                    raise classify_http_error(response.status_code, provider.name)

                msg_id = f"msg_{uuid.uuid4().hex[:12]}"
                msg_model = request.model
                prompt_tokens = 0
                completion_tokens = 0

                async for event_name, raw_data in iter_sse_events(response):
                    payload = json.loads(raw_data)
                    ev = event_name or payload.get("type")

                    if ev == "message_start":
                        message = payload.get("message") or {}
                        msg_id = str(message.get("id") or msg_id)
                        msg_model = str(message.get("model") or msg_model)
                        u = message.get("usage") or {}
                        prompt_tokens = int(u.get("input_tokens", 0))
                        yield NormalizedChatChunk(
                            id=msg_id,
                            model=msg_model,
                            delta_role="assistant",
                        )
                    elif ev == "content_block_delta":
                        delta = payload.get("delta") or {}
                        if delta.get("type") == "text_delta":
                            yield NormalizedChatChunk(
                                id=msg_id,
                                model=msg_model,
                                delta_content=str(delta.get("text") or ""),
                            )
                    elif ev == "message_delta":
                        delta = payload.get("delta") or {}
                        u = payload.get("usage") or {}
                        completion_tokens = int(u.get("output_tokens", completion_tokens))
                        yield NormalizedChatChunk(
                            id=msg_id,
                            model=msg_model,
                            finish_reason=normalize_finish_reason(delta.get("stop_reason")),
                        )
                    elif ev == "message_stop":
                        if request.include_usage:
                            yield NormalizedChatChunk(
                                id=msg_id,
                                model=msg_model,
                                usage=NormalizedUsage(
                                    prompt_tokens=prompt_tokens,
                                    completion_tokens=completion_tokens,
                                    total_tokens=prompt_tokens + completion_tokens,
                                ),
                            )
                        break
                    elif ev == "error":
                        raise RetryableAdapterError(
                            f"Anthropic stream error from provider '{provider.name}'."
                        )
        except httpx.HTTPError as exc:
            raise classify_transport_error(exc, provider.name) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise RetryableAdapterError(
                f"Malformed stream event from Anthropic provider '{provider.name}'."
            ) from exc

    async def create_embeddings(
        self,
        request: NormalizedEmbeddingRequest,
        provider: ResolvedProvider,
    ) -> NormalizedEmbeddingResponse:
        raise NonRetryableAdapterError(
            f"Provider '{provider.name}' (anthropic) does not support /v1/embeddings.",
            status_code=400,
            code="model_capability_unsupported",
        )

    def _to_chat_request(self, request: NormalizedResponsesRequest) -> NormalizedChatRequest:
        msgs: list[NormalizedMessage] = []
        if request.instructions:
            msgs.append(NormalizedMessage(role="system", content=request.instructions))
        msgs.extend(request.messages)
        return NormalizedChatRequest(
            model=request.model,
            messages=msgs,
            temperature=request.temperature,
            max_tokens=request.max_output_tokens,
            top_p=request.top_p,
            stream=request.stream,
            include_usage=True,
        )

    async def create_response(
        self,
        request: NormalizedResponsesRequest,
        provider: ResolvedProvider,
    ) -> NormalizedChatResponse:
        return await self.chat_completion(self._to_chat_request(request), provider)

    def stream_response(
        self,
        request: NormalizedResponsesRequest,
        provider: ResolvedProvider,
    ) -> AsyncIterator[NormalizedChatChunk]:
        return self.stream_chat_completion(self._to_chat_request(request), provider)
