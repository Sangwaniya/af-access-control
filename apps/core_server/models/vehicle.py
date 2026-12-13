"""SQLAlchemy 2.0 models for vehicles, compliance certificates, and ANPR gate logs."""

from datetime import UTC, date, datetime, time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    String,
    Time,
)
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON
from shared_contracts.enums import (
    ComplianceAlertTier,
    LaneType,
    PlateFormat,
    PresenceState,
    PunchDecision,
    VehicleCategory,
    VehicleStatus,
)


class VehicleRecord(Base):
    """Sponsor-linked vehicle enrollment (.C1/.C2) with certificates and live gate state."""

    __tablename__ = "vehicles"
    __table_args__ = (
        CheckConstraint(
            "permit_valid_until >= permit_valid_from",
            name="ck_vehicles_permit_date_order",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vehicle_pass_code: Mapped[str] = mapped_column(
        String(112),
        unique=True,
        index=True,
        nullable=False,
    )
    plate_number_normalized: Mapped[str] = mapped_column(
        String(32),
        unique=True,
        index=True,
        nullable=False,
    )
    plate_format: Mapped[PlateFormat] = mapped_column(
        Enum(PlateFormat, native_enum=False, length=32),
        nullable=False,
    )
    owner_identity_id: Mapped[UUID] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    vehicle_category: Mapped[VehicleCategory] = mapped_column(
        Enum(VehicleCategory, native_enum=False, length=32),
        nullable=False,
    )
    make_model: Mapped[str] = mapped_column(String(128), nullable=False)
    color: Mapped[str] = mapped_column(String(48), nullable=False)
    station_permit_no: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    rfid_tag_uid: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)

    rc_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rc_expiry: Mapped[date | None] = mapped_column(Date, nullable=True)
    dl_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dl_holder_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    dl_expiry: Mapped[date | None] = mapped_column(Date, nullable=True)
    insurance_policy_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    insurance_provider: Mapped[str | None] = mapped_column(String(128), nullable=True)
    insurance_expiry: Mapped[date | None] = mapped_column(Date, nullable=True)
    puc_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    puc_expiry: Mapped[date | None] = mapped_column(Date, nullable=True)
    exempt_documents: Mapped[list[str]] = mapped_column(
        PortableJSON,
        default=list,
        nullable=False,
    )
    permit_valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    permit_valid_from_time: Mapped[time] = mapped_column(
        Time,
        default=lambda: time(0, 0),
        nullable=False,
    )
    permit_valid_until: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    permit_valid_until_time: Mapped[time] = mapped_column(
        Time,
        default=lambda: time(23, 59),
        nullable=False,
    )

    status: Mapped[VehicleStatus] = mapped_column(
        Enum(VehicleStatus, native_enum=False, length=32),
        default=VehicleStatus.ACTIVE,
        index=True,
        nullable=False,
    )
    status_reason: Mapped[str | None] = mapped_column(String(160), nullable=True)
    is_blacklisted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    blacklist_reason: Mapped[str | None] = mapped_column(String(240), nullable=True)

    presence_state: Mapped[PresenceState] = mapped_column(
        Enum(PresenceState, native_enum=False, length=16),
        default=PresenceState.OUTSIDE,
        index=True,
        nullable=False,
    )
    last_accepted_scan_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_gate_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_approver_stamp: Mapped[dict[str, Any]] = mapped_column(PortableJSON, nullable=False)
    last_renewal_approver_stamp: Mapped[dict[str, Any] | None] = mapped_column(
        PortableJSON,
        nullable=True,
    )
    form_template_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    custom_metadata: Mapped[dict[str, Any]] = mapped_column(
        PortableJSON,
        default=dict,
        nullable=False,
    )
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


class VehicleGateLog(Base):
    """Edge RTX 3050 ANPR / manual sentry vehicle gate event and 55-inch TV snapshot."""

    __tablename__ = "vehicle_gate_logs"
    __table_args__ = (
        CheckConstraint(
            "ocr_confidence >= 0.0 AND ocr_confidence <= 1.0",
            name="ck_vehicle_gate_logs_confidence_bounds",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    scanned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
        nullable=False,
    )
    gate_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    lane_type: Mapped[LaneType] = mapped_column(
        Enum(LaneType, native_enum=False, length=32),
        nullable=False,
    )
    camera_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_mode: Mapped[str] = mapped_column(
        String(32),
        default="EDGE_ANPR_GPU",
        nullable=False,
    )
    plate_number_normalized: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    raw_ocr_text: Mapped[str] = mapped_column(String(64), nullable=False)
    ocr_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    vehicle_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("vehicles.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    owner_identity_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    alert_tier: Mapped[ComplianceAlertTier] = mapped_column(
        Enum(ComplianceAlertTier, native_enum=False, length=16),
        index=True,
        nullable=False,
    )
    primary_reason: Mapped[str] = mapped_column(String(160), nullable=False)
    movement_decision: Mapped[PunchDecision] = mapped_column(
        Enum(PunchDecision, native_enum=False, length=32),
        nullable=False,
    )
    resulting_presence: Mapped[PresenceState | None] = mapped_column(
        Enum(PresenceState, native_enum=False, length=16),
        nullable=True,
    )
    led_banner_snapshot: Mapped[dict[str, Any]] = mapped_column(PortableJSON, nullable=False)
