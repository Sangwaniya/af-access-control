"""SQLAlchemy 2.0 models for 001-200 RFID card pool, visitor passes, and BA checks."""

from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    Time,
)
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON
from shared_contracts.enums import (
    BreathalyzerResult,
    RfidCardColorBatch,
    RfidCardStatus,
    SecurityZone,
    VisitorPassStatus,
)


class RfidCardInventory(Base):
    """Serialized 001..200 physical color-coded station visitor RFID card pool."""

    __tablename__ = "rfid_cards_inventory"
    __table_args__ = (
        CheckConstraint(
            "card_number >= 1 AND card_number <= 200",
            name="ck_rfid_card_number_bounds",
        ),
    )

    card_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    card_label: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    hardware_rfid_uid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    color_batch: Mapped[RfidCardColorBatch] = mapped_column(
        Enum(RfidCardColorBatch, native_enum=False, length=32),
        nullable=False,
    )
    allowed_zone: Mapped[SecurityZone] = mapped_column(
        Enum(SecurityZone, native_enum=False, length=32),
        nullable=False,
    )
    status: Mapped[RfidCardStatus] = mapped_column(
        Enum(RfidCardStatus, native_enum=False, length=32),
        default=RfidCardStatus.AVAILABLE,
        index=True,
        nullable=False,
    )
    current_visitor_pass_id: Mapped[UUID | None] = mapped_column(index=True, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


class VisitorPass(Base):
    """Short-term daily visitor pass with DPDP-23 redaction, escort, and ApprovalLineage."""

    __tablename__ = "visitor_passes"
    __table_args__ = (
        CheckConstraint("valid_until > valid_from", name="ck_visitor_passes_valid_window"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    pass_number: Mapped[str] = mapped_column(String(48), unique=True, index=True, nullable=False)
    visitor_full_name: Mapped[str] = mapped_column(String(160), index=True, nullable=False)
    visitor_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    visitor_gender: Mapped[str | None] = mapped_column(String(32), nullable=True)
    locality_summary: Mapped[str | None] = mapped_column(String(255), nullable=True)
    permanent_address: Mapped[str | None] = mapped_column(String(300), nullable=True)
    id_card_number_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    id_verification_source: Mapped[str] = mapped_column(String(32), nullable=False)
    id_redaction_status: Mapped[str] = mapped_column(
        String(32),
        default="[Aadhaar Redacted]",
        nullable=False,
    )
    visitor_photo_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    device_pin: Mapped[int | None] = mapped_column(Integer, unique=True, index=True, nullable=True)
    biometric_verified_in: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
    )
    biometrics_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    visit_kind: Mapped[str] = mapped_column(
        String(32),
        default="PERSONAL",
        server_default="PERSONAL",
        nullable=False,
    )
    place_of_visit: Mapped[str | None] = mapped_column(String(160), nullable=True)
    rc_dl_verified: Mapped[str | None] = mapped_column(String(128), nullable=True)
    nationality: Mapped[str] = mapped_column(
        String(64),
        default="INDIAN",
        server_default="INDIAN",
        nullable=False,
    )
    remarks: Mapped[str | None] = mapped_column(String(255), nullable=True)
    assigned_zone: Mapped[SecurityZone] = mapped_column(
        Enum(SecurityZone, native_enum=False, length=32),
        index=True,
        nullable=False,
    )
    granular_subzones: Mapped[list[str]] = mapped_column(
        PortableJSON,
        default=list,
        nullable=False,
    )
    host_identity_id: Mapped[UUID] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    host_quarter_or_unit: Mapped[str] = mapped_column(String(128), nullable=False)
    escort_identity_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    rfid_card_number: Mapped[int | None] = mapped_column(
        ForeignKey("rfid_cards_inventory.card_number", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    purpose_of_visit: Mapped[str] = mapped_column(String(240), nullable=False)
    checked_in_gate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_from_time: Mapped[time] = mapped_column(
        Time,
        default=lambda: time(0, 0),
        server_default="00:00:00",
        nullable=False,
    )
    valid_until: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=False,
    )
    valid_until_time: Mapped[time] = mapped_column(
        Time,
        default=lambda: time(23, 59),
        server_default="23:59:00",
        nullable=False,
    )
    checked_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checked_out_gate_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[VisitorPassStatus] = mapped_column(
        Enum(VisitorPassStatus, native_enum=False, length=32),
        default=VisitorPassStatus.CHECKED_IN_ACTIVE,
        index=True,
        nullable=False,
    )
    created_approver_stamp: Mapped[dict[str, Any]] = mapped_column(PortableJSON, nullable=False)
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


class BreathalyzerCheck(Base):
    """Gate Sentry Breathalyzer (BA Check) record with automatic suspension audit flag."""

    __tablename__ = "breathalyzer_checks"
    __table_args__ = (
        CheckConstraint(
            "bac_mg_per_100ml >= 0.0 AND bac_mg_per_100ml <= 500.0",
            name="ck_breathalyzer_bac_bounds",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
        nullable=False,
    )
    gate_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    device_serial: Mapped[str | None] = mapped_column(String(64), nullable=True)
    analyzer_serial_no: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_identity_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    subject_visitor_pass_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("visitor_passes.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    bac_mg_per_100ml: Mapped[float] = mapped_column(Float, nullable=False)
    result: Mapped[BreathalyzerResult] = mapped_column(
        Enum(BreathalyzerResult, native_enum=False, length=32),
        nullable=False,
    )
    auto_suspended_access: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    conducted_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(240), nullable=True)
