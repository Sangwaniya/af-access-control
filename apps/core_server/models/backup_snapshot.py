"""SQLAlchemy 2.0 ORM model for AES-256-GCM encrypted .afsbkp station backup snapshots."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Enum, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON
from shared_contracts.enums import BackupSnapshotStatus


class BackupSnapshotRecord(Base):
    """Metadata and integrity seal for a persisted AES-256-GCM .afsbkp backup archive."""

    __tablename__ = "backup_snapshots"
    __table_args__ = (
        CheckConstraint("byte_size >= 1", name="ck_backup_snapshots_byte_size_pos"),
        CheckConstraint("audit_tip_seq_no >= 0", name="ck_backup_snapshots_tip_seq_nonneg"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    snapshot_code: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
        nullable=False,
    )
    retain_until: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=False,
    )
    status: Mapped[BackupSnapshotStatus] = mapped_column(
        Enum(BackupSnapshotStatus, native_enum=False, length=32),
        default=BackupSnapshotStatus.AVAILABLE,
        index=True,
        nullable=False,
    )
    archive_filename: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    ciphertext_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    row_counts_json: Mapped[dict[str, int]] = mapped_column(PortableJSON, nullable=False)
    audit_tip_seq_no: Mapped[int] = mapped_column(Integer, nullable=False)
    audit_tip_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    last_drill_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
