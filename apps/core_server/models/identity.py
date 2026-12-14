"""SQLAlchemy 2.0 identity hierarchy, dual-ID allocator, sponsor, and permission models."""

from datetime import UTC, date, datetime, time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Time,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON
from shared_contracts.enums import (
    EnrollmentModule,
    IdentityStatus,
    PoliceVerificationStatus,
    PresenceState,
    ResidencyType,
    SponsorType,
    StationCategory,
)

MAX_ADMS_PIN = 2_147_483_647


class DevicePinAllocator(Base):
    """Singleton atomic counter ensuring collision-free 32-bit hardware device_pin values."""

    __tablename__ = "device_pin_allocator"
    __table_args__ = (
        CheckConstraint("singleton_id = 1", name="ck_device_pin_allocator_singleton"),
        CheckConstraint(
            f"last_allocated_pin >= 100000 AND last_allocated_pin <= {MAX_ADMS_PIN}",
            name="ck_device_pin_allocator_bounds",
        ),
    )

    singleton_id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    last_allocated_pin: Mapped[int] = mapped_column(Integer, default=100000, nullable=False)


class IdentityProfile(Base):
    """Canonical station person record across all 5 modules and 12 station categories."""

    __tablename__ = "identities"
    __table_args__ = (
        CheckConstraint("valid_until >= valid_from", name="ck_identities_valid_date_order"),
        CheckConstraint(
            f"device_pin IS NULL OR (device_pin >= 100001 AND device_pin <= {MAX_ADMS_PIN})",
            name="ck_identities_device_pin_bounds",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    device_pin: Mapped[int | None] = mapped_column(Integer, unique=True, index=True, nullable=True)
    display_pass_code: Mapped[str] = mapped_column(
        String(96),
        unique=True,
        index=True,
        nullable=False,
    )
    enrollment_module: Mapped[EnrollmentModule] = mapped_column(
        Enum(EnrollmentModule, native_enum=False, length=32),
        nullable=False,
    )
    category: Mapped[StationCategory] = mapped_column(
        Enum(StationCategory, native_enum=False, length=32),
        index=True,
        nullable=False,
    )
    status: Mapped[IdentityStatus] = mapped_column(
        Enum(IdentityStatus, native_enum=False, length=32),
        default=IdentityStatus.ACTIVE,
        index=True,
        nullable=False,
    )
    status_reason: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    qr_slip_version: Mapped[int] = mapped_column(
        Integer,
        default=1,
        server_default="1",
        nullable=False,
    )
    service_or_emp_no: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    rank_or_title: Mapped[str | None] = mapped_column(String(64), nullable=True)
    full_name: Mapped[str] = mapped_column(String(160), index=True, nullable=False)
    unit_or_org: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    trade_or_branch: Mapped[str | None] = mapped_column(String(128), nullable=True)
    residency_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
    )
    quarter_or_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    father_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    gender: Mapped[str | None] = mapped_column(String(32), nullable=True)
    id_card_number_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)
    height_cm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    eye_color: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hair_color: Mapped[str | None] = mapped_column(String(64), nullable=True)
    visible_identification_mark: Mapped[str | None] = mapped_column(String(255), nullable=True)
    work_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    work_place: Mapped[str | None] = mapped_column(String(160), nullable=True)
    purpose_or_place: Mapped[str | None] = mapped_column(String(160), nullable=True)
    rfid_card_no: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    is_govt_employee: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    pv_status: Mapped[PoliceVerificationStatus] = mapped_column(
        Enum(PoliceVerificationStatus, native_enum=False, length=32),
        default=PoliceVerificationStatus.NOT_REQUIRED,
        nullable=False,
    )
    pv_reference_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pv_reference_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    pv_valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    leave_ignored_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    leave_ignored_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    leave_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    gov_id_verified_offline: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    gov_id_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_from_time: Mapped[time] = mapped_column(
        Time,
        default=lambda: time(0, 0),
        nullable=False,
    )
    valid_until: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    valid_until_time: Mapped[time] = mapped_column(
        Time,
        default=lambda: time(23, 59),
        nullable=False,
    )
    presence_state: Mapped[PresenceState] = mapped_column(
        Enum(PresenceState, native_enum=False, length=16),
        default=PresenceState.OUTSIDE,
        index=True,
        nullable=False,
    )
    last_accepted_punch_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_gate_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_device_serial: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_approver_stamp: Mapped[dict[str, Any]] = mapped_column(PortableJSON, nullable=False)
    last_renewal_approver_stamp: Mapped[dict[str, Any] | None] = mapped_column(
        PortableJSON,
        nullable=True,
    )
    enrolled_at_device_serial: Mapped[str] = mapped_column(String(64), nullable=False)
    enrolled_at_device_name: Mapped[str] = mapped_column(String(160), nullable=False)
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

    def to_adms_userinfo_command(self, cmd_id: int) -> str:
        """Render the verified ZAM70-NF70VA DeviceType=att DATA UPDATE USERINFO command."""
        if cmd_id < 1 or cmd_id > MAX_ADMS_PIN:
            raise ValueError("ADMS command ID must be a positive 32-bit integer")
        if self.device_pin is None or self.device_pin < 1:
            raise ValueError("Cannot render ADMS USERINFO command without an allocated device_pin")
        safe_name = " ".join(self.full_name.split())[:24]
        card_value = self.rfid_card_no or ""
        return (
            f"C:{cmd_id}:DATA UPDATE USERINFO\t"
            f"PIN={self.device_pin}\t"
            f"Name={safe_name}\t"
            f"Pri=0\t"
            f"Passwd=\t"
            f"Card={card_value}\t"
            f"Grp=1\t"
            f"TZ=0000000100000000\t"
            f"StartDatetime={self.valid_from:%Y%m%d}\t"
            f"EndDatetime={self.valid_until:%Y%m%d}"
        )

    def to_adms_delete_userinfo_command(self, cmd_id: int) -> str:
        """Render the ZAM70-NF70VA DeviceType=att DATA DELETE USERINFO command."""
        if cmd_id < 1 or cmd_id > MAX_ADMS_PIN:
            raise ValueError("ADMS command ID must be a positive 32-bit integer")
        if self.device_pin is None or self.device_pin < 1:
            raise ValueError("Cannot render ADMS DELETE USERINFO without an allocated device_pin")
        return f"C:{cmd_id}:DATA DELETE USERINFO\tPIN={self.device_pin}"


