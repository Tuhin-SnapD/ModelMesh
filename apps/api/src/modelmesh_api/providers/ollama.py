"""Ollama /api/chat adapter with NDJSON streaming normalization."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

import httpx

from modelmesh_api.providers.base import classify_http_error, classify_transport_error
from modelmesh_api.providers.schemas import (
    NormalizedChatChunk,
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedEmbeddingItem,
    NormalizedEmbeddingRequest,
    NormalizedEmbeddingResponse,
    NormalizedMessage,
    NormalizedResponsesRequest,
    NormalizedUsage,
    ResolvedProvider,
    RetryableAdapterError,
)


class OllamaAdapter:
    """Adapter for Ollama /api/chat endpoint (JSON and NDJSON streaming)."""

    provider_type: Literal["ollama"] = "ollama"

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    def _headers(self, provider: ResolvedProvider) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        return headers

    def _payload(self, request: NormalizedChatRequest, *, stream: bool) -> dict[str, Any]:
        options: dict[str, Any] = {}
        if request.temperature is not None:
            options["temperature"] = request.temperature
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens
        if request.top_p is not None:
            options["top_p"] = request.top_p
        if request.stop is not None:
            options["stop"] = request.stop

        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "stream": stream,
        }
        if options:
            payload["options"] = options
        return payload

    async def chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> NormalizedChatResponse:
        url = f"{provider.base_url.rstrip('/')}/api/chat"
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
            content = str((data.get("message") or {}).get("content") or "")
            prompt_tokens = int(data.get("prompt_eval_count") or 0)
            completion_tokens = int(data.get("eval_count") or 0)
            return NormalizedChatResponse(
                id=f"ollama-{uuid.uuid4().hex[:12]}",
                model=str(data.get("model") or request.model),
                content=content,
                finish_reason="stop",
                usage=NormalizedUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                ),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RetryableAdapterError(
                f"Malformed response from Ollama provider '{provider.name}'."
            ) from exc

    async def stream_chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> AsyncIterator[NormalizedChatChunk]:
        url = f"{provider.base_url.rstrip('/')}/api/chat"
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

                stream_id = f"ollama-{uuid.uuid4().hex[:12]}"
                sent_role = False

                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    model_name = str(data.get("model") or request.model)
                    content = str((data.get("message") or {}).get("content") or "")
                    done = bool(data.get("done", False))

                    if not done:
                        role_arg: Literal["assistant"] | None = None
                        if not sent_role:
                            role_arg = "assistant"
                            sent_role = True
                        yield NormalizedChatChunk(
                            id=stream_id,
                            model=model_name,
                            delta_role=role_arg,
                            delta_content=content,
                        )
                    else:
                        usage: NormalizedUsage | None = None
                        if "prompt_eval_count" in data or "eval_count" in data:
                            pt = int(data.get("prompt_eval_count") or 0)
                            ct = int(data.get("eval_count") or 0)
                            usage = NormalizedUsage(
                                prompt_tokens=pt,
                                completion_tokens=ct,
                                total_tokens=pt + ct,
                            )
                        yield NormalizedChatChunk(
                            id=stream_id,
                            model=model_name,
                            delta_content=content,
                            finish_reason="stop",
                            usage=usage,
                        )
                        break
        except httpx.HTTPError as exc:
            raise classify_transport_error(exc, provider.name) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise RetryableAdapterError(
                f"Malformed NDJSON chunk from Ollama provider '{provider.name}'."
            ) from exc

    async def create_embeddings(
        self,
        request: NormalizedEmbeddingRequest,
        provider: ResolvedProvider,
    ) -> NormalizedEmbeddingResponse:
        url = f"{provider.base_url.rstrip('/')}/api/embed"
        body: dict[str, Any] = {"model": request.model, "input": request.inputs}
        if request.dimensions is not None:
            body["dimensions"] = request.dimensions

        try:
            response = await self._client.post(
                url,
                headers=self._headers(provider),
                json=body,
                timeout=provider.timeout_seconds,
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            raise classify_transport_error(exc, provider.name) from exc

        if response.status_code >= 300:
            raise classify_http_error(response.status_code, provider.name)

        try:
            data = response.json()
            raw_vectors = data.get("embeddings")
            if raw_vectors is None and "embedding" in data:
                raw_vectors = [data["embedding"]]
            if not isinstance(raw_vectors, list):
                raise ValueError("Missing embeddings vector list")
            items = [
                NormalizedEmbeddingItem(index=idx, embedding=vec)
                for idx, vec in enumerate(raw_vectors)
            ]
            raw_prompt = data.get("prompt_eval_count")
            if raw_prompt is not None:
                prompt_tokens = int(raw_prompt)
                estimated = False
            else:
                total_chars = sum(len(s) for s in request.inputs)
                prompt_tokens = max(1, total_chars // 4) if total_chars > 0 else 0
                estimated = True
            return NormalizedEmbeddingResponse(
                model=str(data.get("model") or request.model),
                data=items,
                prompt_tokens=prompt_tokens,
                total_tokens=prompt_tokens,
                usage_estimated=estimated,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RetryableAdapterError(
                f"Malformed embeddings response from Ollama provider '{provider.name}'."
            ) from exc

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
