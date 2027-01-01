"""SQLAlchemy ORM models for Milestone 1 core inference control plane."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from modelmesh_common.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


class TimestampMixin:
    """Standard UTC creation and update timestamps."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


class Organization(TimestampMixin, Base):
    """Top-level tenant entity."""

    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'suspended')", name="status_valid"),
        CheckConstraint("default_rpm > 0", name="default_rpm_positive"),
        CheckConstraint("default_tpm > 0", name="default_tpm_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    default_rpm: Mapped[int] = mapped_column(Integer, nullable=False, default=600)
    default_tpm: Mapped[int] = mapped_column(Integer, nullable=False, default=1_000_000)

    teams: Mapped[list["Team"]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )
    providers: Mapped[list["Provider"]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )


class Team(TimestampMixin, Base):
    """Optional organizational sub-tenant for budgets and routing policies."""

    __tablename__ = "teams"
    __table_args__ = (
        UniqueConstraint("organization_id", "slug"),
        CheckConstraint("status IN ('active', 'suspended')", name="status_valid"),
        Index("ix_teams_org_status", "organization_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")

    organization: Mapped[Organization] = relationship(back_populates="teams")


class ApiKey(TimestampMixin, Base):
    """Hashed tenant API key with optional team scope and rate overrides."""

    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'revoked', 'expired')", name="status_valid"),
        CheckConstraint(
            "rate_limit_rpm IS NULL OR rate_limit_rpm > 0",
            name="rate_limit_rpm_positive",
        ),
        CheckConstraint(
            "rate_limit_tpm IS NULL OR rate_limit_tpm > 0",
            name="rate_limit_tpm_positive",
        ),
        Index("ix_api_keys_org_status", "organization_id", "status"),
        Index("ix_api_keys_prefix", "key_prefix"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("teams.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(20), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    scopes: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    rate_limit_rpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rate_limit_tpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Provider(TimestampMixin, Base):
    """Organization-owned upstream inference provider configuration."""

    __tablename__ = "providers"
    __table_args__ = (
        UniqueConstraint("organization_id", "name"),
        CheckConstraint(
            "provider_type IN ('openai', 'anthropic', 'ollama')",
            name="provider_type_valid",
        ),
        CheckConstraint("priority >= 0", name="priority_non_negative"),
        CheckConstraint("status IN ('active', 'disabled')", name="status_valid"),
        Index("ix_providers_org_status_type", "organization_id", "status", "provider_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(24), nullable=False)
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    encrypted_api_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")

    organization: Mapped[Organization] = relationship(back_populates="providers")
    models: Mapped[list["ModelCatalog"]] = relationship(
        back_populates="provider", cascade="all, delete-orphan"
    )


class ModelCatalog(TimestampMixin, Base):
    """Organization-owned logical model mapping to a specific upstream provider."""

    __tablename__ = "models"
    __table_args__ = (
        UniqueConstraint("organization_id", "provider_id", "public_model"),
        CheckConstraint("input_cost_per_1m_usd >= 0", name="input_cost_non_negative"),
        CheckConstraint("output_cost_per_1m_usd >= 0", name="output_cost_non_negative"),
        CheckConstraint("weight > 0", name="weight_positive"),
        Index("ix_models_org_public_enabled", "organization_id", "public_model", "is_enabled"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("providers.id", ondelete="CASCADE"),
        nullable=False,
    )
    public_model: Mapped[str] = mapped_column(String(128), nullable=False)
    upstream_model: Mapped[str] = mapped_column(String(128), nullable=False)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    input_cost_per_1m_usd: Mapped[Decimal] = mapped_column(
        Numeric(18, 8), nullable=False, default=Decimal("0")
    )
    output_cost_per_1m_usd: Mapped[Decimal] = mapped_column(
        Numeric(18, 8), nullable=False, default=Decimal("0")
    )
    weight: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    provider: Mapped[Provider] = relationship(back_populates="models")


class RoutingPolicy(TimestampMixin, Base):
    """Per-organization or per-team routing strategy and failover configuration."""

    __tablename__ = "routing_policies"
    __table_args__ = (
        CheckConstraint(
            "strategy IN ('cost', 'latency', 'balanced', 'priority')",
            name="strategy_valid",
        ),
        CheckConstraint(
            "max_failover_attempts >= 0 AND max_failover_attempts <= 5",
            name="max_failover_range",
        ),
        CheckConstraint(
            "cache_ttl_seconds > 0 AND cache_ttl_seconds <= 86400",
            name="cache_ttl_range",
        ),
        Index(
            "uq_routing_policy_org_pattern",
            "organization_id",
            "model_pattern",
            unique=True,
            postgresql_where=text("team_id IS NULL AND is_active = true"),
        ),
        Index(
            "uq_routing_policy_team_pattern",
            "organization_id",
            "team_id",
            "model_pattern",
            unique=True,
            postgresql_where=text("team_id IS NOT NULL AND is_active = true"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("teams.id", ondelete="CASCADE"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    model_pattern: Mapped[str] = mapped_column(String(128), nullable=False, default="*")
    strategy: Mapped[str] = mapped_column(String(24), nullable=False, default="balanced")
    fallback_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_failover_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    weights_json: Mapped[dict[str, float]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {"cost": 0.45, "latency": 0.45, "error": 0.10},
    )
    cache_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cache_ttl_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Budget(TimestampMixin, Base):
    """Organization or team spending cap with concurrency-safe reservation tracking."""

    __tablename__ = "budgets"
    __table_args__ = (
        CheckConstraint("scope_type IN ('organization', 'team')", name="scope_type_valid"),
        CheckConstraint("period IN ('daily', 'monthly')", name="period_valid"),
        CheckConstraint("limit_usd > 0", name="limit_usd_positive"),
        CheckConstraint("reserved_usd >= 0", name="reserved_usd_non_negative"),
        CheckConstraint("spent_usd >= 0", name="spent_usd_non_negative"),
        CheckConstraint(
            "alert_threshold_pct >= 1 AND alert_threshold_pct <= 100",
            name="alert_threshold_range",
        ),
        CheckConstraint(
            "(scope_type = 'organization' AND team_id IS NULL) OR "
            "(scope_type = 'team' AND team_id IS NOT NULL)",
            name="scope_team_consistency",
        ),
        CheckConstraint("period_end > period_start", name="period_bounds_valid"),
        Index(
            "uq_budgets_org_period",
            "organization_id",
            "period",
            "period_start",
            unique=True,
            postgresql_where=text("team_id IS NULL"),
        ),
        Index(
            "uq_budgets_team_period",
            "organization_id",
            "team_id",
            "period",
            "period_start",
            unique=True,
            postgresql_where=text("team_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("teams.id", ondelete="CASCADE"),
        nullable=True,
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    limit_usd: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    reserved_usd: Mapped[Decimal] = mapped_column(
        Numeric(18, 8), nullable=False, default=Decimal("0")
    )
    spent_usd: Mapped[Decimal] = mapped_column(
        Numeric(18, 8), nullable=False, default=Decimal("0")
    )
    hard_limit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    alert_threshold_pct: Mapped[int] = mapped_column(Integer, nullable=False, default=80)


class UsageLedger(Base):
    """Immutable append-only inference usage and settlement ledger."""

    __tablename__ = "usage_ledger"
    __table_args__ = (
        CheckConstraint(
            "status IN ('succeeded', 'failed', 'rate_limited', 'budget_exceeded')",
            name="status_valid",
        ),
        CheckConstraint(
            "endpoint_type IN ('chat_completions', 'embeddings', 'responses')",
            name="endpoint_type_valid",
        ),
        CheckConstraint(
            "guardrail_action IN ('none', 'audit', 'redact', 'block')",
            name="guardrail_action_valid",
        ),
        CheckConstraint("prompt_tokens >= 0", name="prompt_tokens_non_negative"),
        CheckConstraint("completion_tokens >= 0", name="completion_tokens_non_negative"),
        CheckConstraint("total_tokens >= 0", name="total_tokens_non_negative"),
        CheckConstraint("cost_usd >= 0", name="cost_usd_non_negative"),
        CheckConstraint("latency_ms >= 0", name="latency_ms_non_negative"),
        CheckConstraint("ttft_ms IS NULL OR ttft_ms >= 0", name="ttft_ms_non_negative"),
        CheckConstraint("failover_attempts >= 0", name="failover_attempts_non_negative"),
        Index("ix_usage_ledger_org_created", "organization_id", "created_at"),
        Index("ix_usage_ledger_org_team_created", "organization_id", "team_id", "created_at"),
        Index(
            "ix_usage_ledger_org_endpoint_created",
            "organization_id",
            "endpoint_type",
            "created_at",
        ),
        Index("ix_usage_ledger_key_created", "api_key_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("teams.id", ondelete="RESTRICT"),
        nullable=True,
    )
    api_key_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_keys.id", ondelete="RESTRICT"),
        nullable=False,
    )
    provider_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("providers.id", ondelete="SET NULL"),
        nullable=True,
    )
    model_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("models.id", ondelete="SET NULL"),
        nullable=True,
    )
    requested_model: Mapped[str] = mapped_column(String(128), nullable=False)
    upstream_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    routing_strategy: Mapped[str] = mapped_column(String(24), nullable=False)
    endpoint_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="chat_completions"
    )
    is_streaming: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    guardrail_action: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    http_status: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(18, 8), nullable=False, default=Decimal("0")
    )
    usage_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failover_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )


class GuardrailPolicy(TimestampMixin, Base):
    """Per-organization or per-team deterministic prompt/output guardrail rules."""

    __tablename__ = "guardrail_policies"
    __table_args__ = (
        CheckConstraint("mode IN ('audit', 'redact', 'block')", name="mode_valid"),
        Index(
            "uq_guardrail_policy_org_active",
            "organization_id",
            unique=True,
            postgresql_where=text("team_id IS NULL AND is_active = true"),
        ),
        Index(
            "uq_guardrail_policy_team_active",
            "organization_id",
            "team_id",
            unique=True,
            postgresql_where=text("team_id IS NOT NULL AND is_active = true"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("teams.id", ondelete="CASCADE"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="audit")
    apply_to_output: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rules_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class GuardrailEvent(Base):
    """Append-only metadata audit record for triggered guardrail detectors."""

    __tablename__ = "guardrail_events"
    __table_args__ = (
        CheckConstraint("direction IN ('input', 'output')", name="direction_valid"),
        CheckConstraint("action_taken IN ('audit', 'redact', 'block')", name="action_taken_valid"),
        CheckConstraint("match_count >= 1", name="match_count_positive"),
        Index("ix_guardrail_events_org_created", "organization_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("teams.id", ondelete="RESTRICT"),
        nullable=True,
    )
    policy_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("guardrail_policies.id", ondelete="SET NULL"),
        nullable=True,
    )
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    rule_code: Mapped[str] = mapped_column(String(64), nullable=False)
    action_taken: Mapped[str] = mapped_column(String(16), nullable=False)
    match_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )


class WebhookEndpoint(TimestampMixin, Base):
    """Tenant-owned signed webhook endpoint configuration."""

    __tablename__ = "webhook_endpoints"
    __table_args__ = (
        UniqueConstraint("organization_id", "name"),
        Index("ix_webhook_endpoints_org_enabled", "organization_id", "is_enabled"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    encrypted_secret: Mapped[str] = mapped_column(Text, nullable=False)
    subscribed_events: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class BudgetAlertState(Base):
    """Deduplication marker ensuring at-most-once alert emission per budget window."""

    __tablename__ = "budget_alert_states"
    __table_args__ = (
        CheckConstraint("alert_level IN ('threshold', 'exhausted')", name="alert_level_valid"),
        UniqueConstraint("budget_id", "period_start", "alert_level"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    budget_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("budgets.id", ondelete="CASCADE"),
        nullable=False,
    )
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    alert_level: Mapped[str] = mapped_column(String(24), nullable=False)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )


class WebhookDelivery(TimestampMixin, Base):
    """Persisted webhook delivery outbox with bounded retries and idempotency."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'succeeded', 'failed')", name="status_valid"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        UniqueConstraint("webhook_endpoint_id", "idempotency_key"),
        Index("ix_webhook_deliveries_org_created", "organization_id", "created_at"),
        Index(
            "ix_webhook_deliveries_pending",
            "status",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    webhook_endpoint_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("webhook_endpoints.id", ondelete="CASCADE"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(256), nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
