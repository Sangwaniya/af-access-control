"""SQLAlchemy 2.0 ORM model for Ed25519-signed .afspkg station software rollouts."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base
from shared_contracts.enums import ReleaseRolloutStatus


class SoftwareReleaseRecord(Base):
    """Audit-grade rollout ledger for signed .afspkg upgrades and rollbacks."""

    __tablename__ = "software_releases"
    __table_args__ = (
        CheckConstraint("package_byte_size >= 1", name="ck_software_releases_byte_size_pos"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    version: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    min_compatible_version: Mapped[str] = mapped_column(String(64), nullable=False)
    alembic_head_revision: Mapped[str] = mapped_column(String(128), nullable=False)
    package_filename: Mapped[str] = mapped_column(String(200), nullable=False)
    package_sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    payload_tar_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    package_byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    signer_key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    signature_algo: Mapped[str] = mapped_column(String(32), default="Ed25519", nullable=False)
    signature_b64: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[ReleaseRolloutStatus] = mapped_column(
        Enum(ReleaseRolloutStatus, native_enum=False, length=32),
        default=ReleaseRolloutStatus.STAGED_VERIFIED,
        index=True,
        nullable=False,
    )
    release_notes: Mapped[str] = mapped_column(Text, nullable=False)
    staged_package_path: Mapped[str] = mapped_column(String(400), nullable=False)
    pre_upgrade_backup_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("backup_snapshots.id", ondelete="SET NULL"),
        nullable=True,
    )
    pre_upgrade_backup_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    smoke_checks_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rolled_back_from_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rollback_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    installed_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_service_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    installed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
        nullable=False,
    )
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rolled_back_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
