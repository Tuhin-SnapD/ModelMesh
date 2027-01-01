"""Normalized inference request, response, chunk, and adapter contracts."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel

FinishReason = Literal["stop", "length", "content_filter", "error"]


class NormalizedMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str


class NormalizedChatRequest(BaseModel):
    model: str
    messages: list[NormalizedMessage]
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None
    stop: list[str] | None = None
    stream: bool = False
    include_usage: bool = False


class NormalizedUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class NormalizedChatResponse(BaseModel):
    id: str
    model: str
    content: str
    finish_reason: FinishReason
    usage: NormalizedUsage


class NormalizedChatChunk(BaseModel):
    id: str
    model: str
    delta_role: Literal["assistant"] | None = None
    delta_content: str = ""
    finish_reason: FinishReason | None = None
    usage: NormalizedUsage | None = None


class NormalizedEmbeddingRequest(BaseModel):
    model: str
    inputs: list[str]
    encoding_format: Literal["float", "base64"] | None = None
    dimensions: int | None = None


class NormalizedEmbeddingItem(BaseModel):
    index: int
    embedding: list[float] | str


class NormalizedEmbeddingResponse(BaseModel):
    model: str
    data: list[NormalizedEmbeddingItem]
    prompt_tokens: int
    total_tokens: int
    usage_estimated: bool = False


class NormalizedResponsesRequest(BaseModel):
    model: str
    messages: list[NormalizedMessage]
    instructions: str | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None
    top_p: float | None = None
    stream: bool = False


@dataclass(frozen=True, slots=True)
class ResolvedProvider:
    """Runtime provider details with decrypted credential in memory only."""

    provider_id: UUID
    name: str
    provider_type: Literal["openai", "anthropic", "ollama"]
    base_url: str
    api_key: str | None
    config_json: dict[str, Any]
    timeout_seconds: float


class AdapterError(Exception):
    """Normalized exception raised by upstream provider adapters."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str,
        retryable: bool,
        trips_circuit: bool,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.retryable = retryable
        self.trips_circuit = trips_circuit


class RetryableAdapterError(AdapterError):
    """Transient upstream error eligible for failover and circuit breaking."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        code: str = "provider_error",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            code=code,
            retryable=True,
            trips_circuit=True,
        )


class ProviderAuthAdapterError(AdapterError):
    """Upstream credential rejection: trips circuit for provider and allows failover."""

    def __init__(self, message: str = "Upstream provider rejected credentials.") -> None:
        super().__init__(
            message,
            status_code=502,
            code="provider_auth_error",
            retryable=True,
            trips_circuit=True,
        )


class NonRetryableAdapterError(AdapterError):
    """Client/payload rejection that should not fail over across providers."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        code: str = "invalid_request",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            code=code,
            retryable=False,
            trips_circuit=False,
        )


class ProviderAdapter(Protocol):
    """Contract implemented by OpenAI, Anthropic, and Ollama adapters."""

    @property
    def provider_type(self) -> Literal["openai", "anthropic", "ollama"]: ...

    async def chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> NormalizedChatResponse: ...

    def stream_chat_completion(
        self,
        request: NormalizedChatRequest,
        provider: ResolvedProvider,
    ) -> AsyncIterator[NormalizedChatChunk]: ...

    async def create_embeddings(
        self,
        request: NormalizedEmbeddingRequest,
        provider: ResolvedProvider,
    ) -> NormalizedEmbeddingResponse: ...

    async def create_response(
        self,
        request: NormalizedResponsesRequest,
        provider: ResolvedProvider,
    ) -> NormalizedChatResponse: ...

    def stream_response(
        self,
        request: NormalizedResponsesRequest,
        provider: ResolvedProvider,
    ) -> AsyncIterator[NormalizedChatChunk]: ...
