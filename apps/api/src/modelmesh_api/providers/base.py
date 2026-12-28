"""Shared HTTP classification, URL normalization, and SSE parsing utilities."""

from collections.abc import AsyncIterator

import httpx

from modelmesh_api.providers.schemas import (
    AdapterError,
    FinishReason,
    NonRetryableAdapterError,
    ProviderAuthAdapterError,
    RetryableAdapterError,
)


def build_endpoint_url(base_url: str, path_with_v1: str, path_without_v1: str) -> str:
    """Append endpoint path without duplicating a trailing /v1 segment."""
    clean = base_url.rstrip("/")
    if clean.endswith("/v1"):
        return f"{clean}{path_without_v1}"
    return f"{clean}{path_with_v1}"


def classify_http_error(status_code: int, provider_name: str) -> AdapterError:
    """Map upstream HTTP status codes to normalized adapter errors without leaking secrets."""
    if status_code in (401, 403):
        return ProviderAuthAdapterError(
            f"Upstream provider '{provider_name}' authentication failed ({status_code})."
        )
    if status_code == 429:
        return RetryableAdapterError(
            f"Upstream provider '{provider_name}' rate limited (429).",
            status_code=502,
            code="upstream_rate_limited",
        )
    if status_code in (400, 404, 422):
        return NonRetryableAdapterError(
            f"Upstream provider '{provider_name}' rejected request ({status_code}).",
            status_code=400 if status_code != 404 else 404,
            code="upstream_invalid_request",
        )
    if status_code == 504:
        return RetryableAdapterError(
            f"Upstream provider '{provider_name}' timed out (504).",
            status_code=504,
            code="upstream_timeout",
        )
    return RetryableAdapterError(
        f"Upstream provider '{provider_name}' returned status {status_code}.",
        status_code=502,
        code="provider_error",
    )


def classify_transport_error(exc: Exception, provider_name: str) -> AdapterError:
    """Map httpx transport/timeout errors to retryable adapter errors."""
    if isinstance(exc, httpx.TimeoutException):
        return RetryableAdapterError(
            f"Upstream provider '{provider_name}' timed out.",
            status_code=504,
            code="upstream_timeout",
        )
    return RetryableAdapterError(
        f"Upstream provider '{provider_name}' transport error ({type(exc).__name__}).",
        status_code=502,
        code="provider_unreachable",
    )


def normalize_finish_reason(raw: str | None) -> FinishReason:
    mapping: dict[str, FinishReason] = {
        "stop": "stop",
        "end_turn": "stop",
        "stop_sequence": "stop",
        "length": "length",
        "max_tokens": "length",
        "content_filter": "content_filter",
    }
    if raw is None:
        return "stop"
    return mapping.get(raw, "stop")


async def iter_sse_events(response: httpx.Response) -> AsyncIterator[tuple[str | None, str]]:
    """Yield (event_name, data_payload) pairs from an SSE response stream."""
    event_name: str | None = None
    data_lines: list[str] = []

    async for line in response.aiter_lines():
        if line == "":
            if data_lines:
                yield event_name, "\n".join(data_lines)
                event_name = None
                data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())

    if data_lines:
        yield event_name, "\n".join(data_lines)
