"""Unit tests for OpenAI, Anthropic, and Ollama adapters via httpx.MockTransport."""

import json
import uuid

import httpx
import pytest

from modelmesh_api.providers import (
    NonRetryableAdapterError,
    NormalizedChatRequest,
    NormalizedMessage,
    ProviderAuthAdapterError,
    ResolvedProvider,
    RetryableAdapterError,
    get_adapter,
)


def _provider(
    provider_type: str,
    base_url: str,
    api_key: str | None = "sk-test-upstream",
) -> ResolvedProvider:
    return ResolvedProvider(
        provider_id=uuid.uuid4(),
        name=f"test-{provider_type}",
        provider_type=provider_type,  # type: ignore[arg-type]
        base_url=base_url,
        api_key=api_key,
        config_json={},
        timeout_seconds=5.0,
    )


def _chat_request(*, stream: bool = False, include_usage: bool = True) -> NormalizedChatRequest:
    return NormalizedChatRequest(
        model="upstream-model",
        messages=[
            NormalizedMessage(role="system", content="Be brief."),
            NormalizedMessage(role="user", content="Say hi."),
        ],
        temperature=0.2,
        max_tokens=32,
        stream=stream,
        include_usage=include_usage,
    )


async def test_openai_non_streaming_and_streaming() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer sk-test-upstream"
        body = json.loads(request.content.decode())
        if not body["stream"]:
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-1",
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "hi"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
                },
            )
        assert body["stream_options"] == {"include_usage": True}
        events = [
            {"id": "c1", "model": "gpt-4o-mini", "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}
            ]},
            {"id": "c1", "model": "gpt-4o-mini", "choices": [
                {"index": 0, "delta": {"content": "hi"}, "finish_reason": None}
            ]},
            {"id": "c1", "model": "gpt-4o-mini", "choices": [
                {"index": 0, "delta": {}, "finish_reason": "stop"}
            ]},
            {"id": "c1", "model": "gpt-4o-mini", "choices": [], "usage": {
                "prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12
            }},
        ]
        sse = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
        return httpx.Response(
            200,
            content=sse.encode(),
            headers={"content-type": "text/event-stream"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = get_adapter("openai", client)
        prov = _provider("openai", "https://api.openai.com")
        resp = await adapter.chat_completion(_chat_request(stream=False), prov)
        assert resp.content == "hi"
        assert resp.usage.total_tokens == 12

        chunks = [c async for c in adapter.stream_chat_completion(_chat_request(stream=True), prov)]
        assert "".join(c.delta_content for c in chunks) == "hi"
        assert chunks[-1].usage is not None
        assert chunks[-1].usage.completion_tokens == 2


async def test_anthropic_translation_non_streaming_and_streaming() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/messages"
        assert request.headers["x-api-key"] == "sk-test-upstream"
        assert request.headers["anthropic-version"] == "2023-06-01"
        body = json.loads(request.content.decode())
        assert body["system"] == "Be brief."
        assert body["messages"] == [{"role": "user", "content": "Say hi."}]
        if not body["stream"]:
            return httpx.Response(
                200,
                json={
                    "id": "msg_1",
                    "model": "claude-sonnet-4-5",
                    "content": [{"type": "text", "text": "hello"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 11, "output_tokens": 3},
                },
            )
        sse_frames = [
            (
                "message_start",
                {
                    "type": "message_start",
                    "message": {
                        "id": "msg_1",
                        "model": "claude-sonnet-4-5",
                        "usage": {"input_tokens": 11},
                    },
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "hello"},
                },
            ),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn"},
                    "usage": {"output_tokens": 3},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
        sse = "".join(f"event: {ev}\ndata: {json.dumps(data)}\n\n" for ev, data in sse_frames)
        return httpx.Response(
            200,
            content=sse.encode(),
            headers={"content-type": "text/event-stream"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = get_adapter("anthropic", client)
        prov = _provider("anthropic", "https://api.anthropic.com")
        resp = await adapter.chat_completion(_chat_request(stream=False), prov)
        assert resp.content == "hello"
        assert resp.finish_reason == "stop"
        assert resp.usage.total_tokens == 14

        chunks = [c async for c in adapter.stream_chat_completion(_chat_request(stream=True), prov)]
        assert chunks[0].delta_role == "assistant"
        assert "".join(c.delta_content for c in chunks) == "hello"
        assert chunks[-1].usage is not None
        assert chunks[-1].usage.total_tokens == 14


async def test_ollama_non_streaming_and_ndjson_streaming() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        assert "authorization" not in request.headers
        body = json.loads(request.content.decode())
        if not body["stream"]:
            return httpx.Response(
                200,
                json={
                    "model": "llama3.2",
                    "message": {"role": "assistant", "content": "yo"},
                    "done": True,
                    "prompt_eval_count": 7,
                    "eval_count": 1,
                },
            )
        ndjson = (
            '{"model":"llama3.2","message":{"role":"assistant","content":"y"},"done":false}\n'
            '{"model":"llama3.2","message":{"role":"assistant","content":"o"},"done":true,"prompt_eval_count":7,"eval_count":1}\n'
        )
        return httpx.Response(200, content=ndjson.encode())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = get_adapter("ollama", client)
        prov = _provider("ollama", "http://localhost:11434", api_key=None)
        resp = await adapter.chat_completion(_chat_request(stream=False), prov)
        assert resp.content == "yo"
        assert resp.usage.total_tokens == 8

        chunks = [c async for c in adapter.stream_chat_completion(_chat_request(stream=True), prov)]
        assert "".join(c.delta_content for c in chunks) == "yo"
        assert chunks[-1].finish_reason == "stop"
        assert chunks[-1].usage is not None
        assert chunks[-1].usage.total_tokens == 8


@pytest.mark.parametrize(
    ("status_code", "expected_exc"),
    [
        (400, NonRetryableAdapterError),
        (401, ProviderAuthAdapterError),
        (429, RetryableAdapterError),
        (503, RetryableAdapterError),
        (302, RetryableAdapterError),
    ],
)
async def test_adapter_error_classification(
    status_code: int, expected_exc: type[Exception]
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, headers={"location": "http://169.254.169.254"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = get_adapter("openai", client)
        prov = _provider("openai", "https://api.openai.com")
        with pytest.raises(expected_exc):
            await adapter.chat_completion(_chat_request(), prov)
