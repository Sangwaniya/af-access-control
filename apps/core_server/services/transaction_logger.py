"""Idempotent writer and filtered query service for partitioned gate_transactions."""

import asyncio
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_text, scrub_value
from core_server.models.transaction import (
    GateTransaction,
    build_monthly_partition_ddl,
    compute_event_uid,
)
from core_server.security.crypto_vault import CryptoVault
from shared_contracts.enums import PresenceState, PunchDecision, VerificationMethod
from shared_contracts.schemas import ApprovalLineageSummary, ApproverStampRecord

_IST_TZ = ZoneInfo("Asia/Kolkata")


class TransactionLogger:
    """Persists gate punch and pass-gate initial IN events idempotently."""

    def __init__(self, vault: CryptoVault) -> None:
        self._vault = vault
        self._partition_lock = asyncio.Lock()
        self._ensured_pg_partitions: set[tuple[int, int]] = set()

    async def _ensure_pg_partition(self, session: AsyncSession, event_time: datetime) -> None:
        bind = session.get_bind()
        if bind is None or bind.dialect.name != "postgresql":
            return
        aware_utc = event_time.replace(tzinfo=UTC) if event_time.tzinfo is None else event_time
        ist_dt = aware_utc.astimezone(_IST_TZ)
        if ist_dt.year < 2000 or ist_dt.year > 2100:
            return
        part_key = (ist_dt.year, ist_dt.month)
        if part_key in self._ensured_pg_partitions:
            return
        async with self._partition_lock:
            if part_key in self._ensured_pg_partitions:
                return
            async with session.begin_nested():
                for ddl in build_monthly_partition_ddl(ist_dt.year, ist_dt.month):
                    await session.execute(text(ddl))
            self._ensured_pg_partitions.add(part_key)

    async def log_transaction(
        self,
        session: AsyncSession,
        *,
        event_time: datetime,
        device_serial: str,
        device_display_name: str,
        gate_id: str,
        device_pin: int,
        verify_method: VerificationMethod,
        decision: PunchDecision,
        resulting_presence: PresenceState | None = None,
        identity_id: UUID | None = None,
        service_no_snapshot: str | None = None,
        full_name_snapshot: str | None = None,
        category_snapshot: str | None = None,
        approver_lineage: ApprovalLineageSummary
        | ApproverStampRecord
        | Mapping[str, Any]
        | None = None,
        raw_payload: Mapping[str, Any] | str | None = None,
    ) -> tuple[GateTransaction, bool]:
        """Insert a gate transaction or return existing row when event_uid already exists."""
        normalized_serial = device_serial.strip().upper()
        event_uid = compute_event_uid(normalized_serial, device_pin, event_time, decision)

        existing_stmt = (
            select(GateTransaction).where(GateTransaction.event_uid == event_uid).limit(1)
        )
        existing = (await session.execute(existing_stmt)).scalar_one_or_none()
        if existing is not None:
            return (existing, False)

        lineage_snapshot: dict[str, Any] | None = None
        if isinstance(approver_lineage, ApprovalLineageSummary | ApproverStampRecord):
            lineage_snapshot = scrub_value(approver_lineage.model_dump(mode="json"))
        elif approver_lineage is not None:
            lineage_snapshot = scrub_value(dict(approver_lineage))

        encrypted_raw: str | None = None
        if isinstance(raw_payload, Mapping):
            scrubbed_payload = scrub_value(dict(raw_payload))
            serialized = json.dumps(
                scrubbed_payload,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
            encrypted_raw = self._vault.encrypt_str(
                serialized,
                aad_context=f"gate_tx:{event_uid}",
            )
        elif isinstance(raw_payload, str):
            encrypted_raw = self._vault.encrypt_str(
                scrub_text(raw_payload),
                aad_context=f"gate_tx:{event_uid}",
            )

        await self._ensure_pg_partition(session, event_time)

        tx = GateTransaction(
            event_time=event_time,
            event_uid=event_uid,
            device_serial=normalized_serial,
            device_display_name=device_display_name.strip(),
            gate_id=gate_id.strip(),
            device_pin=device_pin,
            identity_id=identity_id,
            service_no_snapshot=service_no_snapshot,
            full_name_snapshot=full_name_snapshot,
            category_snapshot=category_snapshot,
            verify_method=verify_method,
            decision=decision,
            resulting_presence=resulting_presence,
            approver_lineage_snapshot=lineage_snapshot,
            raw_payload_encrypted=encrypted_raw,
        )
        session.add(tx)
        await session.flush()
        return (tx, True)

    async def record_gate_transaction(
        self,
        session: AsyncSession,
        *,
        event_time: datetime,
        device_serial: str,
        device_display_name: str,
        gate_id: str,
        device_pin: int,
        verify_method: VerificationMethod,
        decision: PunchDecision,
        resulting_presence: PresenceState | None = None,
        identity_id: UUID | None = None,
        service_no_snapshot: str | None = None,
        full_name_snapshot: str | None = None,
        category_snapshot: str | None = None,
        approver_lineage: ApprovalLineageSummary
        | ApproverStampRecord
        | Mapping[str, Any]
        | None = None,
        raw_payload: Mapping[str, Any] | str | None = None,
    ) -> tuple[GateTransaction, bool]:
        """Record a gate transaction or Pass Gate initial ACCEPTED_IN idempotently."""
        return await self.log_transaction(
            session,
            event_time=event_time,
            device_serial=device_serial,
            device_display_name=device_display_name,
            gate_id=gate_id,
            device_pin=device_pin,
            verify_method=verify_method,
            decision=decision,
            resulting_presence=resulting_presence,
            identity_id=identity_id,
            service_no_snapshot=service_no_snapshot,
            full_name_snapshot=full_name_snapshot,
            category_snapshot=category_snapshot,
            approver_lineage=approver_lineage,
            raw_payload=raw_payload,
        )

    async def query_transactions(
        self,
        session: AsyncSession,
        *,
        gate_id: str | None = None,
        device_serial: str | None = None,
        identity_id: UUID | None = None,
        service_no_snapshot: str | None = None,
        decision: PunchDecision | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[GateTransaction]:
        """Query logged gate transactions with optional gate, device, identity, and time filters."""
        stmt = select(GateTransaction)
        if gate_id is not None and gate_id.strip():
            stmt = stmt.where(GateTransaction.gate_id == gate_id.strip().upper())
        if device_serial is not None and device_serial.strip():
            stmt = stmt.where(GateTransaction.device_serial == device_serial.strip().upper())
        if identity_id is not None:
            stmt = stmt.where(GateTransaction.identity_id == identity_id)
        if service_no_snapshot is not None and service_no_snapshot.strip():
            stmt = stmt.where(
                GateTransaction.service_no_snapshot.ilike(f"%{service_no_snapshot.strip()}%")
            )
        if decision is not None:
            stmt = stmt.where(GateTransaction.decision == decision)
        if start_time is not None:
            stmt = stmt.where(GateTransaction.event_time >= start_time)
        if end_time is not None:
            stmt = stmt.where(GateTransaction.event_time <= end_time)

        stmt = stmt.order_by(GateTransaction.event_time.desc()).limit(limit).offset(offset)
        return list((await session.execute(stmt)).scalars().all())
