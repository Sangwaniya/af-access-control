"""Expand-and-Contract migration adding 24-hour validity times on identities & vehicles."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0015_validity_24h_times"
down_revision: str | tuple[str, ...] | None = "0014_dynamic_form_templates_and_attachments"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Add additive 24H start/end Time columns on identities and vehicles."""
    op.add_column(
        "identities",
        sa.Column("valid_from_time", sa.Time(), nullable=False, server_default="00:00:00"),
    )
    op.add_column(
        "identities",
        sa.Column("valid_until_time", sa.Time(), nullable=False, server_default="23:59:00"),
    )
    op.add_column(
        "vehicles",
        sa.Column("permit_valid_from_time", sa.Time(), nullable=False, server_default="00:00:00"),
    )
    op.add_column(
        "vehicles",
        sa.Column("permit_valid_until_time", sa.Time(), nullable=False, server_default="23:59:00"),
    )


def downgrade() -> None:
    """Drop additive 24H validity time columns."""
    op.drop_column("vehicles", "permit_valid_until_time")
    op.drop_column("vehicles", "permit_valid_from_time")
    op.drop_column("identities", "valid_until_time")
    op.drop_column("identities", "valid_from_time")
