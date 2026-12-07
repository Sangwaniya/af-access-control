"""Add workstation_nodes and edge_reconciled_events tables for T-12 island-mode sync."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0009_workstation_nodes_and_edge_sync"
down_revision: str | tuple[str, ...] | None = "0008_dynamic_policies_capabilities_and_rules"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "workstation_nodes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workstation_code", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=False),
        sa.Column("assigned_gate_id", sa.String(length=64), nullable=False),
        sa.Column("lan_ip_address", sa.String(length=45), nullable=True),
        sa.Column("is_hot_standby", sa.Boolean(), nullable=False),
        sa.Column("operating_mode", sa.String(length=32), nullable=False),
        sa.Column("software_version", sa.String(length=48), nullable=False),
        sa.Column("last_synced_watermark", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outbox_pending_count", sa.Integer(), nullable=False),
        sa.Column("ssd_free_gb", sa.Float(), nullable=True),
        sa.Column("hdd_free_gb", sa.Float(), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("registered_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "outbox_pending_count >= 0",
            name="ck_workstation_node_outbox_nonneg",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_workstation_nodes_assigned_gate_id"),
        "workstation_nodes",
        ["assigned_gate_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_workstation_nodes_is_enabled"),
        "workstation_nodes",
        ["is_enabled"],
        unique=False,
    )
    op.create_index(
        op.f("ix_workstation_nodes_operating_mode"),
        "workstation_nodes",
        ["operating_mode"],
        unique=False,
    )
    op.create_index(
        op.f("ix_workstation_nodes_workstation_code"),
        "workstation_nodes",
        ["workstation_code"],
        unique=True,
    )

    op.create_table(
        "edge_reconciled_events",
        sa.Column("outbox_event_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("workstation_code", sa.String(length=64), nullable=False),
        sa.Column("event_kind", sa.String(length=40), nullable=False),
        sa.Column("gate_id", sa.String(length=64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result_summary", sa.String(length=160), nullable=False),
        sa.ForeignKeyConstraint(["node_id"], ["workstation_nodes.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("outbox_event_id"),
    )
    op.create_index(
        op.f("ix_edge_reconciled_events_event_kind"),
        "edge_reconciled_events",
        ["event_kind"],
        unique=False,
    )
    op.create_index(
        op.f("ix_edge_reconciled_events_node_id"),
        "edge_reconciled_events",
        ["node_id"],
        unique=False,
    )
    op.create_index(
        "ix_edge_reconciled_events_node_occurred",
        "edge_reconciled_events",
        ["node_id", "occurred_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_edge_reconciled_events_workstation_code"),
        "edge_reconciled_events",
        ["workstation_code"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_edge_reconciled_events_workstation_code"),
        table_name="edge_reconciled_events",
    )
    op.drop_index("ix_edge_reconciled_events_node_occurred", table_name="edge_reconciled_events")
    op.drop_index(
        op.f("ix_edge_reconciled_events_node_id"),
        table_name="edge_reconciled_events",
    )
    op.drop_index(
        op.f("ix_edge_reconciled_events_event_kind"),
        table_name="edge_reconciled_events",
    )
    op.drop_table("edge_reconciled_events")

    op.drop_index(op.f("ix_workstation_nodes_workstation_code"), table_name="workstation_nodes")
    op.drop_index(op.f("ix_workstation_nodes_operating_mode"), table_name="workstation_nodes")
    op.drop_index(op.f("ix_workstation_nodes_is_enabled"), table_name="workstation_nodes")
    op.drop_index(op.f("ix_workstation_nodes_assigned_gate_id"), table_name="workstation_nodes")
    op.drop_table("workstation_nodes")
