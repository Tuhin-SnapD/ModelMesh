"""FastAPI application factory and lifespan management."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import structlog
from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

from modelmesh_api import __version__
from modelmesh_api.admin_routes import admin_router
from modelmesh_api.cache import InferenceCache
from modelmesh_api.config import Settings, get_settings
from modelmesh_api.data_routes import data_router
from modelmesh_api.db import DatabaseManager
from modelmesh_api.errors import register_exception_handlers
from modelmesh_api.events import EventPublisher, KafkaEventPublisher
from modelmesh_api.health import Pingable
from modelmesh_api.messaging import KafkaManager, RedisManager
from modelmesh_api.middleware import CorrelationAndMetricsMiddleware
from modelmesh_api.resilience import CircuitBreakerStore, LatencyTracker, RedisRateLimiter
from modelmesh_api.routes import router
from modelmesh_api.webhooks import WebhookDispatcher
from modelmesh_common.logging import configure_logging
from modelmesh_common.telemetry import configure_telemetry, shutdown_telemetry

logger = structlog.get_logger(__name__)
_INSTRUMENTED_GLOBAL = False


def _configure_backend_instrumentation(db: DatabaseManager, settings: Settings) -> None:
    global _INSTRUMENTED_GLOBAL
    if not settings.otel_enabled or _INSTRUMENTED_GLOBAL:
        return

    SQLAlchemyInstrumentor().instrument(engine=db.engine.sync_engine)  # type: ignore[no-untyped-call]
    RedisInstrumentor().instrument()  # type: ignore[no-untyped-call]
    _INSTRUMENTED_GLOBAL = True


def create_app(
    settings: Settings | None = None,
    *,
    db_manager: Pingable | None = None,
    redis_manager: Pingable | None = None,
    kafka_manager: Pingable | None = None,
    http_client: httpx.AsyncClient | None = None,
    event_publisher: EventPublisher | None = None,
) -> FastAPI:
    """Construct and configure the ModelMesh FastAPI application."""
    resolved_settings = settings or get_settings()

    configure_logging(
        log_level=resolved_settings.log_level,
        json_logs=resolved_settings.log_json,
    )
    tracer_provider = configure_telemetry(
        service_name=resolved_settings.otel_service_name,
        environment=resolved_settings.env,
        otlp_endpoint=resolved_settings.otel_exporter_otlp_endpoint,
        enabled=resolved_settings.otel_enabled,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        db = db_manager or DatabaseManager(resolved_settings)
        redis = redis_manager or RedisManager(resolved_settings)
        kafka = kafka_manager or KafkaManager(resolved_settings)
        owned_http = http_client is None
        client = http_client or httpx.AsyncClient(
            timeout=resolved_settings.provider_timeout_seconds,
            follow_redirects=False,
        )
        publisher: EventPublisher = event_publisher or KafkaEventPublisher(resolved_settings)
        await publisher.start()

        redis_client = getattr(redis, "client", None)
        application.state.settings = resolved_settings
        application.state.db = db
        application.state.redis = redis
        application.state.kafka = kafka
        application.state.http_client = client
        application.state.event_publisher = publisher
        application.state.rate_limiter = RedisRateLimiter(
            redis_client,  # type: ignore[arg-type]
            fail_open=resolved_settings.rate_limit_fail_open,
        )
        application.state.circuit_breakers = CircuitBreakerStore(
            redis_client,  # type: ignore[arg-type]
            failure_threshold=resolved_settings.circuit_breaker_failure_threshold,
            recovery_seconds=resolved_settings.circuit_breaker_recovery_seconds,
        )
        application.state.latency_tracker = LatencyTracker(
            redis_client  # type: ignore[arg-type]
        )
        application.state.inference_cache = (
            InferenceCache(redis_client) if redis_client is not None else None
        )
        webhook_dispatcher = WebhookDispatcher(resolved_settings, client)
        application.state.webhook_dispatcher = webhook_dispatcher

        webhook_task: asyncio.Task[None] | None = None
        if resolved_settings.webhook_enabled and isinstance(db, DatabaseManager):
            stop_event = asyncio.Event()

            async def _webhook_worker() -> None:
                while not stop_event.is_set():
                    try:
                        await webhook_dispatcher.dispatch_due_deliveries(db.session_factory)
                    except Exception as exc:
                        logger.warning(
                            "webhook_dispatcher_tick_failed",
                            error_type=type(exc).__name__,
                        )
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(
                            stop_event.wait(),
                            timeout=resolved_settings.webhook_poll_interval_seconds,
                        )

            webhook_task = asyncio.create_task(_webhook_worker())

        if isinstance(db, DatabaseManager):
            _configure_backend_instrumentation(db, resolved_settings)

        logger.info(
            "modelmesh_api_started",
            env=resolved_settings.env,
            port=resolved_settings.port,
            otel_enabled=resolved_settings.otel_enabled,
        )
        try:
            yield
        finally:
            if webhook_task is not None:
                stop_event.set()
                webhook_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await webhook_task
            await publisher.close()
            if owned_http:
                await client.aclose()
            for manager_name, manager in (
                ("kafka", kafka),
                ("redis", redis),
                ("postgres", db),
            ):
                close_fn = getattr(manager, "close", None)
                if callable(close_fn):
                    try:
                        await close_fn()
                    except Exception as exc:
                        logger.warning(
                            "dependency_close_failed",
                            dependency=manager_name,
                            error_type=type(exc).__name__,
                        )
            shutdown_telemetry(tracer_provider)
            logger.info("modelmesh_api_stopped")

    app = FastAPI(
        title="ModelMesh Control Plane API",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    register_exception_handlers(app)
    app.add_middleware(CorrelationAndMetricsMiddleware)
    app.include_router(router)
    app.include_router(admin_router)
    app.include_router(data_router)
    if resolved_settings.otel_enabled:
        FastAPIInstrumentor.instrument_app(
            app,
            excluded_urls="/health/live,/health/ready,/metrics",
        )
    return app
