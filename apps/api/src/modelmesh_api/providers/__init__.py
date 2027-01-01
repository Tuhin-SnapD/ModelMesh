"""Provider adapter factory and exports."""

import httpx

from modelmesh_api.errors import BadRequestError
from modelmesh_api.providers.anthropic import AnthropicAdapter
from modelmesh_api.providers.ollama import OllamaAdapter
from modelmesh_api.providers.openai import OpenAIAdapter
from modelmesh_api.providers.schemas import (
    AdapterError,
    NonRetryableAdapterError,
    NormalizedChatChunk,
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedEmbeddingItem,
    NormalizedEmbeddingRequest,
    NormalizedEmbeddingResponse,
    NormalizedMessage,
    NormalizedResponsesRequest,
    NormalizedUsage,
    ProviderAdapter,
    ProviderAuthAdapterError,
    ResolvedProvider,
    RetryableAdapterError,
)


def get_adapter(provider_type: str, client: httpx.AsyncClient) -> ProviderAdapter:
    """Resolve the upstream provider adapter by provider_type."""
    adapters: dict[str, ProviderAdapter] = {
        "openai": OpenAIAdapter(client),
        "anthropic": AnthropicAdapter(client),
        "ollama": OllamaAdapter(client),
    }
    adapter = adapters.get(provider_type)
    if adapter is None:
        raise BadRequestError(
            f"Unsupported provider_type '{provider_type}'.",
            code="unsupported_provider",
        )
    return adapter


__all__ = [
    "AdapterError",
    "AnthropicAdapter",
    "NonRetryableAdapterError",
    "NormalizedChatChunk",
    "NormalizedChatRequest",
    "NormalizedChatResponse",
    "NormalizedEmbeddingItem",
    "NormalizedEmbeddingRequest",
    "NormalizedEmbeddingResponse",
    "NormalizedMessage",
    "NormalizedResponsesRequest",
    "NormalizedUsage",
    "OllamaAdapter",
    "OpenAIAdapter",
    "ProviderAdapter",
    "ProviderAuthAdapterError",
    "ResolvedProvider",
    "RetryableAdapterError",
    "get_adapter",
]