class IdentitySponsorLink(Base):
    """Sponsor-child hierarchy supporting both trees and multi-employer domestic staff."""

    __tablename__ = "identity_sponsor_links"
    __table_args__ = (
        UniqueConstraint(
            "child_identity_id",
            "sponsor_identity_id",
            name="uq_identity_sponsor_pair",
        ),
        CheckConstraint(
            "child_identity_id <> sponsor_identity_id",
            name="ck_identity_sponsor_no_self_link",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    child_identity_id: Mapped[UUID] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    sponsor_identity_id: Mapped[UUID] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    sponsor_type: Mapped[SponsorType] = mapped_column(
        Enum(SponsorType, native_enum=False, length=32),
        nullable=False,
    )
    relationship_label: Mapped[str] = mapped_column(String(64), nullable=False)
    quarter_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_primary_sponsor: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    linked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )


class IdentityGatePermission(Base):
    """Server-controlled per-identity Gate x Time-Window authorization matrix."""

    __tablename__ = "identity_gate_permissions"
    __table_args__ = (
        UniqueConstraint("identity_id", "gate_id", name="uq_identity_gate_perm_pair"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    identity_id: Mapped[UUID] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    gate_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    window_code: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("gate_access_windows.window_code", ondelete="RESTRICT"),
        nullable=True,
    )
    is_allowed: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


class SchoolStudentGuardianLink(Base):
    """Links dormant school students to active biometric parent/guardian passes."""

    __tablename__ = "school_student_guardian_links"
    __table_args__ = (
        UniqueConstraint(
            "student_identity_id",
            "guardian_identity_id",
            name="uq_school_student_guardian_pair",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    student_identity_id: Mapped[UUID] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    guardian_identity_id: Mapped[UUID] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    school_name: Mapped[str] = mapped_column(String(64), nullable=False)
    student_class_section: Mapped[str] = mapped_column(String(64), nullable=False)
    relation_to_student: Mapped[str] = mapped_column(String(32), nullable=False)
    student_biometric_verification_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
