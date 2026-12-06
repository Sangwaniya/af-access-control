"""Monthly range-partitioned gate_transactions model and PostgreSQL 16 DDL builder."""

import hashlib
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Enum, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON
from shared_contracts.enums import PresenceState, PunchDecision, VerificationMethod


def compute_event_uid(
    device_serial: str,
    device_pin: int,
    event_time: datetime,
    decision: PunchDecision,
) -> str:
    """Compute deterministic 64-char SHA-256 deduplication key for a gate event."""
    canonical = f"{device_serial}|{device_pin}|{event_time.isoformat()}|{decision.value}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_monthly_partition_ddl(year: int, month: int) -> list[str]:
    """Generate idempotent PostgreSQL 16 partition + BRIN/BTREE index DDL for a month."""
    if year < 2000 or year > 2100:
        raise ValueError("year must be within 2000..2100")
    if month < 1 or month > 12:
        raise ValueError("month must be within 1..12")

    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    start_bound = f"{year:04d}-{month:02d}-01T00:00:00+05:30"
    end_bound = f"{next_year:04d}-{next_month:02d}-01T00:00:00+05:30"
    partition_name = f"gate_transactions_y{year:04d}m{month:02d}"

    return [
        (
            f"CREATE TABLE IF NOT EXISTS {partition_name} "
            f"PARTITION OF gate_transactions "
            f"FOR VALUES FROM ('{start_bound}') TO ('{end_bound}');"
        ),
        (
            f"CREATE INDEX IF NOT EXISTS ix_{partition_name}_event_time_brin "
            f"ON {partition_name} USING BRIN (event_time);"
        ),
        (
            f"CREATE INDEX IF NOT EXISTS ix_{partition_name}_identity_time "
            f"ON {partition_name} (identity_id, event_time DESC);"
        ),
    ]


class GateTransaction(Base):
    """Idempotent range-partitioned log of gate scans, decisions, and pass approvals."""

    __tablename__ = "gate_transactions"
    __table_args__ = (
        UniqueConstraint("event_time", "event_uid", name="uq_gate_transactions_time_uid"),
        {"postgresql_partition_by": "RANGE (event_time)"},
    )

    event_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        primary_key=True,
        nullable=False,
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4, nullable=False)
    event_uid: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    device_serial: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    device_display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    gate_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    device_pin: Mapped[int] = mapped_column(Integer, nullable=False)
    identity_id: Mapped[UUID | None] = mapped_column(index=True, nullable=True)
    service_no_snapshot: Mapped[str | None] = mapped_column(String(64), nullable=True)
    full_name_snapshot: Mapped[str | None] = mapped_column(String(160), nullable=True)
    category_snapshot: Mapped[str | None] = mapped_column(String(32), nullable=True)
    verify_method: Mapped[VerificationMethod] = mapped_column(
        Enum(VerificationMethod, native_enum=False, length=32),
        nullable=False,
    )
    decision: Mapped[PunchDecision] = mapped_column(
        Enum(PunchDecision, native_enum=False, length=32),
        nullable=False,
    )
    resulting_presence: Mapped[PresenceState | None] = mapped_column(
        Enum(PresenceState, native_enum=False, length=16),
        nullable=True,
    )
    approver_lineage_snapshot: Mapped[dict[str, Any] | None] = mapped_column(
        PortableJSON,
        nullable=True,
    )
    raw_payload_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
