"""Unit tests for M2 provider adapters (/v1/embeddings, /v1/responses) & capability filtering."""

import json
import uuid

import httpx
import pytest

from modelmesh_api.orm import ModelCatalog, Provider
from modelmesh_api.providers import (
    AnthropicAdapter,
    NonRetryableAdapterError,
    NormalizedEmbeddingRequest,
    NormalizedMessage,
    NormalizedResponsesRequest,
    OllamaAdapter,
    OpenAIAdapter,
    ResolvedProvider,
)
from modelmesh_api.routing import filter_by_endpoint_capability


def _make_provider(provider_type: str, base_url: str) -> ResolvedProvider:
    return ResolvedProvider(
        provider_id=uuid.uuid4(),
        name=f"{provider_type}-primary",
        provider_type=provider_type,  # type: ignore[arg-type]
        base_url=base_url,
        api_key="test-key",
        config_json={},
        timeout_seconds=5.0,
    )


def test_pre_dispatch_capability_filtering_excludes_anthropic_embeddings() -> None:
    org_id = uuid.uuid4()
    p_anth = Provider(
        id=uuid.uuid4(),
        organization_id=org_id,
        name="anth",
        provider_type="anthropic",
        base_url="https://api.anthropic.com",
        priority=10,
        status="active",
    )
    p_openai = Provider(
        id=uuid.uuid4(),
        organization_id=org_id,
        name="oai",
        provider_type="openai",
        base_url="https://api.openai.com",
        priority=20,
        status="active",
    )
    p_ollama = Provider(
        id=uuid.uuid4(),
        organization_id=org_id,
        name="oll",
        provider_type="ollama",
        base_url="http://localhost:11434",
        priority=30,
        status="active",
    )

    m_anth = ModelCatalog(
        id=uuid.uuid4(),
        organization_id=org_id,
        provider_id=p_anth.id,
        public_model="embed-alias",
        upstream_model="claude-3-5-haiku",
        capabilities={"streaming": True},
    )
    m_oai = ModelCatalog(
        id=uuid.uuid4(),
        organization_id=org_id,
        provider_id=p_openai.id,
        public_model="embed-alias",
        upstream_model="text-embedding-3-small",
        capabilities={"endpoints": ["embeddings"]},
    )
    m_oll_chat_only = ModelCatalog(
        id=uuid.uuid4(),
        organization_id=org_id,
        provider_id=p_ollama.id,
        public_model="embed-alias",
        upstream_model="llama3.2",
        capabilities={"endpoints": ["chat", "responses"]},
    )

    # Anthropic-only tenant yields zero embeddings candidates BEFORE provider dispatch
    assert filter_by_endpoint_capability([(m_anth, p_anth)], "embeddings") == []

    # Mixed candidates filter out Anthropic and chat-only Ollama
    filtered = filter_by_endpoint_capability(
        [(m_anth, p_anth), (m_oai, p_openai), (m_oll_chat_only, p_ollama)],
        "embeddings",
    )
    assert [(m.upstream_model, p.provider_type) for m, p in filtered] == [
        ("text-embedding-3-small", "openai")
    ]


async def test_openai_and_ollama_embeddings_and_anthropic_guard() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/embeddings":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "model": "text-embedding-3-small",
                    "data": [{"object": "embedding", "index": 0, "embedding": [0.1, -0.2, 0.3]}],
                    "usage": {"prompt_tokens": 5, "total_tokens": 5},
                },
            )
        if request.url.path == "/api/embed":
            return httpx.Response(
                200,
                json={
                    "model": "nomic-embed-text",
                    "embeddings": [[0.4, 0.5]],
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        oai = OpenAIAdapter(client)
        res_oai = await oai.create_embeddings(
            NormalizedEmbeddingRequest(model="text-embedding-3-small", inputs=["hello world"]),
            _make_provider("openai", "https://api.openai.test"),
        )
        assert res_oai.data[0].embedding == [0.1, -0.2, 0.3]
        assert res_oai.prompt_tokens == 5
        assert res_oai.usage_estimated is False

        oll = OllamaAdapter(client)
        res_oll = await oll.create_embeddings(
            NormalizedEmbeddingRequest(model="nomic-embed-text", inputs=["hello world!"]),
            _make_provider("ollama", "http://ollama.test:11434"),
        )
        assert res_oll.data[0].embedding == [0.4, 0.5]
        assert res_oll.usage_estimated is True
        assert res_oll.prompt_tokens == 3  # 12 chars // 4

        anth = AnthropicAdapter(client)
        with pytest.raises(NonRetryableAdapterError) as exc_info:
            await anth.create_embeddings(
                NormalizedEmbeddingRequest(model="claude", inputs=["hello"]),
                _make_provider("anthropic", "https://api.anthropic.test"),
            )
        assert exc_info.value.code == "model_capability_unsupported"


async def test_responses_non_streaming_and_streaming_across_adapters() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path == "/v1/responses" and not body.get("stream"):
            return httpx.Response(
                200,
                json={
                    "id": "resp_oai_1",
                    "model": body["model"],
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": "oai-resp"}],
                        }
                    ],
                    "usage": {"input_tokens": 6, "output_tokens": 2, "total_tokens": 8},
                },
            )
        if request.url.path == "/v1/responses" and body.get("stream"):
            ev1 = json.dumps(
                {
                    "type": "response.created",
                    "response": {"id": "resp_s1", "model": "gpt-4o-mini"},
                }
            )
            ev2 = json.dumps({"type": "response.output_text.delta", "delta": "hello "})
            ev3 = json.dumps({"type": "response.output_text.delta", "delta": "world"})
            ev4 = json.dumps(
                {
                    "type": "response.completed",
                    "response": {
                        "id": "resp_s1",
                        "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6},
                    },
                }
            )
            sse = (
                f"event: response.created\ndata: {ev1}\n\n"
                f"event: response.output_text.delta\ndata: {ev2}\n\n"
                f"event: response.output_text.delta\ndata: {ev3}\n\n"
                f"event: response.completed\ndata: {ev4}\n\n"
            )
            return httpx.Response(200, content=sse.encode())
        if request.url.path == "/v1/messages":
            return httpx.Response(
                200,
                json={
                    "id": "msg_resp_1",
                    "model": body["model"],
                    "content": [{"type": "text", "text": "anth-resp"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 7, "output_tokens": 3},
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        req = NormalizedResponsesRequest(
            model="gpt-4o-mini",
            messages=[NormalizedMessage(role="user", content="hi")],
            instructions="Be terse.",
            stream=False,
        )
        oai_res = await OpenAIAdapter(client).create_response(
            req, _make_provider("openai", "https://api.openai.test")
        )
        assert oai_res.content == "oai-resp"
        assert oai_res.usage.total_tokens == 8

        chunks = [
            ch
            async for ch in OpenAIAdapter(client).stream_response(
                req.model_copy(update={"stream": True}),
                _make_provider("openai", "https://api.openai.test"),
            )
        ]
        assert "".join(c.delta_content for c in chunks) == "hello world"
        assert chunks[-1].usage is not None and chunks[-1].usage.total_tokens == 6

        anth_res = await AnthropicAdapter(client).create_response(
            req, _make_provider("anthropic", "https://api.anthropic.test")
        )
        assert anth_res.content == "anth-resp"
        assert anth_res.usage.total_tokens == 10
