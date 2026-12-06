"""SQLAlchemy 2.0 model for idempotent security watchdog overstay and late-exit alerts."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Enum, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base
from shared_contracts.enums import (
    AlertSeverity,
    AlertStatus,
    ManualCheckoutSubjectKind,
    WatchdogAlertKind,
)


class SecurityWatchdogAlert(Base):
    """Idempotent automated overstay, late-exit, and visitor alert record."""

    __tablename__ = "security_watchdog_alerts"
    __table_args__ = (
        Index(
            "ix_security_watchdog_alerts_status_triggered",
            "status",
            "triggered_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    dedup_key: Mapped[str] = mapped_column(String(160), unique=True, index=True, nullable=False)
    alert_kind: Mapped[WatchdogAlertKind] = mapped_column(
        Enum(WatchdogAlertKind, native_enum=False, length=48),
        index=True,
        nullable=False,
    )
    severity: Mapped[AlertSeverity] = mapped_column(
        Enum(AlertSeverity, native_enum=False, length=16),
        index=True,
        nullable=False,
    )
    status: Mapped[AlertStatus] = mapped_column(
        Enum(AlertStatus, native_enum=False, length=24),
        default=AlertStatus.OPEN,
        index=True,
        nullable=False,
    )
    subject_kind: Mapped[ManualCheckoutSubjectKind] = mapped_column(
        Enum(ManualCheckoutSubjectKind, native_enum=False, length=24),
        nullable=False,
    )
    subject_id: Mapped[UUID] = mapped_column(index=True, nullable=False)
    subject_code: Mapped[str] = mapped_column(String(112), nullable=False)
    subject_display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    gate_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
        nullable=False,
    )
    detail_message: Mapped[str] = mapped_column(String(320), nullable=False)
    acknowledged_by_service_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by_service_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(String(240), nullable=True)
