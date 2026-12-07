"""Add backup_snapshots table and workstation HA standby/mirror telemetry columns."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0010_ha_backups_and_standby_telemetry"
down_revision: str | tuple[str, ...] | None = "0009_workstation_nodes_and_edge_sync"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def _portable_json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Create additive T-13 backup_snapshots table and workstation HA telemetry columns."""
    op.create_table(
        "backup_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_code", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retain_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("archive_filename", sa.String(length=160), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("ciphertext_sha256", sa.String(length=64), nullable=False),
        sa.Column("row_counts_json", _portable_json(), nullable=False),
        sa.Column("audit_tip_seq_no", sa.Integer(), nullable=False),
        sa.Column("audit_tip_hash", sa.String(length=64), nullable=False),
        sa.Column("last_drill_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_service_no", sa.String(length=64), nullable=False),
        sa.CheckConstraint("byte_size >= 1", name="ck_backup_snapshots_byte_size_pos"),
        sa.CheckConstraint("audit_tip_seq_no >= 0", name="ck_backup_snapshots_tip_seq_nonneg"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("archive_filename"),
    )
    op.create_index(
        op.f("ix_backup_snapshots_created_at"),
        "backup_snapshots",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_backup_snapshots_retain_until"),
        "backup_snapshots",
        ["retain_until"],
        unique=False,
    )
    op.create_index(
        op.f("ix_backup_snapshots_snapshot_code"),
        "backup_snapshots",
        ["snapshot_code"],
        unique=True,
    )
    op.create_index(
        op.f("ix_backup_snapshots_status"),
        "backup_snapshots",
        ["status"],
        unique=False,
    )

    op.add_column(
        "workstation_nodes",
        sa.Column("replication_lag_ms", sa.Integer(), nullable=True),
    )
    op.add_column(
        "workstation_nodes",
        sa.Column("last_mirrored_backup_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "workstation_nodes",
        sa.Column("last_mirrored_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Revert additive T-13 workstation telemetry columns and backup_snapshots table."""
    op.drop_column("workstation_nodes", "last_mirrored_at")
    op.drop_column("workstation_nodes", "last_mirrored_backup_id")
    op.drop_column("workstation_nodes", "replication_lag_ms")

    op.drop_index(op.f("ix_backup_snapshots_status"), table_name="backup_snapshots")
    op.drop_index(op.f("ix_backup_snapshots_snapshot_code"), table_name="backup_snapshots")
    op.drop_index(op.f("ix_backup_snapshots_retain_until"), table_name="backup_snapshots")
    op.drop_index(op.f("ix_backup_snapshots_created_at"), table_name="backup_snapshots")
    op.drop_table("backup_snapshots")
