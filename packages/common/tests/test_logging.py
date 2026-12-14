"""Tests for structured JSON logging, redaction, and trace context injection."""

import json
import logging

import pytest
import structlog
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from modelmesh_common.logging import REDACTED, configure_logging


def test_json_logging_redacts_secrets_and_includes_correlation_and_trace(
    capsys: pytest.CaptureFixture[str],
) -> None:
    provider = TracerProvider()
    trace.set_tracer_provider(provider)
    tracer = trace.get_tracer("test-tracer")

    configure_logging(log_level="INFO", json_logs=True)
    log = structlog.get_logger("modelmesh.test")

    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(request_id="req-12345")

    try:
        with tracer.start_as_current_span("test-span"):
            log.info(
                "inference_check",
                api_key="sk-secret-value",
                prompt="top secret prompt text",
                nested={"authorization": "Bearer abc", "safe": "ok"},
                items=[{"token": "tok-1"}, {"model": "gpt-test"}],
            )
    finally:
        structlog.contextvars.clear_contextvars()
        logging.getLogger().handlers.clear()
        provider.shutdown()

    captured = capsys.readouterr().out.strip().splitlines()
    assert captured, "Expected JSON log line on stdout"
    record = json.loads(captured[-1])

    assert record["event"] == "inference_check"
    assert record["request_id"] == "req-12345"
    assert len(record["trace_id"]) == 32
    assert len(record["span_id"]) == 16
    assert record["api_key"] == REDACTED
    assert record["prompt"] == REDACTED
    assert record["nested"] == {"authorization": REDACTED, "safe": "ok"}
    assert record["items"] == [{"token": REDACTED}, {"model": "gpt-test"}]
