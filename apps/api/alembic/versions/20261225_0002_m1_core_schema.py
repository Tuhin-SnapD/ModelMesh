"""Milestone 1 core schema: tenancy, API keys, registry, routing, budgets, ledger.

Revision ID: 20261225_0002
Revises: 20261215_0001
Create Date: 2026-12-25 16:40:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261225_0002"
down_revision: str | Sequence[str] | None = "20261215_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create Milestone 1 core inference platform tables."""
    op.create_table(
        "organizations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("default_rpm", sa.Integer(), nullable=False),
        sa.Column("default_tpm", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("default_rpm > 0", name=op.f("ck_organizations_default_rpm_positive")),
        sa.CheckConstraint("default_tpm > 0", name=op.f("ck_organizations_default_tpm_positive")),
        sa.CheckConstraint(
            "status IN ('active', 'suspended')",
            name=op.f("ck_organizations_status_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizations")),
        sa.UniqueConstraint("slug", name=op.f("uq_organizations_slug")),
    )

    op.create_table(
        "teams",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("status IN ('active', 'suspended')", name=op.f("ck_teams_status_valid")),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_teams_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_teams")),
        sa.UniqueConstraint("organization_id", "slug", name=op.f("uq_teams_organization_id")),
    )
    op.create_index("ix_teams_org_status", "teams", ["organization_id", "status"], unique=False)

    op.create_table(
        "api_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("key_prefix", sa.String(length=20), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("scopes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("rate_limit_rpm", sa.Integer(), nullable=True),
        sa.Column("rate_limit_tpm", sa.Integer(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "rate_limit_rpm IS NULL OR rate_limit_rpm > 0",
            name=op.f("ck_api_keys_rate_limit_rpm_positive"),
        ),
        sa.CheckConstraint(
            "rate_limit_tpm IS NULL OR rate_limit_tpm > 0",
            name=op.f("ck_api_keys_rate_limit_tpm_positive"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'revoked', 'expired')",
            name=op.f("ck_api_keys_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_api_keys_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name=op.f("fk_api_keys_team_id_teams"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_keys")),
        sa.UniqueConstraint("key_hash", name=op.f("uq_api_keys_key_hash")),
    )
    op.create_index(
        "ix_api_keys_org_status", "api_keys", ["organization_id", "status"], unique=False
    )
    op.create_index("ix_api_keys_prefix", "api_keys", ["key_prefix"], unique=False)

    op.create_table(
        "providers",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("provider_type", sa.String(length=24), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("encrypted_api_key", sa.Text(), nullable=True),
        sa.Column("config_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("priority >= 0", name=op.f("ck_providers_priority_non_negative")),
        sa.CheckConstraint(
            "provider_type IN ('openai', 'anthropic', 'ollama')",
            name=op.f("ck_providers_provider_type_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')",
            name=op.f("ck_providers_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_providers_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_providers")),
        sa.UniqueConstraint("organization_id", "name", name=op.f("uq_providers_organization_id")),
    )
    op.create_index(
        "ix_providers_org_status_type",
        "providers",
        ["organization_id", "status", "provider_type"],
        unique=False,
    )

    op.create_table(
        "models",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("public_model", sa.String(length=128), nullable=False),
        sa.Column("upstream_model", sa.String(length=128), nullable=False),
        sa.Column("capabilities", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("input_cost_per_1m_usd", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("output_cost_per_1m_usd", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("weight", sa.Integer(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "input_cost_per_1m_usd >= 0",
            name=op.f("ck_models_input_cost_non_negative"),
        ),
        sa.CheckConstraint(
            "output_cost_per_1m_usd >= 0",
            name=op.f("ck_models_output_cost_non_negative"),
        ),
        sa.CheckConstraint("weight > 0", name=op.f("ck_models_weight_positive")),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_models_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["providers.id"],
            name=op.f("fk_models_provider_id_providers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_models")),
        sa.UniqueConstraint(
            "organization_id",
            "provider_id",
            "public_model",
            name=op.f("uq_models_organization_id"),
        ),
    )
    op.create_index(
        "ix_models_org_public_enabled",
        "models",
        ["organization_id", "public_model", "is_enabled"],
        unique=False,
    )

    op.create_table(
        "routing_policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("model_pattern", sa.String(length=128), nullable=False),
        sa.Column("strategy", sa.String(length=24), nullable=False),
        sa.Column("fallback_enabled", sa.Boolean(), nullable=False),
        sa.Column("max_failover_attempts", sa.Integer(), nullable=False),
        sa.Column("weights_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "max_failover_attempts >= 0 AND max_failover_attempts <= 5",
            name=op.f("ck_routing_policies_max_failover_range"),
        ),
        sa.CheckConstraint(
            "strategy IN ('cost', 'latency', 'balanced', 'priority')",
            name=op.f("ck_routing_policies_strategy_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_routing_policies_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name=op.f("fk_routing_policies_team_id_teams"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_routing_policies")),
    )
    op.create_index(
        "uq_routing_policy_org_pattern",
        "routing_policies",
        ["organization_id", "model_pattern"],
        unique=True,
        postgresql_where=sa.text("team_id IS NULL AND is_active = true"),
    )
    op.create_index(
        "uq_routing_policy_team_pattern",
        "routing_policies",
        ["organization_id", "team_id", "model_pattern"],
        unique=True,
        postgresql_where=sa.text("team_id IS NOT NULL AND is_active = true"),
    )

    op.create_table(
        "budgets",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("scope_type", sa.String(length=16), nullable=False),
        sa.Column("period", sa.String(length=16), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("limit_usd", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("reserved_usd", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("spent_usd", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("hard_limit", sa.Boolean(), nullable=False),
        sa.Column("alert_threshold_pct", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "alert_threshold_pct >= 1 AND alert_threshold_pct <= 100",
            name=op.f("ck_budgets_alert_threshold_range"),
        ),
        sa.CheckConstraint("limit_usd > 0", name=op.f("ck_budgets_limit_usd_positive")),
        sa.CheckConstraint(
            "period_end > period_start", name=op.f("ck_budgets_period_bounds_valid")
        ),
        sa.CheckConstraint(
            "period IN ('daily', 'monthly')",
            name=op.f("ck_budgets_period_valid"),
        ),
        sa.CheckConstraint("reserved_usd >= 0", name=op.f("ck_budgets_reserved_usd_non_negative")),
        sa.CheckConstraint(
            "(scope_type = 'organization' AND team_id IS NULL) OR "
            "(scope_type = 'team' AND team_id IS NOT NULL)",
            name=op.f("ck_budgets_scope_team_consistency"),
        ),
        sa.CheckConstraint(
            "scope_type IN ('organization', 'team')",
            name=op.f("ck_budgets_scope_type_valid"),
        ),
        sa.CheckConstraint("spent_usd >= 0", name=op.f("ck_budgets_spent_usd_non_negative")),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_budgets_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name=op.f("fk_budgets_team_id_teams"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_budgets")),
    )
    op.create_index(
        "uq_budgets_org_period",
        "budgets",
        ["organization_id", "period", "period_start"],
        unique=True,
        postgresql_where=sa.text("team_id IS NULL"),
    )
    op.create_index(
        "uq_budgets_team_period",
        "budgets",
        ["organization_id", "team_id", "period", "period_start"],
        unique=True,
        postgresql_where=sa.text("team_id IS NOT NULL"),
    )

    op.create_table(
        "usage_ledger",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("trace_id", sa.String(length=32), nullable=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("api_key_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("model_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("requested_model", sa.String(length=128), nullable=False),
        sa.Column("upstream_model", sa.String(length=128), nullable=True),
        sa.Column("routing_strategy", sa.String(length=24), nullable=False),
        sa.Column("is_streaming", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("total_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("usage_estimated", sa.Boolean(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("ttft_ms", sa.Integer(), nullable=True),
        sa.Column("failover_attempts", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "completion_tokens >= 0",
            name=op.f("ck_usage_ledger_completion_tokens_non_negative"),
        ),
        sa.CheckConstraint("cost_usd >= 0", name=op.f("ck_usage_ledger_cost_usd_non_negative")),
        sa.CheckConstraint(
            "failover_attempts >= 0",
            name=op.f("ck_usage_ledger_failover_attempts_non_negative"),
        ),
        sa.CheckConstraint("latency_ms >= 0", name=op.f("ck_usage_ledger_latency_ms_non_negative")),
        sa.CheckConstraint(
            "prompt_tokens >= 0",
            name=op.f("ck_usage_ledger_prompt_tokens_non_negative"),
        ),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed', 'rate_limited', 'budget_exceeded')",
            name=op.f("ck_usage_ledger_status_valid"),
        ),
        sa.CheckConstraint(
            "total_tokens >= 0",
            name=op.f("ck_usage_ledger_total_tokens_non_negative"),
        ),
        sa.CheckConstraint(
            "ttft_ms IS NULL OR ttft_ms >= 0",
            name=op.f("ck_usage_ledger_ttft_ms_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"],
            ["api_keys.id"],
            name=op.f("fk_usage_ledger_api_key_id_api_keys"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["models.id"],
            name=op.f("fk_usage_ledger_model_id_models"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_usage_ledger_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["providers.id"],
            name=op.f("fk_usage_ledger_provider_id_providers"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name=op.f("fk_usage_ledger_team_id_teams"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usage_ledger")),
        sa.UniqueConstraint("request_id", name=op.f("uq_usage_ledger_request_id")),
    )
    op.create_index(
        "ix_usage_ledger_key_created",
        "usage_ledger",
        ["api_key_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_usage_ledger_org_created",
        "usage_ledger",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_usage_ledger_org_team_created",
        "usage_ledger",
        ["organization_id", "team_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    """Drop Milestone 1 tables in reverse dependency order."""
    op.drop_index("ix_usage_ledger_org_team_created", table_name="usage_ledger")
    op.drop_index("ix_usage_ledger_org_created", table_name="usage_ledger")
    op.drop_index("ix_usage_ledger_key_created", table_name="usage_ledger")
    op.drop_table("usage_ledger")

    op.drop_index("uq_budgets_team_period", table_name="budgets")
    op.drop_index("uq_budgets_org_period", table_name="budgets")
    op.drop_table("budgets")

    op.drop_index("uq_routing_policy_team_pattern", table_name="routing_policies")
    op.drop_index("uq_routing_policy_org_pattern", table_name="routing_policies")
    op.drop_table("routing_policies")

    op.drop_index("ix_models_org_public_enabled", table_name="models")
    op.drop_table("models")

    op.drop_index("ix_providers_org_status_type", table_name="providers")
    op.drop_table("providers")

    op.drop_index("ix_api_keys_prefix", table_name="api_keys")
    op.drop_index("ix_api_keys_org_status", table_name="api_keys")
    op.drop_table("api_keys")

    op.drop_index("ix_teams_org_status", table_name="teams")
    op.drop_table("teams")

    op.drop_table("organizations")
