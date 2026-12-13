"""Append-only SHA-256 hash-chained forensic audit writer and tamper verifier."""

import asyncio
import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_value
from core_server.models.audit_ledger import GENESIS_PREV_HASH, ForensicAuditLedger
from core_server.security.crypto_vault import CryptoVault, VaultIntegrityError
from shared_contracts.schemas import (
    ApproverStampRecord,
    AuditLedgerEntryResponse,
    AuditLedgerPageResponse,
)


@dataclass(frozen=True, slots=True)
class AuditChainVerification:
    """Verification report produced by scanning forensic_audit_ledger."""

    valid: bool
    checked_count: int
    corrupted_seq_no: int | None = None
    latest_entry_hash: str | None = None


def _canonical_utc_timestamp(dt: datetime) -> str:
    aware = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return aware.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _compute_payload_digest(
    *,
    actor_id: UUID | None,
    actor_service_no: str,
    actor_role: str,
    approver_stamp_json: dict[str, Any] | None,
    action_type: str,
    target_type: str,
    target_id: str,
    before_json: str | None,
    after_json: str | None,
) -> str:
    canonical = _canonical_json(
        {
            "actor_id": str(actor_id) if actor_id is not None else None,
            "actor_service_no": actor_service_no,
            "actor_role": actor_role,
            "approver_stamp_json": approver_stamp_json,
            "action_type": action_type,
            "target_type": target_type,
            "target_id": target_id,
            "before_json": before_json,
            "after_json": after_json,
        }
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _compute_entry_hash(
    *,
    audit_id: UUID,
    recorded_at: datetime,
    prev_hash: str,
    payload_digest: str,
) -> str:
    material = f"{audit_id}|{_canonical_utc_timestamp(recorded_at)}|{prev_hash}|{payload_digest}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class AuditService:
    """Writes DPDP-scrubbed, AES-256-GCM encrypted, SHA-256 chained audit ledger entries."""

    def __init__(self, vault: CryptoVault) -> None:
        self._vault = vault
        self._chain_lock = asyncio.Lock()

    async def record_event(
        self,
        session: AsyncSession,
        *,
        actor_id: UUID | None,
        actor_service_no: str,
        actor_role: str,
        action_type: str,
        target_type: str,
        target_id: str,
        before_state: Mapping[str, Any] | None = None,
        after_state: Mapping[str, Any] | None = None,
        approver_stamp: ApproverStampRecord | None = None,
        recorded_at: datetime | None = None,
    ) -> ForensicAuditLedger:
        """Scrub, encrypt, hash-chain, and append a forensic audit ledger record."""
        event_ts = (recorded_at or datetime.now(UTC)).astimezone(UTC)
        audit_id = uuid4()

        before_json: str | None = None
        before_encrypted: str | None = None
        if before_state is not None:
            scrubbed_before = scrub_value(dict(before_state))
            before_json = _canonical_json(scrubbed_before)
            before_encrypted = self._vault.encrypt_str(
                before_json,
                aad_context=f"audit:{target_type}:{target_id}:before",
            )

        after_json: str | None = None
        after_encrypted: str | None = None
        if after_state is not None:
            scrubbed_after = scrub_value(dict(after_state))
            after_json = _canonical_json(scrubbed_after)
            after_encrypted = self._vault.encrypt_str(
                after_json,
                aad_context=f"audit:{target_type}:{target_id}:after",
            )

        stamp_json: dict[str, Any] | None = None
        if approver_stamp is not None:
            stamp_json = scrub_value(approver_stamp.model_dump(mode="json"))

        payload_digest = _compute_payload_digest(
            actor_id=actor_id,
            actor_service_no=actor_service_no,
            actor_role=actor_role,
            approver_stamp_json=stamp_json,
            action_type=action_type,
            target_type=target_type,
            target_id=target_id,
            before_json=before_json,
            after_json=after_json,
        )

        async with self._chain_lock:
            tip_stmt = (
                select(ForensicAuditLedger.entry_hash)
                .order_by(ForensicAuditLedger.seq_no.desc())
                .limit(1)
            )
            tip_hash = (await session.execute(tip_stmt)).scalar_one_or_none()
            prev_hash = tip_hash if tip_hash is not None else GENESIS_PREV_HASH
            entry_hash = _compute_entry_hash(
                audit_id=audit_id,
                recorded_at=event_ts,
                prev_hash=prev_hash,
                payload_digest=payload_digest,
            )

            entry = ForensicAuditLedger(
                audit_id=audit_id,
                recorded_at=event_ts,
                actor_id=actor_id,
                actor_service_no=actor_service_no,
                actor_role=actor_role,
                approver_stamp_json=stamp_json,
                action_type=action_type,
                target_type=target_type,
                target_id=target_id,
                before_encrypted=before_encrypted,
                after_encrypted=after_encrypted,
                payload_digest=payload_digest,
                prev_hash=prev_hash,
                entry_hash=entry_hash,
            )
            session.add(entry)
            await session.flush()
            return entry

    async def verify_chain(self, session: AsyncSession) -> AuditChainVerification:
        """Walk every row in seq_no order and validate links, GCM tags, and SHA-256 digests."""
        stmt = select(ForensicAuditLedger).order_by(ForensicAuditLedger.seq_no.asc())
        rows = list((await session.execute(stmt)).scalars().all())

        expected_prev_hash = GENESIS_PREV_HASH
        latest_hash: str | None = None
        checked_count = 0

        for row in rows:
            checked_count += 1
            if not hmac.compare_digest(row.prev_hash, expected_prev_hash):
                return AuditChainVerification(
                    valid=False,
                    checked_count=checked_count,
                    corrupted_seq_no=row.seq_no,
                    latest_entry_hash=latest_hash,
                )

            try:
                before_json = (
                    self._vault.decrypt_str(
                        row.before_encrypted,
                        aad_context=f"audit:{row.target_type}:{row.target_id}:before",
                    )
                    if row.before_encrypted is not None
                    else None
                )
                after_json = (
                    self._vault.decrypt_str(
                        row.after_encrypted,
                        aad_context=f"audit:{row.target_type}:{row.target_id}:after",
                    )
                    if row.after_encrypted is not None
                    else None
                )
            except VaultIntegrityError:
                return AuditChainVerification(
                    valid=False,
                    checked_count=checked_count,
                    corrupted_seq_no=row.seq_no,
                    latest_entry_hash=latest_hash,
                )

            expected_digest = _compute_payload_digest(
                actor_id=row.actor_id,
                actor_service_no=row.actor_service_no,
                actor_role=row.actor_role,
                approver_stamp_json=row.approver_stamp_json,
                action_type=row.action_type,
                target_type=row.target_type,
                target_id=row.target_id,
                before_json=before_json,
                after_json=after_json,
            )
            if not hmac.compare_digest(row.payload_digest, expected_digest):
                return AuditChainVerification(
                    valid=False,
                    checked_count=checked_count,
                    corrupted_seq_no=row.seq_no,
                    latest_entry_hash=latest_hash,
                )

            expected_entry_hash = _compute_entry_hash(
                audit_id=row.audit_id,
                recorded_at=row.recorded_at,
                prev_hash=row.prev_hash,
                payload_digest=row.payload_digest,
            )
            if not hmac.compare_digest(row.entry_hash, expected_entry_hash):
                return AuditChainVerification(
                    valid=False,
                    checked_count=checked_count,
                    corrupted_seq_no=row.seq_no,
                    latest_entry_hash=latest_hash,
                )

            expected_prev_hash = row.entry_hash
            latest_hash = row.entry_hash

        return AuditChainVerification(
            valid=True,
            checked_count=checked_count,
            corrupted_seq_no=None,
            latest_entry_hash=latest_hash,
        )

    def _decrypt_state_dict(
        self,
        ciphertext: str | None,
        *,
        aad_context: str,
    ) -> dict[str, Any] | None:
        if ciphertext is None:
            return None
        try:
            raw_json = self._vault.decrypt_str(ciphertext, aad_context=aad_context)
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                return cast("dict[str, Any]", scrub_value(parsed))
            return cast("dict[str, Any]", scrub_value({"value": parsed}))
        except (VaultIntegrityError, ValueError):
            return {"_decrypt_error": "UNABLE_TO_DECRYPT"}

    async def query_ledger(
        self,
        session: AsyncSession,
        *,
        category: str | None = None,
        action_type: str | None = None,
        actor_service_no: str | None = None,
        target_type: str | None = None,
        search: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> AuditLedgerPageResponse:
        """Query forensic_audit_ledger with filters and decrypt before/after state safely."""
        filters: list[Any] = []
        if action_type and action_type.strip():
            filters.append(ForensicAuditLedger.action_type == action_type.strip().upper())
        if actor_service_no and actor_service_no.strip():
            filters.append(
                ForensicAuditLedger.actor_service_no.ilike(f"%{actor_service_no.strip()}%")
            )
        if target_type and target_type.strip():
            filters.append(ForensicAuditLedger.target_type == target_type.strip().lower())
        if start_time is not None:
            ts_start = (
                start_time.replace(tzinfo=UTC)
                if start_time.tzinfo is None
                else start_time.astimezone(UTC)
            )
            filters.append(ForensicAuditLedger.recorded_at >= ts_start)
        if end_time is not None:
            ts_end = (
                end_time.replace(tzinfo=UTC)
                if end_time.tzinfo is None
                else end_time.astimezone(UTC)
            )
            filters.append(ForensicAuditLedger.recorded_at <= ts_end)

        if category and category.strip().upper() != "ALL":
            cat = category.strip().upper()
            if cat == "AUTH":
                filters.append(
                    or_(
                        ForensicAuditLedger.action_type.like("OPERATOR_%"),
                        ForensicAuditLedger.action_type.like("%LOGIN%"),
                        ForensicAuditLedger.action_type.like("%TICKET%"),
                    )
                )
            elif cat == "DEVICES":
                filters.append(
                    or_(
                        ForensicAuditLedger.target_type.in_(
                            ["devices", "pending_adms_devices", "workstation_nodes"]
                        ),
                        ForensicAuditLedger.action_type.like("DEVICE_%"),
                        ForensicAuditLedger.action_type.like("WORKSTATION_%"),
                        ForensicAuditLedger.action_type.like("ADMS_DEVICE_%"),
                        ForensicAuditLedger.action_type.like("HARDWARE_%"),
                    )
                )
            elif cat == "SECURITY_POLICY":
                filters.append(
                    or_(
                        ForensicAuditLedger.action_type.like("%SPOOF%"),
                        ForensicAuditLedger.action_type.like("%POLICY%"),
                        ForensicAuditLedger.action_type.like("%RULE%"),
                        ForensicAuditLedger.action_type.like("%RELEASE%"),
                        ForensicAuditLedger.action_type.like("%BACKUP%"),
                        ForensicAuditLedger.action_type.like("%TARANG%"),
                        ForensicAuditLedger.action_type.like("%ALERT%"),
                    )
                )
            elif cat == "IDENTITIES":
                filters.append(
                    or_(
                        ForensicAuditLedger.target_type.like("identit%"),
                        ForensicAuditLedger.target_type.like("vehicle%"),
                        ForensicAuditLedger.target_type.like("visitor%"),
                        ForensicAuditLedger.target_type.like("breathalyzer%"),
                    )
                )

        if search and search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                or_(
                    ForensicAuditLedger.action_type.ilike(term),
                    ForensicAuditLedger.actor_service_no.ilike(term),
                    ForensicAuditLedger.actor_role.ilike(term),
                    ForensicAuditLedger.target_type.ilike(term),
                    ForensicAuditLedger.target_id.ilike(term),
                )
            )

        count_stmt = select(func.count(ForensicAuditLedger.seq_no))
        data_stmt = select(ForensicAuditLedger)
        if filters:
            count_stmt = count_stmt.where(*filters)
            data_stmt = data_stmt.where(*filters)

        total_count = int((await session.execute(count_stmt)).scalar_one() or 0)
        rows = (
            (
                await session.execute(
                    data_stmt.order_by(ForensicAuditLedger.seq_no.desc())
                    .limit(limit)
                    .offset(offset)
                )
            )
            .scalars()
            .all()
        )

        entries: list[AuditLedgerEntryResponse] = []
        for row in rows:
            recorded_utc = (
                row.recorded_at.replace(tzinfo=UTC)
                if row.recorded_at.tzinfo is None
                else row.recorded_at.astimezone(UTC)
            )
            entries.append(
                AuditLedgerEntryResponse(
                    id=row.audit_id,
                    seq_no=row.seq_no,
                    created_at=recorded_utc,
                    actor_type=row.actor_role,
                    actor_id=row.actor_service_no,
                    action_type=row.action_type,
                    target_type=row.target_type,
                    target_id=row.target_id,
                    before_state=self._decrypt_state_dict(
                        row.before_encrypted,
                        aad_context=f"audit:{row.target_type}:{row.target_id}:before",
                    ),
                    after_state=self._decrypt_state_dict(
                        row.after_encrypted,
                        aad_context=f"audit:{row.target_type}:{row.target_id}:after",
                    ),
                    approver_stamp=(
                        cast("dict[str, Any]", scrub_value(row.approver_stamp_json))
                        if isinstance(row.approver_stamp_json, dict)
                        else None
                    ),
                    entry_hash=row.entry_hash,
                )
            )

        return AuditLedgerPageResponse(
            items=entries,
            total_count=total_count,
            limit=limit,
            offset=offset,
        )
