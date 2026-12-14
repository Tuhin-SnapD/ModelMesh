"""Shared pytest fixtures and lightweight dependency doubles for API tests."""

import asyncio
from dataclasses import dataclass

from modelmesh_api.config import Settings


@dataclass
class FakeHealthyDependency:
    """Stub dependency whose ping always succeeds."""

    closed: bool = False

    async def ping(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


@dataclass
class FakeFailingDependency:
    """Stub dependency whose ping raises an error."""

    exc: Exception

    async def ping(self) -> None:
        raise self.exc

    async def close(self) -> None:
        return None


@dataclass
class FakeSlowDependency:
    """Stub dependency that exceeds readiness timeout."""

    delay_seconds: float

    async def ping(self) -> None:
        await asyncio.sleep(self.delay_seconds)

    async def close(self) -> None:
        return None


def build_test_settings(**overrides: object) -> Settings:
    """Build deterministic settings for unit tests with OTel disabled by default."""
    defaults: dict[str, object] = {
        "env": "test",
        "log_level": "INFO",
        "log_json": True,
        "otel_enabled": False,
        "readiness_timeout_seconds": 0.2,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]
