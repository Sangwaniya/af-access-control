"""Registered eSSL terminals and Gate x Time-Window access rules."""

from datetime import UTC, datetime, time
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, Enum, Integer, String, Time
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON
from shared_contracts.enums import DeviceDockState, DeviceOperationalMode, LaneType

_ADMS_WEEKDAY_FIELDS: tuple[tuple[str, int], ...] = (
    ("SunTime1", 6),
    ("MonTime1", 0),
    ("TueTime1", 1),
    ("WedTime1", 2),
    ("ThuTime1", 3),
    ("FriTime1", 4),
    ("SatTime1", 5),
)


class HardwareSpoofAlertError(ValueError):
    """Raised when a different serial_number attempts to claim an already-bound MAC address."""


class DeviceRecord(Base):
    """Server-named eSSL Earth Face Pro terminal bound by serial_number and MAC address."""

    __tablename__ = "devices"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    serial_number: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    mac_address: Mapped[str | None] = mapped_column(String(17), unique=True, nullable=True)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    gate_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    lane_type: Mapped[LaneType] = mapped_column(
        Enum(LaneType, native_enum=False, length=32),
        nullable=False,
    )
    operational_mode: Mapped[DeviceOperationalMode] = mapped_column(
        Enum(DeviceOperationalMode, native_enum=False, length=32),
        default=DeviceOperationalMode.BIDIRECTIONAL_GATE,
        nullable=False,
    )
    dock_state: Mapped[DeviceDockState] = mapped_column(
        Enum(DeviceDockState, native_enum=False, length=32),
        default=DeviceDockState.OUTDOOR_MOUNTED,
        nullable=False,
    )
    duplicate_cooldown_sec: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    last_known_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attlog_stamp: Mapped[str] = mapped_column(String(64), default="0", nullable=False)
    operlog_stamp: Mapped[str] = mapped_column(String(64), default="0", nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sync_pending_gate_purge: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sync_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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


class GateAccessWindow(Base):
    """Server-controlled Gate x Time-Window rule compiled to eSSL ADMS timezone slots."""

    __tablename__ = "gate_access_windows"
    __table_args__ = (
        CheckConstraint(
            "adms_timezone_id >= 1 AND adms_timezone_id <= 50",
            name="ck_gate_access_windows_tz_id_range",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    window_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    adms_timezone_id: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    start_time_ist: Mapped[time] = mapped_column(Time, nullable=False)
    end_time_ist: Mapped[time] = mapped_column(Time, nullable=False)
    allowed_weekdays: Mapped[list[int]] = mapped_column(PortableJSON, nullable=False)
    allowed_gate_ids: Mapped[list[str]] = mapped_column(PortableJSON, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    def to_adms_timezone_command(self, cmd_id: int) -> str:
        """Render the tab-delimited ADMS DATA UPDATE timezone command for this window."""
        if cmd_id < 1 or cmd_id > 2_147_483_647:
            raise ValueError("ADMS command ID must be a positive 32-bit integer")

        start_hhmm = self.start_time_ist.hour * 100 + self.start_time_ist.minute
        end_hhmm = self.end_time_ist.hour * 100 + self.end_time_ist.minute
        encoded_span = (start_hhmm << 16) | end_hhmm
        permitted_days = set(self.allowed_weekdays)

        day_parts = [
            f"{field_name}={encoded_span if py_day in permitted_days else 0}"
            for field_name, py_day in _ADMS_WEEKDAY_FIELDS
        ]
        return "\t".join(
            [
                f"C:{cmd_id}:DATA UPDATE timezone",
                f"TimezoneId={self.adms_timezone_id}",
                *day_parts,
            ]
        )


class PendingAdmsDevice(Base):
    """Quarantined unapproved ADMS terminal discovered on the LAN awaiting MASTER_ADMIN approval."""

    __tablename__ = "pending_adms_devices"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    serial_number: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    mac_address: Mapped[str | None] = mapped_column(String(17), nullable=True)
    last_known_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )
    seen_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    rejected_reason: Mapped[str] = mapped_column(
        String(160),
        default="UNREGISTERED DEVICE",
        nullable=False,
    )
