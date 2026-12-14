"""Core Milestone 0 endpoints: liveness, readiness, and Prometheus metrics."""

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from modelmesh_api.health import (
    LivenessResponse,
    Pingable,
    ReadinessResponse,
    evaluate_readiness,
)
from modelmesh_api.middleware import METRICS_REGISTRY

router = APIRouter()


@router.get(
    "/health/live",
    response_model=LivenessResponse,
    tags=["health"],
    summary="Liveness probe",
)
async def health_live(request: Request) -> LivenessResponse:
    """Verify the API process is alive without querying external dependencies."""
    service_name: str = request.app.state.settings.otel_service_name
    return LivenessResponse(status="ok", service=service_name)


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    tags=["health"],
    summary="Readiness probe",
)
async def health_ready(request: Request) -> JSONResponse:
    """Verify critical infrastructure dependencies are reachable."""
    dependencies: dict[str, Pingable] = {
        "postgres": request.app.state.db,
        "redis": request.app.state.redis,
        "kafka": request.app.state.kafka,
    }
    timeout_seconds: float = request.app.state.settings.readiness_timeout_seconds
    result = await evaluate_readiness(dependencies, timeout_seconds=timeout_seconds)
    http_status = (
        status.HTTP_200_OK
        if result.status == "ok"
        else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    return JSONResponse(status_code=http_status, content=result.model_dump())


@router.get(
    "/metrics",
    tags=["observability"],
    summary="Prometheus metrics endpoint",
)
async def metrics() -> Response:
    """Expose Prometheus-compatible metrics."""
    payload = generate_latest(METRICS_REGISTRY)
    return Response(content=payload, media_type=CONTENT_TYPE_LATEST)
