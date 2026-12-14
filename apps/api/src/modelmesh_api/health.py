"""Health and readiness probe evaluation."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

import structlog
from pydantic import BaseModel

logger = structlog.get_logger(__name__)


class Pingable(Protocol):
    """Protocol for infrastructure dependencies supporting async ping probes."""

    async def ping(self) -> None: ...


class DependencyStatus(BaseModel):
    """Status of a single critical infrastructure dependency."""

    status: str
    latency_ms: float
    error: str | None = None


class ReadinessResponse(BaseModel):
    """Structured readiness response across critical dependencies."""

    status: str
    checks: dict[str, DependencyStatus]


class LivenessResponse(BaseModel):
    """Structured liveness response independent of external infrastructure."""

    status: str
    service: str


async def _probe_dependency(
    name: str,
    probe: Callable[[], Awaitable[None]],
    timeout_seconds: float,
) -> tuple[str, DependencyStatus]:
    start = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_seconds):
            await probe()
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return name, DependencyStatus(status="ok", latency_ms=elapsed_ms)
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        logger.warning(
            "readiness_dependency_failed",
            dependency=name,
            error_type=type(exc).__name__,
            latency_ms=elapsed_ms,
        )
        return name, DependencyStatus(
            status="error",
            latency_ms=elapsed_ms,
            error=type(exc).__name__,
        )


async def evaluate_readiness(
    dependencies: dict[str, Pingable],
    *,
    timeout_seconds: float,
) -> ReadinessResponse:
    """Run all critical dependency readiness checks concurrently."""
    results = await asyncio.gather(
        *(
            _probe_dependency(name, dep.ping, timeout_seconds)
            for name, dep in dependencies.items()
        )
    )
    checks = dict(results)
    overall = "ok" if all(item.status == "ok" for item in checks.values()) else "degraded"
    return ReadinessResponse(status=overall, checks=checks)
