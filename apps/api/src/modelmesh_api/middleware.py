"""ASGI middleware for request correlation IDs and Prometheus HTTP metrics."""

import time
import uuid

import structlog
from prometheus_client import CollectorRegistry, Counter, Histogram
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "x-request-id"

METRICS_REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS_TOTAL = Counter(
    "modelmesh_http_requests_total",
    "Total HTTP requests handled by ModelMesh API",
    labelnames=("method", "path", "status"),
    registry=METRICS_REGISTRY,
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "modelmesh_http_request_duration_seconds",
    "HTTP request duration in seconds",
    labelnames=("method", "path"),
    registry=METRICS_REGISTRY,
)

INFERENCE_REQUESTS_TOTAL = Counter(
    "modelmesh_inference_requests_total",
    "Total inference requests processed by ModelMesh",
    labelnames=("provider_type", "routing_strategy", "status", "streaming"),
    registry=METRICS_REGISTRY,
)

INFERENCE_TOKENS_TOTAL = Counter(
    "modelmesh_inference_tokens_total",
    "Total inference tokens accounted by ModelMesh",
    labelnames=("provider_type", "token_type"),
    registry=METRICS_REGISTRY,
)

PROVIDER_FAILOVERS_TOTAL = Counter(
    "modelmesh_provider_failovers_total",
    "Total upstream provider failover attempts",
    labelnames=("provider_type",),
    registry=METRICS_REGISTRY,
)

KAFKA_PUBLISH_FAILURES_TOTAL = Counter(
    "modelmesh_kafka_publish_failures_total",
    "Total failed Kafka event publish attempts",
    labelnames=("topic",),
    registry=METRICS_REGISTRY,
)

CACHE_OPERATIONS_TOTAL = Counter(
    "modelmesh_cache_operations_total",
    "Total inference cache lookup outcomes",
    labelnames=("endpoint_type", "outcome"),
    registry=METRICS_REGISTRY,
)

GUARDRAIL_EVENTS_TOTAL = Counter(
    "modelmesh_guardrail_events_total",
    "Total guardrail rule matches executed",
    labelnames=("direction", "action_taken", "rule_code"),
    registry=METRICS_REGISTRY,
)

WEBHOOK_DELIVERIES_TOTAL = Counter(
    "modelmesh_webhook_deliveries_total",
    "Total webhook delivery outbox outcomes",
    labelnames=("event_type", "status"),
    registry=METRICS_REGISTRY,
)


def _extract_request_id(scope: Scope) -> str:
    headers: list[tuple[bytes, bytes]] = list(scope.get("headers", []))
    for raw_name, raw_value in headers:
        if raw_name.lower() == REQUEST_ID_HEADER.encode("latin-1"):
            candidate = raw_value.decode("latin-1", errors="ignore").strip()
            if candidate and len(candidate) <= 128:
                return candidate
    return uuid.uuid4().hex


class CorrelationAndMetricsMiddleware:
    """Binds X-Request-ID to structlog contextvars and records Prometheus metrics."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _extract_request_id(scope)
        method = str(scope.get("method", "UNKNOWN"))
        path = str(scope.get("path", "/"))
        start = time.perf_counter()
        status_code = 500

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            route = scope.get("route")
            route_path = getattr(route, "path", path)
            duration = time.perf_counter() - start
            HTTP_REQUESTS_TOTAL.labels(
                method=method,
                path=route_path,
                status=str(status_code),
            ).inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(
                method=method,
                path=route_path,
            ).observe(duration)
            structlog.contextvars.clear_contextvars()
