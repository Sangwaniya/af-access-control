"""SQLAlchemy 2.0 ORM models for T-10 dynamic policy governance, gate postures, rules & roles."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON
from shared_contracts.enums import (
    GatePostureLevel,
    RoleCapabilityKey,
    RuleEffectKind,
    RuleTargetScope,
    SystemRole,
)


class StationPolicyVersion(Base):
    """Append-only versioned snapshot of station-wide operational and AOC policies."""

    __tablename__ = "station_policy_versions"
    __table_args__ = (
        CheckConstraint(
            "version_no >= 1",
            name="ck_station_policy_version_positive",
        ),
    )

    version_no: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )
    policy_id: Mapped[UUID] = mapped_column(
        Uuid,
        unique=True,
        nullable=False,
        default=uuid4,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        index=True,
    )
    change_summary: Mapped[str] = mapped_column(String(240), nullable=False)
    policy_payload: Mapped[dict[str, Any]] = mapped_column(
        PortableJSON,
        nullable=False,
    )
    created_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_stamp_json: Mapped[dict[str, Any]] = mapped_column(
        PortableJSON,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


class GateCapabilityProfile(Base):
    """Per-gate live posture, modality toggles, ANPR overrides, and auto-restore timer."""

    __tablename__ = "gate_capability_profiles"
    __table_args__ = (
        CheckConstraint(
            "random_ba_check_pct >= 0 AND random_ba_check_pct <= 100",
            name="ck_gate_cap_random_ba_pct",
        ),
    )

    gate_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    posture_level: Mapped[GatePostureLevel] = mapped_column(
        Enum(GatePostureLevel, native_enum=False, length=40),
        nullable=False,
        default=GatePostureLevel.LEVEL_3_STANDARD,
        index=True,
    )
    biometric_face_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )
    biometric_finger_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )
    rfid_card_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )
    anpr_enforcement_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )
    block_yellow_vehicles: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    tv_wall_broadcast_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )
    time_window_check_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )
    random_ba_check_pct: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )
    degraded_reason: Mapped[str | None] = mapped_column(String(240), nullable=True)
    auto_restore_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
    )
    updated_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_stamp_json: Mapped[dict[str, Any] | None] = mapped_column(
        PortableJSON,
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


class CustomAccessRule(Base):
    """Zero-eval declarative IF-THEN access/compliance rule evaluated at gates."""

    __tablename__ = "custom_access_rules"
    __table_args__ = (
        CheckConstraint(
            "priority >= 1 AND priority <= 10000",
            name="ck_custom_rule_priority_range",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    rule_code: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        nullable=False,
        index=True,
    )
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    priority: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=100,
        index=True,
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        index=True,
    )
    target_scope: Mapped[RuleTargetScope] = mapped_column(
        Enum(RuleTargetScope, native_enum=False, length=32),
        nullable=False,
        index=True,
    )
    conditions_json: Mapped[dict[str, Any]] = mapped_column(
        PortableJSON,
        nullable=False,
    )
    effect_kind: Mapped[RuleEffectKind] = mapped_column(
        Enum(RuleEffectKind, native_enum=False, length=40),
        nullable=False,
    )
    effect_value_int: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rule_message: Mapped[str] = mapped_column(String(240), nullable=False)
    valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    valid_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_stamp_json: Mapped[dict[str, Any]] = mapped_column(
        PortableJSON,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


class RoleCapabilityGrant(Base):
    """Granular role-based sub-capability matrix managed by MASTER_ADMIN."""

    __tablename__ = "role_capability_grants"
    __table_args__ = (
        UniqueConstraint(
            "role",
            "capability_key",
            name="uq_role_capability_grant",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    role: Mapped[SystemRole] = mapped_column(
        Enum(SystemRole, native_enum=False, length=32),
        nullable=False,
        index=True,
    )
    capability_key: Mapped[RoleCapabilityKey] = mapped_column(
        Enum(RoleCapabilityKey, native_enum=False, length=64),
        nullable=False,
        index=True,
    )
    is_allowed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )
    requires_approver_ticket: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    updated_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_stamp_json: Mapped[dict[str, Any] | None] = mapped_column(
        PortableJSON,
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
