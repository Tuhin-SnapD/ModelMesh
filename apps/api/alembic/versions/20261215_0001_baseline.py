"""Initial empty baseline migration for Milestone 0.

Revision ID: 20261215_0001
Revises:
Create Date: 2026-12-15 00:00:00+00:00
"""

from collections.abc import Sequence

revision: str = "20261215_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Establish empty baseline revision."""


def downgrade() -> None:
    """Revert empty baseline revision."""
