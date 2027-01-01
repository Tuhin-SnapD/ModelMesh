"""Application settings loaded from environment variables."""

from functools import lru_cache
from urllib.parse import quote_plus

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration for the ModelMesh control plane API."""

    model_config = SettingsConfigDict(
        env_prefix="MODELMESH_",
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = Field(default="local", description="Deployment environment name")
    log_level: str = Field(default="INFO", description="Root logging level")
    log_json: bool = Field(default=True, description="Emit structured JSON logs")

    host: str = Field(default="0.0.0.0", description="HTTP bind host")
    port: int = Field(default=8000, ge=1, le=65535, description="HTTP bind port")

    postgres_user: str = Field(
        default="modelmesh",
        validation_alias=AliasChoices("MODELMESH_POSTGRES_USER", "POSTGRES_USER"),
    )
    postgres_password: str = Field(
        default="modelmesh_dev_password",
        validation_alias=AliasChoices("MODELMESH_POSTGRES_PASSWORD", "POSTGRES_PASSWORD"),
    )
    postgres_db: str = Field(
        default="modelmesh",
        validation_alias=AliasChoices("MODELMESH_POSTGRES_DB", "POSTGRES_DB"),
    )
    postgres_host: str = Field(
        default="localhost",
        validation_alias=AliasChoices("MODELMESH_POSTGRES_HOST", "POSTGRES_HOST"),
    )
    postgres_port: int = Field(
        default=5433,
        ge=1,
        le=65535,
        validation_alias=AliasChoices("MODELMESH_POSTGRES_PORT", "POSTGRES_PORT"),
    )
    database_url: str = Field(
        default="",
        description="Async SQLAlchemy PostgreSQL URL (derived from POSTGRES_* when unset)",
    )
    database_pool_size: int = Field(default=10, ge=1, le=100)
    database_max_overflow: int = Field(default=20, ge=0, le=100)
    database_echo: bool = Field(default=False)

    @model_validator(mode="after")
    def _assemble_database_url(self) -> "Settings":
        if not self.database_url:
            user = quote_plus(self.postgres_user)
            password = quote_plus(self.postgres_password)
            db = quote_plus(self.postgres_db)
            self.database_url = (
                f"postgresql+asyncpg://{user}:{password}@{self.postgres_host}:{self.postgres_port}/{db}"
            )
        return self

    redis_url: str = Field(
        default="redis://localhost:6379/0",
        description="Redis connection URL",
    )

    kafka_bootstrap_servers: str = Field(
        default="localhost:9092",
        description="Comma-separated Kafka bootstrap servers",
    )
    kafka_client_id: str = Field(
        default="modelmesh-api",
        description="Kafka client identifier",
    )
    kafka_request_timeout_ms: int = Field(default=3000, ge=500, le=30000)

    otel_enabled: bool = Field(default=True)
    otel_service_name: str = Field(default="modelmesh-api")
    otel_exporter_otlp_endpoint: str = Field(default="http://localhost:4317")

    readiness_timeout_seconds: float = Field(default=2.0, gt=0.1, le=30.0)

    # M1 Security, Routing, Rate-Limiting & Kafka Settings
    bootstrap_admin_token: str = Field(
        default="",
        description="Bootstrap platform admin Bearer token (empty disables bootstrap admin)",
    )
    api_key_pepper: str = Field(
        default="",
        description="HMAC-SHA256 pepper for API key hashing",
    )
    encryption_key: str = Field(
        default="",
        description="Base64-encoded 32-byte key for AES-256-GCM provider secret encryption",
    )
    rate_limit_fail_open: bool = Field(
        default=False,
        description="Fail open when Redis rate limiter is unavailable (default fail-closed)",
    )
    allow_private_provider_urls: bool = Field(
        default=False,
        description="Allow private/loopback provider base URLs (explicit opt-in)",
    )
    provider_timeout_seconds: float = Field(default=30.0, gt=0.5, le=300.0)
    circuit_breaker_failure_threshold: int = Field(default=5, ge=1, le=100)
    circuit_breaker_recovery_seconds: int = Field(default=30, ge=1, le=3600)
    kafka_enabled: bool = Field(default=True)
    kafka_requests_topic: str = Field(default="modelmesh.inference.requests.v1")
    kafka_usage_topic: str = Field(default="modelmesh.usage.recorded.v1")
    kafka_guardrails_topic: str = Field(default="modelmesh.guardrail.events.v1")

    # M2 Cache, Embeddings & Webhook Outbox Settings
    cache_enabled: bool = Field(
        default=True,
        description="Enable Redis exact-match inference cache when routing policy opts in",
    )
    cache_default_ttl_seconds: int = Field(default=300, ge=1, le=86400)
    max_embedding_batch_size: int = Field(default=64, ge=1, le=2048)
    webhook_enabled: bool = Field(default=True)
    webhook_timeout_seconds: float = Field(default=5.0, gt=0.5, le=60.0)
    webhook_max_concurrency: int = Field(default=5, ge=1, le=50)
    webhook_max_attempts: int = Field(default=3, ge=1, le=10)
    webhook_retry_base_seconds: float = Field(default=2.0, gt=0.1, le=300.0)
    webhook_poll_interval_seconds: float = Field(default=2.0, gt=0.2, le=60.0)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
