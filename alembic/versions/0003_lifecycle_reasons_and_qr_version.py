"""Add status_reason, status_changed_at, and qr_slip_version to identities.

Revision ID: 0003_lifecycle_reasons_and_qr_version
Revises: 0002_identities_hierarchy_and_permissions
Create Date: 2026-12-06 13:00:00+05:30
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_lifecycle_reasons_and_qr_version"
down_revision: str | None = "0002_identities_hierarchy_and_permissions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply additive Expand-and-Contract lifecycle tracking and QR version columns."""
    op.add_column(
        "identities",
        sa.Column("status_reason", sa.String(length=160), nullable=True),
    )
    op.add_column(
        "identities",
        sa.Column("status_changed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "identities",
        sa.Column(
            "qr_slip_version",
            sa.Integer(),
            server_default="1",
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Revert additive lifecycle tracking and QR version columns."""
    op.drop_column("identities", "qr_slip_version")
    op.drop_column("identities", "status_changed_at")
    op.drop_column("identities", "status_reason")
