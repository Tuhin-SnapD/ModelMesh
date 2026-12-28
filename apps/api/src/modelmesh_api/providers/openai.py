"""OpenAI-compatible upstream provider adapter."""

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
    NormalizedChatChunk,
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedUsage,
    ResolvedProvider,
    RetryableAdapterError,
)


class OpenAIAdapter:
    """Adapter for OpenAI Chat Completions API (/v1/chat/completions)."""

    provider_type: Literal["openai"] = "openai"

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    def _headers(self, provider: ResolvedProvider) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        return headers

    def _payload(self, request: NormalizedChatRequest, *, stream: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "stream": stream,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.stop is not None:
            payload["stop"] = request.stop
        if stream and request.include_usage:
            payload["stream_options"] = {"include_usage": True}
        return payload

    async def chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> NormalizedChatResponse:
        url = build_endpoint_url(provider.base_url, "/v1/chat/completions", "/chat/completions")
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
            choice = data["choices"][0]
            content = str(choice["message"].get("content") or "")
            usage_raw = data.get("usage") or {}
            prompt_tokens = int(usage_raw.get("prompt_tokens", 0))
            completion_tokens = int(usage_raw.get("completion_tokens", 0))
            total_tokens = int(usage_raw.get("total_tokens", prompt_tokens + completion_tokens))
            return NormalizedChatResponse(
                id=str(data.get("id") or f"chatcmpl-{uuid.uuid4().hex[:12]}"),
                model=str(data.get("model") or request.model),
                content=content,
                finish_reason=normalize_finish_reason(choice.get("finish_reason")),
                usage=NormalizedUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                ),
            )
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise RetryableAdapterError(
                f"Malformed response from OpenAI provider '{provider.name}'."
            ) from exc

    async def stream_chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> AsyncIterator[NormalizedChatChunk]:
        url = build_endpoint_url(provider.base_url, "/v1/chat/completions", "/chat/completions")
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

                async for _event, raw_data in iter_sse_events(response):
                    if raw_data == "[DONE]":
                        break
                    chunk_data = json.loads(raw_data)
                    chunk_id = str(chunk_data.get("id") or f"chatcmpl-{uuid.uuid4().hex[:12]}")
                    chunk_model = str(chunk_data.get("model") or request.model)

                    usage: NormalizedUsage | None = None
                    if chunk_data.get("usage"):
                        u = chunk_data["usage"]
                        pt = int(u.get("prompt_tokens", 0))
                        ct = int(u.get("completion_tokens", 0))
                        usage = NormalizedUsage(
                            prompt_tokens=pt,
                            completion_tokens=ct,
                            total_tokens=int(u.get("total_tokens", pt + ct)),
                        )

                    choices = chunk_data.get("choices") or []
                    if not choices:
                        if usage is not None:
                            yield NormalizedChatChunk(
                                id=chunk_id,
                                model=chunk_model,
                                usage=usage,
                            )
                        continue

                    delta = choices[0].get("delta") or {}
                    raw_role = delta.get("role")
                    delta_role: Literal["assistant"] | None = (
                        "assistant" if raw_role == "assistant" else None
                    )
                    delta_content = str(delta.get("content") or "")
                    raw_finish = choices[0].get("finish_reason")
                    finish_reason = (
                        normalize_finish_reason(raw_finish) if raw_finish is not None else None
                    )
                    yield NormalizedChatChunk(
                        id=chunk_id,
                        model=chunk_model,
                        delta_role=delta_role,
                        delta_content=delta_content,
                        finish_reason=finish_reason,
                        usage=usage,
                    )
        except httpx.HTTPError as exc:
            raise classify_transport_error(exc, provider.name) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise RetryableAdapterError(
                f"Malformed stream chunk from OpenAI provider '{provider.name}'."
            ) from exc
