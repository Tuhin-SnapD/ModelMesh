"""Pydantic schemas for Milestone 1 control-plane management endpoints."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

SlugStr = str


class OrganizationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9-]+$")
    default_rpm: int = Field(default=600, gt=0, le=1_000_000)
    default_tpm: int = Field(default=1_000_000, gt=0, le=1_000_000_000)


class OrganizationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    status: Literal["active", "suspended"]
    default_rpm: int
    default_tpm: int
    created_at: datetime
    updated_at: datetime


class TeamCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9-]+$")


class TeamResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    name: str
    slug: str
    status: Literal["active", "suspended"]
    created_at: datetime
    updated_at: datetime


def _default_scopes() -> list[Literal["inference:execute", "org:admin"]]:
    return ["inference:execute"]


class ApiKeyCreate(BaseModel):
    organization_id: UUID | None = None
    team_id: UUID | None = None
    name: str = Field(min_length=1, max_length=128)
    scopes: list[Literal["inference:execute", "org:admin"]] = Field(
        default_factory=_default_scopes,
        min_length=1,
    )
    rate_limit_rpm: int | None = Field(default=None, gt=0)
    rate_limit_tpm: int | None = Field(default=None, gt=0)
    expires_at: datetime | None = None


class ApiKeyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    team_id: UUID | None
    name: str
    key_prefix: str
    scopes: list[str]
    status: Literal["active", "revoked", "expired"]
    rate_limit_rpm: int | None
    rate_limit_tpm: int | None
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    created_at: datetime


class ApiKeyCreatedResponse(ApiKeyResponse):
    api_key: str


class ProviderCreate(BaseModel):
    organization_id: UUID | None = None
    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9._-]+$")
    provider_type: Literal["openai", "anthropic", "ollama"]
    base_url: str = Field(min_length=1, max_length=512)
    api_key: str | None = Field(default=None, min_length=1, max_length=512)
    config_json: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=100, ge=0, le=10000)


class ProviderUpdate(BaseModel):
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    api_key: str | None = Field(default=None, min_length=1, max_length=512)
    config_json: dict[str, Any] | None = None
    priority: int | None = Field(default=None, ge=0, le=10000)
    status: Literal["active", "disabled"] | None = None


class ProviderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    name: str
    provider_type: Literal["openai", "anthropic", "ollama"]
    base_url: str
    has_api_key: bool
    config_json: dict[str, Any]
    priority: int
    status: Literal["active", "disabled"]
    created_at: datetime
    updated_at: datetime


class ModelCreate(BaseModel):
    organization_id: UUID | None = None
    provider_id: UUID
    public_model: str = Field(min_length=1, max_length=128)
    upstream_model: str = Field(min_length=1, max_length=128)
    capabilities: dict[str, Any] = Field(default_factory=lambda: {"streaming": True})
    input_cost_per_1m_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    output_cost_per_1m_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    weight: int = Field(default=100, gt=0, le=10000)
    is_enabled: bool = True


class ModelUpdate(BaseModel):
    upstream_model: str | None = Field(default=None, min_length=1, max_length=128)
    capabilities: dict[str, Any] | None = None
    input_cost_per_1m_usd: Decimal | None = Field(default=None, ge=Decimal("0"))
    output_cost_per_1m_usd: Decimal | None = Field(default=None, ge=Decimal("0"))
    weight: int | None = Field(default=None, gt=0, le=10000)
    is_enabled: bool | None = None


class ModelResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    provider_id: UUID
    public_model: str
    upstream_model: str
    capabilities: dict[str, Any]
    input_cost_per_1m_usd: Decimal
    output_cost_per_1m_usd: Decimal
    weight: int
    is_enabled: bool
    created_at: datetime
    updated_at: datetime


class RoutingPolicyUpsert(BaseModel):
    organization_id: UUID | None = None
    team_id: UUID | None = None
    name: str = Field(min_length=1, max_length=128)
    model_pattern: str = Field(default="*", min_length=1, max_length=128)
    strategy: Literal["cost", "latency", "balanced", "priority"] = "balanced"
    fallback_enabled: bool = True
    max_failover_attempts: int = Field(default=2, ge=0, le=5)
    weights_json: dict[str, float] = Field(
        default_factory=lambda: {"cost": 0.45, "latency": 0.45, "error": 0.10}
    )


class RoutingPolicyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    team_id: UUID | None
    name: str
    model_pattern: str
    strategy: Literal["cost", "latency", "balanced", "priority"]
    fallback_enabled: bool
    max_failover_attempts: int
    weights_json: dict[str, float]
    is_active: bool
    created_at: datetime
    updated_at: datetime


class BudgetCreate(BaseModel):
    organization_id: UUID | None = None
    team_id: UUID | None = None
    scope_type: Literal["organization", "team"]
    period: Literal["daily", "monthly"]
    period_start: datetime | None = None
    period_end: datetime | None = None
    limit_usd: Decimal = Field(gt=Decimal("0"))
    hard_limit: bool = True
    alert_threshold_pct: int = Field(default=80, ge=1, le=100)

    @model_validator(mode="after")
    def _validate_scope_and_window(self) -> "BudgetCreate":
        if self.scope_type == "organization" and self.team_id is not None:
            raise ValueError("team_id must be null when scope_type is 'organization'")
        if self.scope_type == "team" and self.team_id is None:
            raise ValueError("team_id is required when scope_type is 'team'")
        if (self.period_start is None) != (self.period_end is None):
            raise ValueError("period_start and period_end must both be provided or both omitted")
        if (
            self.period_start is not None
            and self.period_end is not None
            and self.period_end <= self.period_start
        ):
            raise ValueError("period_end must be greater than period_start")
        return self


class BudgetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    team_id: UUID | None
    scope_type: Literal["organization", "team"]
    period: Literal["daily", "monthly"]
    period_start: datetime
    period_end: datetime
    limit_usd: Decimal
    reserved_usd: Decimal
    spent_usd: Decimal
    hard_limit: bool
    alert_threshold_pct: int
    created_at: datetime
    updated_at: datetime


class UsageLedgerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    request_id: str
    trace_id: str | None
    organization_id: UUID
    team_id: UUID | None
    api_key_id: UUID
    provider_id: UUID | None
    model_id: UUID | None
    requested_model: str
    upstream_model: str | None
    routing_strategy: str
    is_streaming: bool
    status: str
    http_status: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: Decimal
    usage_estimated: bool
    latency_ms: int
    ttft_ms: int | None
    failover_attempts: int
    error_code: str | None
    created_at: datetime
