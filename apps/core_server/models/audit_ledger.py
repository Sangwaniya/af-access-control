"""Append-only SHA-256 hash-chained forensic audit ledger model and SQLite triggers."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, DateTime, Integer, String, Table, Text, event, text
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON

GENESIS_PREV_HASH = "0" * 64


class ForensicAuditLedger(Base):
    """Tamper-evident append-only audit ledger protected by DB immutability triggers."""

    __tablename__ = "forensic_audit_ledger"

    seq_no: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_id: Mapped[UUID] = mapped_column(unique=True, default=uuid4, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_id: Mapped[UUID | None] = mapped_column(nullable=True)
    actor_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    approver_stamp_json: Mapped[dict[str, Any] | None] = mapped_column(PortableJSON, nullable=True)
    action_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(128), nullable=False)
    before_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)


_SQLITE_NO_UPDATE_SQL = """
CREATE TRIGGER IF NOT EXISTS trg_forensic_audit_no_update
BEFORE UPDATE ON forensic_audit_ledger
BEGIN
    SELECT RAISE(ABORT, 'forensic_audit_ledger is append-only: UPDATE forbidden');
END;
"""

_SQLITE_NO_DELETE_SQL = """
CREATE TRIGGER IF NOT EXISTS trg_forensic_audit_no_delete
BEFORE DELETE ON forensic_audit_ledger
BEGIN
    SELECT RAISE(ABORT, 'forensic_audit_ledger is append-only: DELETE forbidden');
END;
"""


def _install_sqlite_immutability_triggers(
    target: Table,
    connection: Connection,
    **_: object,
) -> None:
    """Install SQLite BEFORE UPDATE / DELETE abort triggers after table creation."""
    del target
    if connection.dialect.name != "sqlite":
        return
    connection.execute(text(_SQLITE_NO_UPDATE_SQL))
    connection.execute(text(_SQLITE_NO_DELETE_SQL))


event.listen(
    ForensicAuditLedger.__table__,
    "after_create",
    _install_sqlite_immutability_triggers,
)
