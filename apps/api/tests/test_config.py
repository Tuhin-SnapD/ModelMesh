"""Tests for ModelMesh API configuration."""

import pytest

from modelmesh_api.config import Settings


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.port == 8000
    assert settings.otel_service_name == "modelmesh-api"
    assert settings.postgres_port == 5433
    assert settings.database_url.startswith("postgresql+asyncpg://")
    assert "@localhost:5433/modelmesh" in settings.database_url
    assert settings.redis_url.startswith("redis://")
    assert settings.kafka_bootstrap_servers == "localhost:9092"
    assert settings.rate_limit_fail_open is False
    assert settings.allow_private_provider_urls is False
    assert settings.bootstrap_admin_token == ""
    assert settings.api_key_pepper == ""
    assert settings.encryption_key == ""


def test_settings_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODELMESH_ENV", "staging")
    monkeypatch.setenv("MODELMESH_PORT", "8080")
    monkeypatch.setenv("MODELMESH_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("POSTGRES_USER", "custom_user")
    monkeypatch.setenv("POSTGRES_PORT", "5434")

    settings = Settings(_env_file=None)
    assert settings.env == "staging"
    assert settings.port == 8080
    assert settings.log_level == "DEBUG"
    assert "@localhost:5434/modelmesh" in settings.database_url
    assert settings.database_url.startswith("postgresql+asyncpg://custom_user:")


def test_settings_explicit_database_url_overrides_postgres_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "MODELMESH_DATABASE_URL",
        "postgresql+asyncpg://app:pw@postgres:5432/modelmesh",
    )
    settings = Settings(_env_file=None)
    assert settings.database_url == "postgresql+asyncpg://app:pw@postgres:5432/modelmesh"
