"""SQLAlchemy 2.0 ORM models for workstation edge nodes and idempotent outbox sync."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base
from shared_contracts.enums import EdgeOperatingMode, EdgeOutboxEventKind, WorkstationRole


class WorkstationNode(Base):
    """Registered Linux Mint 22 gate/command workstation running afs-edge-agent."""

    __tablename__ = "workstation_nodes"
    __table_args__ = (
        CheckConstraint(
            "outbox_pending_count >= 0",
            name="ck_workstation_node_outbox_nonneg",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workstation_code: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    assigned_gate_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    lan_ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    mac_address: Mapped[str | None] = mapped_column(String(17), index=True, nullable=True)
    workstation_role: Mapped[WorkstationRole | None] = mapped_column(
        Enum(WorkstationRole, native_enum=False, length=48),
        nullable=True,
    )
    is_hot_standby: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    operating_mode: Mapped[EdgeOperatingMode] = mapped_column(
        Enum(EdgeOperatingMode, native_enum=False, length=32),
        default=EdgeOperatingMode.DEGRADED_BOOTSTRAPPING,
        index=True,
        nullable=False,
    )
    software_version: Mapped[str] = mapped_column(String(48), default="0.8.5", nullable=False)
    last_synced_watermark: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    outbox_pending_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ssd_free_gb: Mapped[float | None] = mapped_column(Float, nullable=True)
    hdd_free_gb: Mapped[float | None] = mapped_column(Float, nullable=True)
    replication_lag_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_mirrored_backup_id: Mapped[UUID | None] = mapped_column(nullable=True)
    last_mirrored_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True, nullable=False)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, index=True, nullable=False)
    registered_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


class EdgeReconciledEvent(Base):
    """Idempotency ledger tracking reconciled workstation outbox_event_id values."""

    __tablename__ = "edge_reconciled_events"
    __table_args__ = (Index("ix_edge_reconciled_events_node_occurred", "node_id", "occurred_at"),)

    outbox_event_id: Mapped[UUID] = mapped_column(primary_key=True)
    node_id: Mapped[UUID] = mapped_column(
        ForeignKey("workstation_nodes.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    workstation_code: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    event_kind: Mapped[EdgeOutboxEventKind] = mapped_column(
        Enum(EdgeOutboxEventKind, native_enum=False, length=40),
        index=True,
        nullable=False,
    )
    gate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reconciled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    result_summary: Mapped[str] = mapped_column(String(160), nullable=False)
