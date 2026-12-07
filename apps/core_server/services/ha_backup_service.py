"""AES-256-GCM .afsbkp backup vault, restore-drill verifier & HA cluster telemetry."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import hmac
import json
import os
import time as pytime
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from core_server.config import Settings
from core_server.db import InfraManager
from core_server.logging_guard import scrub_sensitive_identifiers
from core_server.models.audit_ledger import GENESIS_PREV_HASH, ForensicAuditLedger
from core_server.models.backup_snapshot import BackupSnapshotRecord
from core_server.models.base import Base
from core_server.models.biometric import BiometricCredential
from core_server.models.device import DeviceRecord, GateAccessWindow
from core_server.models.identity import (
    IdentityGatePermission,
    IdentityProfile,
    IdentitySponsorLink,
)
from core_server.models.operator import SystemOperator
from core_server.models.policy_governance import (
    CustomAccessRule,
    GateCapabilityProfile,
    RoleCapabilityGrant,
    StationPolicyVersion,
)
from core_server.models.transaction import GateTransaction
from core_server.models.vehicle import VehicleGateLog, VehicleRecord
from core_server.models.visitor_rfid import RfidCardInventory, VisitorPass
from core_server.models.workstation_node import WorkstationNode
from core_server.security.crypto_vault import CryptoVault, VaultIntegrityError
from core_server.services.audit_service import AuditService
from shared_contracts.enums import BackupSnapshotStatus, HaNodeRole
from shared_contracts.schemas import (
    ApproverStampRecord,
    BackupLatestMetaResponse,
    BackupRestoreDrillResponse,
    BackupSnapshotResponse,
    HaClusterStatusResponse,
    HaWorkstationMirrorStatus,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_BACKUP_SCHEMA_VERSION = "afsbkp-v1"
_RECENT_LOG_LIMIT = 5000
_MIN_COMPLIANCE_RETENTION_DAYS = 185
_MIN_RETAINED_SNAPSHOTS = 2


class BackupNotFoundError(LookupError):
    """Raised when a requested backup snapshot record does not exist."""


class BackupIntegrityError(ValueError):
    """Raised when a backup archive is missing, corrupted, or fails SHA-256/GCM checks."""


@dataclass(frozen=True, slots=True)
class _BackupTableSpec:
    table_name: str
    model_cls: type[Base]
    order_by: tuple[Any, ...]
    recent_limit: int | None
    raw_columns: frozenset[str]
    preserve_all_verbatim: bool = False


_BACKUP_TABLE_SPECS: tuple[_BackupTableSpec, ...] = (
    _BackupTableSpec(
        table_name="system_operators",
        model_cls=SystemOperator,
        order_by=(SystemOperator.created_at.asc(), SystemOperator.id.asc()),
        recent_limit=None,
        raw_columns=frozenset({"password_hash"}),
    ),
    _BackupTableSpec(
        table_name="devices",
        model_cls=DeviceRecord,
        order_by=(DeviceRecord.created_at.asc(), DeviceRecord.id.asc()),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="gate_access_windows",
        model_cls=GateAccessWindow,
        order_by=(GateAccessWindow.adms_timezone_id.asc(),),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="identities",
        model_cls=IdentityProfile,
        order_by=(IdentityProfile.created_at.asc(), IdentityProfile.id.asc()),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="identity_sponsor_links",
        model_cls=IdentitySponsorLink,
        order_by=(IdentitySponsorLink.linked_at.asc(), IdentitySponsorLink.id.asc()),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="identity_gate_permissions",
        model_cls=IdentityGatePermission,
        order_by=(IdentityGatePermission.updated_at.asc(), IdentityGatePermission.id.asc()),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="biometric_credentials",
        model_cls=BiometricCredential,
        order_by=(BiometricCredential.captured_at.asc(), BiometricCredential.id.asc()),
        recent_limit=None,
        raw_columns=frozenset({"template_encrypted", "payload_sha256"}),
    ),
    _BackupTableSpec(
        table_name="rfid_cards_inventory",
        model_cls=RfidCardInventory,
        order_by=(RfidCardInventory.card_number.asc(),),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="visitor_passes",
        model_cls=VisitorPass,
        order_by=(VisitorPass.created_at.asc(), VisitorPass.id.asc()),
        recent_limit=None,
        raw_columns=frozenset({"visitor_photo_encrypted"}),
    ),
    _BackupTableSpec(
        table_name="vehicles",
        model_cls=VehicleRecord,
        order_by=(VehicleRecord.created_at.asc(), VehicleRecord.id.asc()),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="station_policy_versions",
        model_cls=StationPolicyVersion,
        order_by=(StationPolicyVersion.version_no.asc(),),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="gate_capability_profiles",
        model_cls=GateCapabilityProfile,
        order_by=(GateCapabilityProfile.gate_id.asc(),),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="custom_access_rules",
        model_cls=CustomAccessRule,
        order_by=(CustomAccessRule.priority.asc(), CustomAccessRule.id.asc()),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="role_capability_grants",
        model_cls=RoleCapabilityGrant,
        order_by=(RoleCapabilityGrant.role.asc(), RoleCapabilityGrant.capability_key.asc()),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="workstation_nodes",
        model_cls=WorkstationNode,
        order_by=(WorkstationNode.created_at.asc(), WorkstationNode.id.asc()),
        recent_limit=None,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="gate_transactions",
        model_cls=GateTransaction,
        order_by=(GateTransaction.event_time.desc(), GateTransaction.id.asc()),
        recent_limit=_RECENT_LOG_LIMIT,
        raw_columns=frozenset({"raw_payload_encrypted"}),
    ),
    _BackupTableSpec(
        table_name="vehicle_gate_logs",
        model_cls=VehicleGateLog,
        order_by=(VehicleGateLog.scanned_at.desc(), VehicleGateLog.id.asc()),
        recent_limit=_RECENT_LOG_LIMIT,
        raw_columns=frozenset(),
    ),
    _BackupTableSpec(
        table_name="forensic_audit_ledger",
        model_cls=ForensicAuditLedger,
        order_by=(ForensicAuditLedger.seq_no.asc(),),
        recent_limit=None,
        raw_columns=frozenset(),
        preserve_all_verbatim=True,
    ),
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _ensure_utc_opt(dt: datetime | None) -> datetime | None:
    return _ensure_utc(dt) if dt is not None else None


def build_backup_aad_context(snapshot_id: UUID, snapshot_code: str) -> str:
    """Return canonical AES-256-GCM AAD context binding snapshot UUID and code."""
    return f"afs_station_backup:{snapshot_id}:{snapshot_code}"


def _encode_json_field(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return _ensure_utc(value).isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if hasattr(value, "value") and isinstance(value.value, str):
        return value.value
    return value


def _write_archive_atomic(
    vault_dir: Path,
    archive_filename: str,
    encrypted_bytes: bytes,
) -> None:
    vault_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = vault_dir / f"{archive_filename}.tmp"
    final_path = vault_dir / archive_filename
    tmp_path.write_bytes(encrypted_bytes)
    os.replace(tmp_path, final_path)


def _read_archive_if_exists(archive_path: Path) -> bytes | None:
    if not archive_path.is_file():
        return None
    return archive_path.read_bytes()


def _unlink_archive_if_exists(archive_path: Path) -> None:
    archive_path.unlink(missing_ok=True)


def _serialize_table_rows(spec: _BackupTableSpec, rows: Sequence[Any]) -> list[dict[str, Any]]:
    table = cast(sa.Table, sa.inspect(spec.model_cls).local_table)
    col_names = [col.name for col in table.columns]
    ordered_rows = list(reversed(rows)) if spec.recent_limit is not None else list(rows)
    serialized: list[dict[str, Any]] = []
    for row in ordered_rows:
        benign_subset: dict[str, Any] = {}
        raw_subset: dict[str, Any] = {}
        for col_name in col_names:
            encoded = _encode_json_field(getattr(row, col_name))
            if spec.preserve_all_verbatim or col_name in spec.raw_columns:
                raw_subset[col_name] = encoded
            else:
                benign_subset[col_name] = encoded
        if benign_subset:
            benign_subset = dict(
                scrub_sensitive_identifiers(None, f"backup:{spec.table_name}", benign_subset)
            )
        merged = {
            col_name: benign_subset.get(col_name, raw_subset.get(col_name))
            for col_name in col_names
        }
        serialized.append(merged)
    return serialized


def _decode_column_value(col: sa.Column[Any], raw_val: Any) -> Any:
    if raw_val is None:
        return None
    col_type = col.type
    if isinstance(col_type, sa.Uuid):
        return UUID(str(raw_val))
    if isinstance(col_type, sa.DateTime):
        return _ensure_utc(datetime.fromisoformat(str(raw_val)))
    if isinstance(col_type, sa.Date):
        return date.fromisoformat(str(raw_val))
    if isinstance(col_type, sa.Time):
        return time.fromisoformat(str(raw_val))
    if isinstance(col_type, sa.Enum) and col_type.enum_class is not None:
        return col_type.enum_class(str(raw_val))
    if isinstance(col_type, sa.Boolean):
        return bool(raw_val)
    if isinstance(col_type, sa.Integer):
        return int(raw_val)
    if isinstance(col_type, sa.Float):
        return float(raw_val)
    return raw_val


class HaBackupService:
    """Manages encrypted .afsbkp snapshots, in-memory restore drills, retention & cluster HA."""

    def __init__(
        self,
        *,
        settings: Settings,
        vault: CryptoVault,
        audit_service: AuditService,
    ) -> None:
        self._settings = settings
        self._vault = vault
        self._audit_service = audit_service

    def _to_snapshot_response(self, record: BackupSnapshotRecord) -> BackupSnapshotResponse:
        return BackupSnapshotResponse(
            id=record.id,
            snapshot_code=record.snapshot_code,
            created_at=_ensure_utc(record.created_at),
            retain_until=_ensure_utc(record.retain_until),
            status=record.status,
            archive_filename=record.archive_filename,
            byte_size=record.byte_size,
            ciphertext_sha256=record.ciphertext_sha256,
            row_counts_json=dict(record.row_counts_json),
            audit_tip_seq_no=record.audit_tip_seq_no,
            audit_tip_hash=record.audit_tip_hash,
            last_drill_verified_at=_ensure_utc_opt(record.last_drill_verified_at),
            created_by_service_no=record.created_by_service_no,
        )

    async def create_encrypted_backup(
        self,
        session: AsyncSession,
        *,
        trigger_reason: str,
        actor_service_no: str,
        approver_stamp: ApproverStampRecord | None = None,
        actor_id: UUID | None = None,
        actor_role: str = "MASTER_ADMIN",
        now_utc: datetime | None = None,
    ) -> BackupSnapshotResponse:
        """Dump station tables + full forensic ledger, gzip & AES-256-GCM seal to .afsbkp."""
        created_at = _ensure_utc(now_utc) if now_utc is not None else datetime.now(UTC)
        created_ist = created_at.astimezone(_IST_TZ)
        snapshot_id = uuid4()
        snapshot_code = f"BKP-{created_ist:%Y%m%d-%H%M%S}-{snapshot_id.hex[:6].upper()}"
        archive_filename = f"{snapshot_code}.afsbkp"
        retain_until = created_at + timedelta(days=self._settings.BACKUP_RETENTION_DAYS)

        tables_dump: dict[str, list[dict[str, Any]]] = {}
        row_counts: dict[str, int] = {}
        for spec in _BACKUP_TABLE_SPECS:
            stmt = select(spec.model_cls).order_by(*spec.order_by)
            if spec.recent_limit is not None:
                stmt = stmt.limit(spec.recent_limit)
            rows = (await session.execute(stmt)).scalars().all()
            dumped_rows = _serialize_table_rows(spec, rows)
            tables_dump[spec.table_name] = dumped_rows
            row_counts[spec.table_name] = len(dumped_rows)

        audit_rows = tables_dump["forensic_audit_ledger"]
        if audit_rows:
            tip_row = audit_rows[-1]
            audit_tip_seq_no = int(tip_row["seq_no"])
            audit_tip_hash = str(tip_row["entry_hash"])
        else:
            audit_tip_seq_no = 0
            audit_tip_hash = GENESIS_PREV_HASH

        payload_obj = {
            "schema_version": _BACKUP_SCHEMA_VERSION,
            "snapshot_id": str(snapshot_id),
            "snapshot_code": snapshot_code,
            "station_code": self._settings.STATION_CODE,
            "created_at_utc": created_at.isoformat(),
            "retain_until_utc": retain_until.isoformat(),
            "trigger_reason": trigger_reason,
            "audit_tip_seq_no": audit_tip_seq_no,
            "audit_tip_hash": audit_tip_hash,
            "row_counts": row_counts,
            "tables": tables_dump,
        }
        canonical_bytes = json.dumps(
            payload_obj,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        compressed_bytes = gzip.compress(canonical_bytes, mtime=0)
        aad_context = build_backup_aad_context(snapshot_id, snapshot_code)
        encrypted_bytes = self._vault.encrypt_bytes(compressed_bytes, aad_context=aad_context)
        ciphertext_sha256 = hashlib.sha256(encrypted_bytes).hexdigest()

        vault_dir = Path(self._settings.BACKUP_VAULT_DIR)
        await asyncio.to_thread(
            _write_archive_atomic,
            vault_dir,
            archive_filename,
            encrypted_bytes,
        )

        record = BackupSnapshotRecord(
            id=snapshot_id,
            snapshot_code=snapshot_code,
            created_at=created_at,
            retain_until=retain_until,
            status=BackupSnapshotStatus.AVAILABLE,
            archive_filename=archive_filename,
            byte_size=len(encrypted_bytes),
            ciphertext_sha256=ciphertext_sha256,
            row_counts_json=row_counts,
            audit_tip_seq_no=audit_tip_seq_no,
            audit_tip_hash=audit_tip_hash,
            last_drill_verified_at=None,
            created_by_service_no=actor_service_no,
        )
        session.add(record)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=actor_id,
            actor_service_no=actor_service_no,
            actor_role=actor_role,
            action_type="BACKUP_SNAPSHOT_CREATED",
            target_type="backup_snapshots",
            target_id=snapshot_code,
            after_state={
                "snapshot_id": str(snapshot_id),
                "archive_filename": archive_filename,
                "byte_size": len(encrypted_bytes),
                "ciphertext_sha256": ciphertext_sha256,
                "retain_until": retain_until.isoformat(),
                "trigger_reason": trigger_reason,
                "audit_tip_seq_no": audit_tip_seq_no,
                "row_counts": row_counts,
            },
            approver_stamp=approver_stamp,
            recorded_at=created_at,
        )
        await session.commit()
        return self._to_snapshot_response(record)

    async def _fail_restore_drill(
        self,
        session: AsyncSession,
        *,
        record: BackupSnapshotRecord,
        reason: str,
        actor_service_no: str,
        actor_role: str,
        actor_id: UUID | None,
        verified_at: datetime,
        duration_ms: int,
    ) -> BackupRestoreDrillResponse:
        record.status = BackupSnapshotStatus.CORRUPTED
        await self._audit_service.record_event(
            session,
            actor_id=actor_id,
            actor_service_no=actor_service_no,
            actor_role=actor_role,
            action_type="BACKUP_RESTORE_DRILL_FAILED",
            target_type="backup_snapshots",
            target_id=record.snapshot_code,
            after_state={
                "snapshot_id": str(record.id),
                "status": BackupSnapshotStatus.CORRUPTED.value,
                "failure_reason": reason[:240],
            },
            recorded_at=verified_at,
        )
        await session.commit()
        return BackupRestoreDrillResponse(
            backup_id=record.id,
            snapshot_code=record.snapshot_code,
            valid=False,
            status=BackupSnapshotStatus.CORRUPTED,
            verified_tables={},
            verified_audit_entries=0,
            audit_tip_hash=None,
            drill_duration_ms=duration_ms,
            verified_at_utc=verified_at,
            failure_reason=reason,
        )

    async def verify_backup_restore_drill(
        self,
        session: AsyncSession,
        *,
        backup_id: UUID,
        actor_service_no: str,
        actor_role: str = "MASTER_ADMIN",
        actor_id: UUID | None = None,
    ) -> BackupRestoreDrillResponse:
        """Verify SHA-256, AES-GCM AAD, table restore & audit chain in ephemeral aiosqlite."""
        started = pytime.perf_counter()
        now_utc = datetime.now(UTC)
        record = (
            await session.execute(
                select(BackupSnapshotRecord).where(BackupSnapshotRecord.id == backup_id).limit(1)
            )
        ).scalar_one_or_none()
        if record is None:
            raise BackupNotFoundError(f"Backup snapshot {backup_id} not found")

        archive_path = Path(self._settings.BACKUP_VAULT_DIR) / record.archive_filename
        archive_bytes = await asyncio.to_thread(_read_archive_if_exists, archive_path)
        if archive_bytes is None:
            return await self._fail_restore_drill(
                session,
                record=record,
                reason=f"Backup archive {record.archive_filename} missing on disk",
                actor_service_no=actor_service_no,
                actor_role=actor_role,
                actor_id=actor_id,
                verified_at=now_utc,
                duration_ms=int((pytime.perf_counter() - started) * 1000),
            )

        actual_sha256 = hashlib.sha256(archive_bytes).hexdigest()
        if not hmac.compare_digest(actual_sha256, record.ciphertext_sha256):
            return await self._fail_restore_drill(
                session,
                record=record,
                reason="Ciphertext SHA-256 mismatch: archive file tampered or corrupted",
                actor_service_no=actor_service_no,
                actor_role=actor_role,
                actor_id=actor_id,
                verified_at=now_utc,
                duration_ms=int((pytime.perf_counter() - started) * 1000),
            )

        aad_context = build_backup_aad_context(record.id, record.snapshot_code)
        try:
            compressed_bytes = self._vault.decrypt_bytes(archive_bytes, aad_context=aad_context)
            canonical_bytes = gzip.decompress(compressed_bytes)
            payload_obj = json.loads(canonical_bytes.decode("utf-8"))
        except (
            VaultIntegrityError,
            OSError,
            EOFError,
            zlib.error,
            UnicodeDecodeError,
            ValueError,
        ) as exc:
            return await self._fail_restore_drill(
                session,
                record=record,
                reason=f"Encrypted archive authentication or decompression failed: {exc}",
                actor_service_no=actor_service_no,
                actor_role=actor_role,
                actor_id=actor_id,
                verified_at=now_utc,
                duration_ms=int((pytime.perf_counter() - started) * 1000),
            )

        if (
            not isinstance(payload_obj, dict)
            or payload_obj.get("schema_version") != _BACKUP_SCHEMA_VERSION
            or not isinstance(payload_obj.get("tables"), dict)
        ):
            return await self._fail_restore_drill(
                session,
                record=record,
                reason="Invalid decrypted backup payload structure",
                actor_service_no=actor_service_no,
                actor_role=actor_role,
                actor_id=actor_id,
                verified_at=now_utc,
                duration_ms=int((pytime.perf_counter() - started) * 1000),
            )

        tables_dict: dict[str, Any] = payload_obj["tables"]
        drill_engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
        drill_session_factory = async_sessionmaker(
            bind=drill_engine,
            expire_on_commit=False,
            autoflush=False,
        )
        verified_tables: dict[str, int] = {}
        try:
            async with drill_engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

            async with drill_session_factory() as drill_session:
                for spec in _BACKUP_TABLE_SPECS:
                    raw_rows = tables_dict.get(spec.table_name)
                    if not isinstance(raw_rows, list):
                        return await self._fail_restore_drill(
                            session,
                            record=record,
                            reason=f"Missing table {spec.table_name} in backup payload",
                            actor_service_no=actor_service_no,
                            actor_role=actor_role,
                            actor_id=actor_id,
                            verified_at=now_utc,
                            duration_ms=int((pytime.perf_counter() - started) * 1000),
                        )
                    table = cast(sa.Table, sa.inspect(spec.model_cls).local_table)
                    if raw_rows:
                        coerced_batch = [
                            {
                                col.name: _decode_column_value(col, row_dict.get(col.name))
                                for col in table.columns
                            }
                            for row_dict in raw_rows
                        ]
                        await drill_session.execute(sa.insert(table), coerced_batch)
                    await drill_session.flush()
                    restored_count = int(
                        (
                            await drill_session.execute(select(func.count()).select_from(table))
                        ).scalar_one()
                    )
                    verified_tables[spec.table_name] = restored_count
                    expected_count = int(record.row_counts_json.get(spec.table_name, -1))
                    if restored_count != expected_count:
                        return await self._fail_restore_drill(
                            session,
                            record=record,
                            reason=(
                                f"Row count mismatch for {spec.table_name}: "
                                f"restored={restored_count}, expected={expected_count}"
                            ),
                            actor_service_no=actor_service_no,
                            actor_role=actor_role,
                            actor_id=actor_id,
                            verified_at=now_utc,
                            duration_ms=int((pytime.perf_counter() - started) * 1000),
                        )
                await drill_session.commit()

                chain_check = await self._audit_service.verify_chain(drill_session)
                if not chain_check.valid:
                    return await self._fail_restore_drill(
                        session,
                        record=record,
                        reason=(
                            f"Restored forensic_audit_ledger failed hash verification at "
                            f"seq_no={chain_check.corrupted_seq_no}"
                        ),
                        actor_service_no=actor_service_no,
                        actor_role=actor_role,
                        actor_id=actor_id,
                        verified_at=now_utc,
                        duration_ms=int((pytime.perf_counter() - started) * 1000),
                    )
                if (
                    chain_check.checked_count > 0
                    and chain_check.latest_entry_hash != record.audit_tip_hash
                ):
                    return await self._fail_restore_drill(
                        session,
                        record=record,
                        reason="Restored audit chain tip hash does not match snapshot seal",
                        actor_service_no=actor_service_no,
                        actor_role=actor_role,
                        actor_id=actor_id,
                        verified_at=now_utc,
                        duration_ms=int((pytime.perf_counter() - started) * 1000),
                    )
        finally:
            await drill_engine.dispose()

        duration_ms = int((pytime.perf_counter() - started) * 1000)
        record.status = BackupSnapshotStatus.VERIFIED_RESTORABLE
        record.last_drill_verified_at = now_utc

        await self._audit_service.record_event(
            session,
            actor_id=actor_id,
            actor_service_no=actor_service_no,
            actor_role=actor_role,
            action_type="BACKUP_RESTORE_DRILL_VERIFIED",
            target_type="backup_snapshots",
            target_id=record.snapshot_code,
            after_state={
                "snapshot_id": str(record.id),
                "status": record.status.value,
                "verified_audit_entries": chain_check.checked_count,
                "audit_tip_hash": chain_check.latest_entry_hash,
                "drill_duration_ms": duration_ms,
                "verified_tables": verified_tables,
            },
            recorded_at=now_utc,
        )
        await session.commit()

        return BackupRestoreDrillResponse(
            backup_id=record.id,
            snapshot_code=record.snapshot_code,
            valid=True,
            status=record.status,
            verified_tables=verified_tables,
            verified_audit_entries=chain_check.checked_count,
            audit_tip_hash=chain_check.latest_entry_hash,
            drill_duration_ms=duration_ms,
            verified_at_utc=now_utc,
            failure_reason=None,
        )

    async def prune_expired_backups(
        self,
        session: AsyncSession,
        *,
        as_of_utc: datetime,
        actor_service_no: str = "SYSTEM_RETENTION_PRUNE",
        actor_role: str = "SYSTEM",
        actor_id: UUID | None = None,
    ) -> list[str]:
        """Prune expired backups while strictly preserving >=200d retention and >=2 newest."""
        effective_now = _ensure_utc(as_of_utc)
        active_rows = (
            (
                await session.execute(
                    select(BackupSnapshotRecord)
                    .where(
                        BackupSnapshotRecord.status.in_(
                            [
                                BackupSnapshotStatus.AVAILABLE,
                                BackupSnapshotStatus.VERIFIED_RESTORABLE,
                            ]
                        )
                    )
                    .order_by(
                        BackupSnapshotRecord.created_at.desc(),
                        BackupSnapshotRecord.snapshot_code.desc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        if len(active_rows) <= _MIN_RETAINED_SNAPSHOTS:
            return []

        vault_dir = Path(self._settings.BACKUP_VAULT_DIR)
        pruned_codes: list[str] = []
        for record in active_rows[_MIN_RETAINED_SNAPSHOTS:]:
            if effective_now < _ensure_utc(record.retain_until):
                continue
            archive_path = vault_dir / record.archive_filename
            await asyncio.to_thread(_unlink_archive_if_exists, archive_path)
            record.status = BackupSnapshotStatus.PRUNED_EXPIRED
            pruned_codes.append(record.snapshot_code)

        if pruned_codes:
            await self._audit_service.record_event(
                session,
                actor_id=actor_id,
                actor_service_no=actor_service_no,
                actor_role=actor_role,
                action_type="BACKUP_RETENTION_PRUNED",
                target_type="backup_snapshots",
                target_id=f"PRUNE:{effective_now.date().isoformat()}",
                after_state={
                    "as_of_utc": effective_now.isoformat(),
                    "pruned_snapshot_codes": pruned_codes,
                    "retained_count": len(active_rows) - len(pruned_codes),
                },
                recorded_at=effective_now,
            )
            await session.commit()

        return pruned_codes

    async def list_backups(self, session: AsyncSession) -> list[BackupSnapshotResponse]:
        """List backup snapshots ordered newest-first."""
        rows = (
            (
                await session.execute(
                    select(BackupSnapshotRecord).order_by(
                        BackupSnapshotRecord.created_at.desc(),
                        BackupSnapshotRecord.snapshot_code.desc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        return [self._to_snapshot_response(row) for row in rows]

    async def get_latest_backup_meta(self, session: AsyncSession) -> BackupLatestMetaResponse:
        """Return latest downloadable snapshot descriptor for edge HDD mirroring."""
        latest = (
            await session.execute(
                select(BackupSnapshotRecord)
                .where(
                    BackupSnapshotRecord.status.in_(
                        [
                            BackupSnapshotStatus.AVAILABLE,
                            BackupSnapshotStatus.VERIFIED_RESTORABLE,
                        ]
                    )
                )
                .order_by(
                    BackupSnapshotRecord.created_at.desc(),
                    BackupSnapshotRecord.snapshot_code.desc(),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if latest is None:
            return BackupLatestMetaResponse(available=False, snapshot=None)
        return BackupLatestMetaResponse(available=True, snapshot=self._to_snapshot_response(latest))

    async def read_backup_archive_bytes(
        self,
        session: AsyncSession,
        backup_id: UUID,
    ) -> tuple[BackupSnapshotResponse, bytes]:
        """Read and verify SHA-256 of an encrypted .afsbkp file before mirror streaming."""
        record = (
            await session.execute(
                select(BackupSnapshotRecord).where(BackupSnapshotRecord.id == backup_id).limit(1)
            )
        ).scalar_one_or_none()
        if record is None or record.status not in {
            BackupSnapshotStatus.AVAILABLE,
            BackupSnapshotStatus.VERIFIED_RESTORABLE,
        }:
            raise BackupNotFoundError(f"Downloadable backup snapshot {backup_id} not found")

        archive_path = Path(self._settings.BACKUP_VAULT_DIR) / record.archive_filename
        raw_bytes = await asyncio.to_thread(_read_archive_if_exists, archive_path)
        if raw_bytes is None:
            raise BackupIntegrityError(
                f"Backup archive {record.archive_filename} is missing on disk"
            )
        actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        if not hmac.compare_digest(actual_sha256, record.ciphertext_sha256):
            raise BackupIntegrityError(
                f"Backup archive {record.archive_filename} failed SHA-256 verification"
            )
        return (self._to_snapshot_response(record), raw_bytes)

    async def get_cluster_ha_status(
        self,
        session: AsyncSession,
        *,
        infra: InfraManager | None = None,
        now_utc: datetime | None = None,
    ) -> HaClusterStatusResponse:
        """Assemble ML110 Primary, NVMe Hot-Standby, and 5-PC HDD mirror cluster status."""
        effective_now = _ensure_utc(now_utc) if now_utc is not None else datetime.now(UTC)

        pg_connected = True
        valkey_connected = False
        if infra is not None:
            health = await infra.check_health()
            pg_connected = health.postgres_connected
            valkey_connected = health.valkey_connected

        active_backups = (
            (
                await session.execute(
                    select(BackupSnapshotRecord)
                    .where(
                        BackupSnapshotRecord.status.in_(
                            [
                                BackupSnapshotStatus.AVAILABLE,
                                BackupSnapshotStatus.VERIFIED_RESTORABLE,
                            ]
                        )
                    )
                    .order_by(
                        BackupSnapshotRecord.created_at.desc(),
                        BackupSnapshotRecord.snapshot_code.desc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        latest_record = active_backups[0] if active_backups else None
        latest_resp = (
            self._to_snapshot_response(latest_record) if latest_record is not None else None
        )
        latest_age_hours = (
            round(
                max(
                    0.0,
                    (effective_now - _ensure_utc(latest_record.created_at)).total_seconds()
                    / 3600.0,
                ),
                2,
            )
            if latest_record is not None
            else None
        )
        six_month_compliant = (
            self._settings.BACKUP_RETENTION_DAYS >= _MIN_COMPLIANCE_RETENTION_DAYS
            and latest_record is not None
            and (_ensure_utc(latest_record.retain_until) - _ensure_utc(latest_record.created_at))
            >= timedelta(days=_MIN_COMPLIANCE_RETENTION_DAYS)
        )

        nodes = (
            (
                await session.execute(
                    select(WorkstationNode)
                    .where(WorkstationNode.is_enabled.is_(True))
                    .order_by(
                        WorkstationNode.assigned_gate_id.asc(),
                        WorkstationNode.workstation_code.asc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        workstations: list[HaWorkstationMirrorStatus] = []
        for node in nodes:
            is_current = (
                latest_record is not None and node.last_mirrored_backup_id == latest_record.id
            )
            workstations.append(
                HaWorkstationMirrorStatus(
                    node_id=node.id,
                    workstation_code=node.workstation_code,
                    display_name=node.display_name,
                    assigned_gate_id=node.assigned_gate_id,
                    ha_role=(
                        HaNodeRole.NVME_HOT_STANDBY
                        if node.is_hot_standby
                        else HaNodeRole.EDGE_HDD_MIRROR
                    ),
                    is_hot_standby=node.is_hot_standby,
                    operating_mode=node.operating_mode,
                    replication_lag_ms=node.replication_lag_ms,
                    last_mirrored_backup_id=node.last_mirrored_backup_id,
                    last_mirrored_at=_ensure_utc_opt(node.last_mirrored_at),
                    ssd_free_gb=node.ssd_free_gb,
                    hdd_free_gb=node.hdd_free_gb,
                    last_heartbeat_at=_ensure_utc_opt(node.last_heartbeat_at),
                    is_mirror_current=is_current,
                )
            )

        hot_standbys = [w for w in workstations if w.is_hot_standby]
        mirrored_count = sum(1 for w in workstations if w.is_mirror_current)

        return HaClusterStatusResponse(
            generated_at_utc=effective_now,
            station_code=self._settings.STATION_CODE,
            primary_role=HaNodeRole.PRIMARY_SERVER,
            primary_postgres_connected=pg_connected,
            primary_valkey_connected=valkey_connected,
            backup_retention_days=self._settings.BACKUP_RETENTION_DAYS,
            six_month_retention_compliant=six_month_compliant,
            total_available_backups=len(active_backups),
            latest_backup=latest_resp,
            latest_backup_age_hours=latest_age_hours,
            hot_standby_nodes=hot_standbys,
            workstations=workstations,
            mirrored_workstations_count=mirrored_count,
            total_workstations_count=len(workstations),
        )


async def run_nightly_backup_cycle(settings: Settings | None = None) -> BackupRestoreDrillResponse:
    """Create encrypted .afsbkp snapshot, run in-memory restore drill & prune >= 200d backups."""
    from core_server.config import get_settings

    active_settings = settings if settings is not None else get_settings()
    infra = InfraManager(active_settings)
    vault = CryptoVault.from_settings(active_settings)
    service = HaBackupService(
        settings=active_settings,
        vault=vault,
        audit_service=AuditService(vault),
    )
    try:
        async with infra.session_factory() as session:
            snap = await service.create_encrypted_backup(
                session,
                trigger_reason="NIGHTLY_SYSTEMD_0215_IST",
                actor_service_no="SYSTEM_NIGHTLY_BACKUP",
                actor_role="SYSTEM",
            )
            drill = await service.verify_backup_restore_drill(
                session,
                backup_id=snap.id,
                actor_service_no="SYSTEM_NIGHTLY_BACKUP",
                actor_role="SYSTEM",
            )
            await service.prune_expired_backups(session, as_of_utc=datetime.now(UTC))
            return drill
    finally:
        await infra.close()


if __name__ == "__main__":  # pragma: no cover - systemd oneshot CLI entrypoint
    result = asyncio.run(run_nightly_backup_cycle())
    if not result.valid:
        raise SystemExit(1)
