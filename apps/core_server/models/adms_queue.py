"""Encrypted ADMS watermark command queue model for physical eSSL terminals."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Enum, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base
from shared_contracts.enums import AdmsCommandVerb, DeviceCommandStatus


class DeviceCommandQueue(Base):
    """Per-terminal AES-256-GCM encrypted ADMS command queue with 32-bit cmd_id watermarks."""

    __tablename__ = "device_command_queue"
    __table_args__ = (
        CheckConstraint("payload_byte_size >= 1", name="ck_device_command_queue_byte_size"),
        CheckConstraint("attempt_count >= 0", name="ck_device_command_queue_attempt_nonneg"),
        CheckConstraint("max_attempts >= 1", name="ck_device_command_queue_max_attempts"),
        Index(
            "ix_device_command_queue_serial_status_cmd",
            "device_serial",
            "status",
            "cmd_id",
        ),
    )

    cmd_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    command_uid: Mapped[UUID] = mapped_column(unique=True, default=uuid4, nullable=False)
    device_serial: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    identity_id: Mapped[UUID | None] = mapped_column(index=True, nullable=True)
    command_verb: Mapped[AdmsCommandVerb] = mapped_column(
        Enum(AdmsCommandVerb, native_enum=False, length=32),
        nullable=False,
    )
    payload_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    payload_byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[DeviceCommandStatus] = mapped_column(
        Enum(DeviceCommandStatus, native_enum=False, length=32),
        default=DeviceCommandStatus.PENDING,
        index=True,
        nullable=False,
    )
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    last_return_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
        nullable=False,
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
