"""Expand-and-Contract migration for FRT/Workstation MAC onboarding and roles."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0013_device_mac_onboarding_and_workstation_roles"
down_revision: str | tuple[str, ...] | None = "0012_software_releases_and_rollouts"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Add pending ADMS quarantine table and additive device/workstation columns."""
    op.add_column(
        "devices",
        sa.Column(
            "sync_pending_gate_purge",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "devices",
        sa.Column("sync_updated_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.add_column(
        "workstation_nodes",
        sa.Column("mac_address", sa.String(length=17), nullable=True),
    )
    op.create_index(
        "ix_workstation_nodes_mac_address",
        "workstation_nodes",
        ["mac_address"],
        unique=False,
    )
    op.add_column(
        "workstation_nodes",
        sa.Column("workstation_role", sa.String(length=48), nullable=True),
    )
    op.add_column(
        "workstation_nodes",
        sa.Column(
            "is_archived",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_workstation_nodes_is_archived",
        "workstation_nodes",
        ["is_archived"],
        unique=False,
    )

    op.create_table(
        "pending_adms_devices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("serial_number", sa.String(length=64), nullable=False),
        sa.Column("mac_address", sa.String(length=17), nullable=True),
        sa.Column("last_known_ip", sa.String(length=45), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seen_count", sa.Integer(), nullable=False),
        sa.Column("rejected_reason", sa.String(length=160), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_pending_adms_devices"),
        sa.UniqueConstraint("serial_number", name="uq_pending_adms_devices_serial_number"),
    )
    op.create_index(
        "ix_pending_adms_devices_serial_number",
        "pending_adms_devices",
        ["serial_number"],
        unique=True,
    )


def downgrade() -> None:
    """Rollback additive onboarding columns and pending ADMS quarantine table."""
    op.drop_index("ix_pending_adms_devices_serial_number", table_name="pending_adms_devices")
    op.drop_table("pending_adms_devices")
    op.drop_index("ix_workstation_nodes_is_archived", table_name="workstation_nodes")
    op.drop_column("workstation_nodes", "is_archived")
    op.drop_column("workstation_nodes", "workstation_role")
    op.drop_index("ix_workstation_nodes_mac_address", table_name="workstation_nodes")
    op.drop_column("workstation_nodes", "mac_address")
    op.drop_column("devices", "sync_updated_at")
    op.drop_column("devices", "sync_pending_gate_purge")
