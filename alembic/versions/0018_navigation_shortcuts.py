"""Add navigation_shortcuts table for editable local-only URL shortcuts."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0018_navigation_shortcuts"
down_revision: str | tuple[str, ...] | None = "0017_visitor_biometrics_and_tarang"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Create navigation_shortcuts table for /biometric and custom local redirect slugs."""
    op.create_table(
        "navigation_shortcuts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=48), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=280), nullable=True),
        sa.Column("target_url", sa.String(length=512), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_system_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )
    op.create_index("ix_navigation_shortcuts_slug", "navigation_shortcuts", ["slug"])
    op.create_index("ix_navigation_shortcuts_is_active", "navigation_shortcuts", ["is_active"])


def downgrade() -> None:
    """Drop navigation_shortcuts table cleanly."""
    op.drop_index("ix_navigation_shortcuts_is_active", table_name="navigation_shortcuts")
    op.drop_index("ix_navigation_shortcuts_slug", table_name="navigation_shortcuts")
    op.drop_table("navigation_shortcuts")
