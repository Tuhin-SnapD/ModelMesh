"""Milestone 2 schema: guardrails, webhook outbox, budget alerts, cache/ledger fields.

Revision ID: 20270101_0003
Revises: 20261225_0002
Create Date: 2027-01-01 19:35:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20270101_0003"
down_revision: str | Sequence[str] | None = "20261225_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply Milestone 2 additive columns and new tables."""
    op.add_column(
        "routing_policies",
        sa.Column(
            "cache_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "routing_policies",
        sa.Column(
            "cache_ttl_seconds",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("300"),
        ),
    )
    op.create_check_constraint(
        op.f("ck_routing_policies_cache_ttl_range"),
        "routing_policies",
        "cache_ttl_seconds > 0 AND cache_ttl_seconds <= 86400",
    )

    op.add_column(
        "usage_ledger",
        sa.Column(
            "endpoint_type",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'chat_completions'"),
        ),
    )
    op.add_column(
        "usage_ledger",
        sa.Column(
            "cache_hit",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "usage_ledger",
        sa.Column(
            "guardrail_action",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'none'"),
        ),
    )
    op.create_check_constraint(
        op.f("ck_usage_ledger_endpoint_type_valid"),
        "usage_ledger",
        "endpoint_type IN ('chat_completions', 'embeddings', 'responses')",
    )
    op.create_check_constraint(
        op.f("ck_usage_ledger_guardrail_action_valid"),
        "usage_ledger",
        "guardrail_action IN ('none', 'audit', 'redact', 'block')",
    )
    op.create_index(
        "ix_usage_ledger_org_endpoint_created",
        "usage_ledger",
        ["organization_id", "endpoint_type", "created_at"],
        unique=False,
    )

    op.create_table(
        "guardrail_policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("apply_to_output", sa.Boolean(), nullable=False),
        sa.Column("rules_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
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
            "mode IN ('audit', 'redact', 'block')",
            name=op.f("ck_guardrail_policies_mode_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_guardrail_policies_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name=op.f("fk_guardrail_policies_team_id_teams"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_guardrail_policies")),
    )
    op.create_index(
        "uq_guardrail_policy_org_active",
        "guardrail_policies",
        ["organization_id"],
        unique=True,
        postgresql_where=sa.text("team_id IS NULL AND is_active = true"),
    )
    op.create_index(
        "uq_guardrail_policy_team_active",
        "guardrail_policies",
        ["organization_id", "team_id"],
        unique=True,
        postgresql_where=sa.text("team_id IS NOT NULL AND is_active = true"),
    )

    op.create_table(
        "guardrail_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("policy_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("rule_code", sa.String(length=64), nullable=False),
        sa.Column("action_taken", sa.String(length=16), nullable=False),
        sa.Column("match_count", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action_taken IN ('audit', 'redact', 'block')",
            name=op.f("ck_guardrail_events_action_taken_valid"),
        ),
        sa.CheckConstraint(
            "direction IN ('input', 'output')",
            name=op.f("ck_guardrail_events_direction_valid"),
        ),
        sa.CheckConstraint(
            "match_count >= 1",
            name=op.f("ck_guardrail_events_match_count_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_guardrail_events_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["guardrail_policies.id"],
            name=op.f("fk_guardrail_events_policy_id_guardrail_policies"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name=op.f("fk_guardrail_events_team_id_teams"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_guardrail_events")),
    )
    op.create_index(
        "ix_guardrail_events_org_created",
        "guardrail_events",
        ["organization_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "webhook_endpoints",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("url", sa.String(length=512), nullable=False),
        sa.Column("encrypted_secret", sa.Text(), nullable=False),
        sa.Column(
            "subscribed_events",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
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
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_webhook_endpoints_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_endpoints")),
        sa.UniqueConstraint(
            "organization_id",
            "name",
            name=op.f("uq_webhook_endpoints_organization_id"),
        ),
    )
    op.create_index(
        "ix_webhook_endpoints_org_enabled",
        "webhook_endpoints",
        ["organization_id", "is_enabled"],
        unique=False,
    )

    op.create_table(
        "budget_alert_states",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("budget_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("alert_level", sa.String(length=24), nullable=False),
        sa.Column(
            "triggered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "alert_level IN ('threshold', 'exhausted')",
            name=op.f("ck_budget_alert_states_alert_level_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["budget_id"],
            ["budgets.id"],
            name=op.f("fk_budget_alert_states_budget_id_budgets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_budget_alert_states")),
        sa.UniqueConstraint(
            "budget_id",
            "period_start",
            "alert_level",
            name=op.f("uq_budget_alert_states_budget_id"),
        ),
    )

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("webhook_endpoint_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.String(length=256), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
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
            "attempts >= 0",
            name=op.f("ck_webhook_deliveries_attempts_non_negative"),
        ),
        sa.CheckConstraint(
            "max_attempts >= 1",
            name=op.f("ck_webhook_deliveries_max_attempts_positive"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'succeeded', 'failed')",
            name=op.f("ck_webhook_deliveries_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_webhook_deliveries_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["webhook_endpoint_id"],
            ["webhook_endpoints.id"],
            name=op.f("fk_webhook_deliveries_webhook_endpoint_id_webhook_endpoints"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_deliveries")),
        sa.UniqueConstraint(
            "webhook_endpoint_id",
            "idempotency_key",
            name=op.f("uq_webhook_deliveries_webhook_endpoint_id"),
        ),
    )
    op.create_index(
        "ix_webhook_deliveries_org_created",
        "webhook_deliveries",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_webhook_deliveries_pending",
        "webhook_deliveries",
        ["status", "next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    """Revert Milestone 2 schema changes cleanly back to 20261225_0002."""
    op.drop_index("ix_webhook_deliveries_pending", table_name="webhook_deliveries")
    op.drop_index("ix_webhook_deliveries_org_created", table_name="webhook_deliveries")
    op.drop_table("webhook_deliveries")

    op.drop_table("budget_alert_states")

    op.drop_index("ix_webhook_endpoints_org_enabled", table_name="webhook_endpoints")
    op.drop_table("webhook_endpoints")

    op.drop_index("ix_guardrail_events_org_created", table_name="guardrail_events")
    op.drop_table("guardrail_events")

    op.drop_index("uq_guardrail_policy_team_active", table_name="guardrail_policies")
    op.drop_index("uq_guardrail_policy_org_active", table_name="guardrail_policies")
    op.drop_table("guardrail_policies")

    op.drop_index("ix_usage_ledger_org_endpoint_created", table_name="usage_ledger")
    op.drop_constraint(
        op.f("ck_usage_ledger_guardrail_action_valid"),
        "usage_ledger",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_usage_ledger_endpoint_type_valid"),
        "usage_ledger",
        type_="check",
    )
    op.drop_column("usage_ledger", "guardrail_action")
    op.drop_column("usage_ledger", "cache_hit")
    op.drop_column("usage_ledger", "endpoint_type")

    op.drop_constraint(
        op.f("ck_routing_policies_cache_ttl_range"),
        "routing_policies",
        type_="check",
    )
    op.drop_column("routing_policies", "cache_ttl_seconds")
    op.drop_column("routing_policies", "cache_enabled")
