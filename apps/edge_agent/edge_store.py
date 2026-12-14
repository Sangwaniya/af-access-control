"""Async SQLite (WAL) local NVMe replica cache and AES-256-GCM encrypted outbox."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import aiosqlite

from core_server.security.crypto_vault import CryptoVault
from shared_contracts.enums import (
    DeviceDockState,
    DeviceOperationalMode,
    EdgeOperatingMode,
    EdgeOutboxEventKind,
    IdentityStatus,
    LaneType,
    PlateFormat,
    PoliceVerificationStatus,
    PresenceState,
    PunchDecision,
    RfidCardColorBatch,
    RfidCardStatus,
    SecurityZone,
    StationCategory,
    StatusTransitionReason,
    VehicleCategory,
    VehicleStatus,
    VisitorPassStatus,
)
from shared_contracts.schemas import (
    DeviceResponse,
    EdgeDeltaSnapshotResponse,
    EdgeOutboxEventItem,
    EdgePolicyBundlePayload,
    GatePermissionInput,
    IdentityEdgeCacheItem,
    NavigationShortcutResponse,
    OfflineAdmsPunchPayload,
    RecentFrtPunchItem,
    RfidCardResponse,
    VehicleEdgeCacheItem,
    VisitorPassEdgeCacheItem,
    validate_local_only_target_url,
)

_SCHEMA_SQL = (
    """
    CREATE TABLE IF NOT EXISTS cached_identities (
        id TEXT PRIMARY KEY,
        device_pin INTEGER UNIQUE,
        display_pass_code TEXT NOT NULL,
        full_name TEXT NOT NULL,
        rank_or_title TEXT,
        category TEXT NOT NULL,
        unit_or_org TEXT,
        residency_type TEXT NOT NULL,
        status TEXT NOT NULL,
        pv_status TEXT NOT NULL,
        valid_from TEXT NOT NULL,
        valid_until TEXT NOT NULL,
        presence_state TEXT NOT NULL,
        last_accepted_punch_at TEXT,
        last_gate_id TEXT,
        gate_permissions_json TEXT NOT NULL,
        custom_metadata_json TEXT NOT NULL,
        created_approver_stamp_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_cached_identities_pin ON cached_identities (device_pin)",
    """
    CREATE TABLE IF NOT EXISTS cached_vehicles (
        id TEXT PRIMARY KEY,
        vehicle_pass_code TEXT NOT NULL,
        plate_number_normalized TEXT UNIQUE NOT NULL,
        plate_format TEXT NOT NULL,
        owner_identity_id TEXT NOT NULL,
        owner_summary TEXT,
        owner_status TEXT,
        owner_valid_until TEXT,
        owner_category TEXT,
        owner_residency_type TEXT,
        owner_pv_status TEXT,
        owner_custom_metadata_json TEXT NOT NULL,
        vehicle_category TEXT NOT NULL,
        make_model TEXT NOT NULL,
        color TEXT NOT NULL,
        station_permit_no TEXT,
        rfid_tag_uid TEXT,
        rc_number TEXT,
        rc_expiry TEXT,
        dl_number TEXT,
        dl_holder_name TEXT,
        dl_expiry TEXT,
        insurance_policy_no TEXT,
        insurance_provider TEXT,
        insurance_expiry TEXT,
        puc_number TEXT,
        puc_expiry TEXT,
        permit_valid_from TEXT NOT NULL,
        permit_valid_until TEXT NOT NULL,
        exempt_documents_json TEXT NOT NULL,
        status TEXT NOT NULL,
        status_reason TEXT,
        is_blacklisted INTEGER NOT NULL,
        presence_state TEXT NOT NULL,
        last_accepted_scan_at TEXT,
        last_gate_id TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    (
        "CREATE INDEX IF NOT EXISTS ix_cached_vehicles_plate "
        "ON cached_vehicles (plate_number_normalized)"
    ),
    "CREATE INDEX IF NOT EXISTS ix_cached_vehicles_owner ON cached_vehicles (owner_identity_id)",
    """
    CREATE TABLE IF NOT EXISTS cached_visitor_passes (
        id TEXT PRIMARY KEY,
        pass_number TEXT UNIQUE NOT NULL,
        visitor_full_name TEXT NOT NULL,
        assigned_zone TEXT NOT NULL,
        granular_subzones_json TEXT NOT NULL,
        host_identity_id TEXT NOT NULL,
        host_quarter_or_unit TEXT NOT NULL,
        escort_identity_id TEXT,
        rfid_card_number INTEGER,
        purpose_of_visit TEXT NOT NULL,
        checked_in_gate_id TEXT NOT NULL,
        valid_from TEXT NOT NULL,
        valid_until TEXT NOT NULL,
        checked_out_at TEXT,
        checked_out_gate_id TEXT,
        status TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cached_rfid_cards (
        card_number INTEGER PRIMARY KEY,
        card_label TEXT NOT NULL,
        hardware_rfid_uid TEXT NOT NULL,
        color_batch TEXT NOT NULL,
        allowed_zone TEXT NOT NULL,
        status TEXT NOT NULL,
        current_visitor_pass_id TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cached_devices (
        id TEXT PRIMARY KEY,
        serial_number TEXT UNIQUE NOT NULL,
        mac_address TEXT,
        display_name TEXT NOT NULL,
        gate_id TEXT NOT NULL,
        lane_type TEXT NOT NULL,
        operational_mode TEXT NOT NULL,
        dock_state TEXT NOT NULL,
        duplicate_cooldown_sec INTEGER NOT NULL,
        last_known_ip TEXT,
        last_seen_at TEXT,
        attlog_stamp TEXT NOT NULL,
        operlog_stamp TEXT NOT NULL,
        is_enabled INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cached_policy_bundle (
        singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
        bundle_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sync_state (
        singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
        workstation_code TEXT NOT NULL,
        operating_mode TEXT NOT NULL,
        last_synced_watermark TEXT,
        last_sync_attempt_at TEXT,
        last_sync_success_at TEXT,
        last_error TEXT,
        last_mirrored_backup_id TEXT,
        last_mirrored_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS edge_outbox_queue (
        seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
        outbox_event_id TEXT UNIQUE NOT NULL,
        event_kind TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        gate_id TEXT NOT NULL,
        payload_encrypted TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'PENDING',
        attempts INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        acked_at TEXT
    )
    """,
    (
        "CREATE INDEX IF NOT EXISTS ix_edge_outbox_status_occurred "
        "ON edge_outbox_queue (status, occurred_at, seq_id)"
    ),
    """
    CREATE TABLE IF NOT EXISTS workstation_local_config (
        config_key TEXT PRIMARY KEY,
        config_value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
)


@dataclass(frozen=True, slots=True)
class EdgeSyncStateSnapshot:
    """Persisted workstation connectivity mode, watermark, mirror & sync timestamps."""

    workstation_code: str
    operating_mode: EdgeOperatingMode
    last_synced_watermark: datetime | None
    last_sync_attempt_at: datetime | None
    last_sync_success_at: datetime | None
    last_error: str | None
    last_mirrored_backup_id: UUID | None = None
    last_mirrored_at: datetime | None = None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_dt_opt(raw: str | None) -> datetime | None:
    if raw is None or not raw.strip():
        return None
    return _ensure_utc(datetime.fromisoformat(raw))


def _parse_date_opt(raw: str | None) -> date | None:
    if raw is None or not raw.strip():
        return None
    return date.fromisoformat(raw)


def _iso_opt(dt: datetime | None) -> str | None:
    return _ensure_utc(dt).isoformat() if dt is not None else None


class EdgeStore:
    """Crash-safe SQLite WAL replica store paired with an AES-256-GCM outbox."""

    def __init__(
        self,
        *,
        db_path: str | Path,
        workstation_code: str,
        vault: CryptoVault,
    ) -> None:
        self._db_path = Path(db_path)
        self._workstation_code = workstation_code.strip().upper()
        self._vault = vault
        self._lock = asyncio.Lock()
        self._initialized = False

    def outbox_aad(self, outbox_event_id: UUID | str) -> str:
        """Return canonical AES-256-GCM AAD context for an encrypted outbox item."""
        return f"edge_outbox:{self._workstation_code}:{outbox_event_id}"

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[aiosqlite.Connection]:
        conn = await aiosqlite.connect(self._db_path)
        try:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA synchronous=NORMAL;")
            await conn.execute("PRAGMA foreign_keys=ON;")
            await conn.execute("PRAGMA busy_timeout=5000;")
            yield conn
        finally:
            await conn.close()

    async def initialize(self) -> None:
        """Create NVMe SQLite directory, enable WAL mode, and initialize tables."""
        async with self._lock:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            async with self._connect() as conn:
                await conn.execute("PRAGMA journal_mode=WAL;")
                for stmt in _SCHEMA_SQL:
                    await conn.execute(stmt)
                col_cur = await conn.execute("PRAGMA table_info(sync_state)")
                existing_cols = {str(r["name"]) for r in await col_cur.fetchall()}
                if "last_mirrored_backup_id" not in existing_cols:
                    await conn.execute(
                        "ALTER TABLE sync_state ADD COLUMN last_mirrored_backup_id TEXT"
                    )
                if "last_mirrored_at" not in existing_cols:
                    await conn.execute("ALTER TABLE sync_state ADD COLUMN last_mirrored_at TEXT")
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO sync_state (
                        singleton_id,
                        workstation_code,
                        operating_mode
                    ) VALUES (1, ?, ?)
                    """,
                    (self._workstation_code, EdgeOperatingMode.DEGRADED_BOOTSTRAPPING.value),
                )
                await conn.commit()
            self._initialized = True

    async def _ensure_initialized(self) -> None:
        if not self._initialized:
            await self.initialize()

    def _row_to_identity(self, row: aiosqlite.Row) -> IdentityEdgeCacheItem:
        perms = [
            GatePermissionInput.model_validate(item)
            for item in json.loads(row["gate_permissions_json"])
        ]
        return IdentityEdgeCacheItem(
            id=UUID(row["id"]),
            device_pin=row["device_pin"],
            display_pass_code=row["display_pass_code"],
            full_name=row["full_name"],
            rank_or_title=row["rank_or_title"],
            category=StationCategory(row["category"]),
            unit_or_org=row["unit_or_org"],
            residency_type=str(row["residency_type"]),
            status=IdentityStatus(row["status"]),
            pv_status=PoliceVerificationStatus(row["pv_status"]),
            valid_from=date.fromisoformat(row["valid_from"]),
            valid_until=date.fromisoformat(row["valid_until"]),
            presence_state=PresenceState(row["presence_state"]),
            last_accepted_punch_at=_parse_dt_opt(row["last_accepted_punch_at"]),
            last_gate_id=row["last_gate_id"],
            gate_permissions=perms,
            custom_metadata=json.loads(row["custom_metadata_json"]),
            created_approver_stamp=json.loads(row["created_approver_stamp_json"]),
            updated_at=_ensure_utc(datetime.fromisoformat(row["updated_at"])),
        )

    def _row_to_vehicle(self, row: aiosqlite.Row) -> VehicleEdgeCacheItem:
        return VehicleEdgeCacheItem(
            id=UUID(row["id"]),
            vehicle_pass_code=row["vehicle_pass_code"],
            plate_number_normalized=row["plate_number_normalized"],
            plate_format=PlateFormat(row["plate_format"]),
            owner_identity_id=UUID(row["owner_identity_id"]),
            owner_summary=row["owner_summary"],
            owner_status=IdentityStatus(row["owner_status"]) if row["owner_status"] else None,
            owner_valid_until=_parse_date_opt(row["owner_valid_until"]),
            owner_category=(
                StationCategory(row["owner_category"]) if row["owner_category"] else None
            ),
            owner_residency_type=(
                str(row["owner_residency_type"]) if row["owner_residency_type"] else None
            ),
            owner_pv_status=(
                PoliceVerificationStatus(row["owner_pv_status"]) if row["owner_pv_status"] else None
            ),
            owner_custom_metadata=json.loads(row["owner_custom_metadata_json"]),
            vehicle_category=VehicleCategory(row["vehicle_category"]),
            make_model=row["make_model"],
            color=row["color"],
            station_permit_no=row["station_permit_no"],
            rfid_tag_uid=row["rfid_tag_uid"],
            rc_number=row["rc_number"],
            rc_expiry=_parse_date_opt(row["rc_expiry"]),
            dl_number=row["dl_number"],
            dl_holder_name=row["dl_holder_name"],
            dl_expiry=_parse_date_opt(row["dl_expiry"]),
            insurance_policy_no=row["insurance_policy_no"],
            insurance_provider=row["insurance_provider"],
            insurance_expiry=_parse_date_opt(row["insurance_expiry"]),
            puc_number=row["puc_number"],
            puc_expiry=_parse_date_opt(row["puc_expiry"]),
            permit_valid_from=date.fromisoformat(row["permit_valid_from"]),
            permit_valid_until=date.fromisoformat(row["permit_valid_until"]),
            exempt_documents=json.loads(row["exempt_documents_json"]),
            status=VehicleStatus(row["status"]),
            status_reason=row["status_reason"],
            is_blacklisted=bool(row["is_blacklisted"]),
            presence_state=PresenceState(row["presence_state"]),
            last_accepted_scan_at=_parse_dt_opt(row["last_accepted_scan_at"]),
            last_gate_id=row["last_gate_id"],
            updated_at=_ensure_utc(datetime.fromisoformat(row["updated_at"])),
        )

    def _row_to_visitor_pass(self, row: aiosqlite.Row) -> VisitorPassEdgeCacheItem:
        return VisitorPassEdgeCacheItem(
            id=UUID(row["id"]),
            pass_number=row["pass_number"],
            visitor_full_name=row["visitor_full_name"],
            assigned_zone=SecurityZone(row["assigned_zone"]),
            granular_subzones=json.loads(row["granular_subzones_json"]),
            host_identity_id=UUID(row["host_identity_id"]),
            host_quarter_or_unit=row["host_quarter_or_unit"],
            escort_identity_id=(
                UUID(row["escort_identity_id"]) if row["escort_identity_id"] else None
            ),
            rfid_card_number=row["rfid_card_number"],
            purpose_of_visit=row["purpose_of_visit"],
            checked_in_gate_id=row["checked_in_gate_id"],
            valid_from=_ensure_utc(datetime.fromisoformat(row["valid_from"])),
            valid_until=_ensure_utc(datetime.fromisoformat(row["valid_until"])),
            checked_out_at=_parse_dt_opt(row["checked_out_at"]),
            checked_out_gate_id=row["checked_out_gate_id"],
            status=VisitorPassStatus(row["status"]),
            updated_at=_ensure_utc(datetime.fromisoformat(row["updated_at"])),
        )

    def _row_to_device(self, row: aiosqlite.Row) -> DeviceResponse:
        return DeviceResponse(
            id=UUID(row["id"]),
            serial_number=row["serial_number"],
            mac_address=row["mac_address"],
            display_name=row["display_name"],
            gate_id=row["gate_id"],
            lane_type=LaneType(row["lane_type"]),
            operational_mode=DeviceOperationalMode(row["operational_mode"]),
            dock_state=DeviceDockState(row["dock_state"]),
            duplicate_cooldown_sec=int(row["duplicate_cooldown_sec"]),
            last_known_ip=row["last_known_ip"],
            last_seen_at=_parse_dt_opt(row["last_seen_at"]),
            attlog_stamp=row["attlog_stamp"],
            operlog_stamp=row["operlog_stamp"],
            is_enabled=bool(row["is_enabled"]),
            created_at=_ensure_utc(datetime.fromisoformat(row["created_at"])),
            updated_at=_ensure_utc(datetime.fromisoformat(row["updated_at"])),
        )

    def _row_to_rfid_card(self, row: aiosqlite.Row) -> RfidCardResponse:
        return RfidCardResponse(
            card_number=int(row["card_number"]),
            card_label=row["card_label"],
            hardware_rfid_uid=row["hardware_rfid_uid"],
            color_batch=RfidCardColorBatch(row["color_batch"]),
            allowed_zone=SecurityZone(row["allowed_zone"]),
            status=RfidCardStatus(row["status"]),
            current_visitor_pass_id=(
                UUID(row["current_visitor_pass_id"]) if row["current_visitor_pass_id"] else None
            ),
            updated_at=_ensure_utc(datetime.fromisoformat(row["updated_at"])),
        )

    def _encrypt_outbox_item(self, item: EdgeOutboxEventItem) -> str:
        serialized = item.payload.model_dump_json()
        return self._vault.encrypt_str(
            serialized,
            aad_context=self.outbox_aad(item.outbox_event_id),
        )

    async def _insert_outbox_in_tx(
        self,
        conn: aiosqlite.Connection,
        item: EdgeOutboxEventItem,
    ) -> None:
        encrypted = self._encrypt_outbox_item(item)
        now_iso = datetime.now(UTC).isoformat()
        await conn.execute(
            """
            INSERT INTO edge_outbox_queue (
                outbox_event_id,
                event_kind,
                occurred_at,
                gate_id,
                payload_encrypted,
                status,
                attempts,
                created_at
            ) VALUES (?, ?, ?, ?, ?, 'PENDING', 0, ?)
            """,
            (
                str(item.outbox_event_id),
                item.event_kind.value,
                _ensure_utc(item.occurred_at).isoformat(),
                item.gate_id,
                encrypted,
                now_iso,
            ),
        )

    async def enqueue_outbox_event(self, item: EdgeOutboxEventItem) -> None:
        """Encrypt and append an outbox event into edge_outbox_queue."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                await self._insert_outbox_in_tx(conn, item)
                await conn.commit()

    async def read_pending_outbox(self, *, limit: int = 100) -> list[EdgeOutboxEventItem]:
        """Decrypt and return up to ``limit`` PENDING outbox events in chronological FIFO order."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    """
                    SELECT outbox_event_id, event_kind, occurred_at, gate_id, payload_encrypted
                    FROM edge_outbox_queue
                    WHERE status = 'PENDING'
                    ORDER BY occurred_at ASC, seq_id ASC
                    LIMIT ?
                    """,
                    (limit,),
                )
                rows = await cursor.fetchall()

        items: list[EdgeOutboxEventItem] = []
        for row in rows:
            event_id_str = str(row["outbox_event_id"])
            plaintext_json = self._vault.decrypt_str(
                str(row["payload_encrypted"]),
                aad_context=self.outbox_aad(event_id_str),
            )
            payload_dict = json.loads(plaintext_json)
            items.append(
                EdgeOutboxEventItem.model_validate(
                    {
                        "outbox_event_id": event_id_str,
                        "event_kind": str(row["event_kind"]),
                        "occurred_at": str(row["occurred_at"]),
                        "gate_id": str(row["gate_id"]),
                        "payload": payload_dict,
                    }
                )
            )
        return items

    async def mark_outbox_acked(self, outbox_ids: Sequence[UUID]) -> int:
        """Mark reconciled outbox events as ACKED."""
        if not outbox_ids:
            return 0
        await self._ensure_initialized()
        now_iso = datetime.now(UTC).isoformat()
        ids_json = json.dumps([str(uid) for uid in outbox_ids])
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    """
                    UPDATE edge_outbox_queue
                    SET status = 'ACKED', acked_at = ?
                    WHERE status = 'PENDING'
                      AND outbox_event_id IN (SELECT value FROM json_each(?))
                    """,
                    (now_iso, ids_json),
                )
                await conn.commit()
                return int(cursor.rowcount)

    async def increment_outbox_attempts(self, outbox_ids: Sequence[UUID]) -> None:
        """Increment retry attempt count for unacknowledged PENDING outbox items."""
        if not outbox_ids:
            return
        await self._ensure_initialized()
        ids_json = json.dumps([str(uid) for uid in outbox_ids])
        async with self._lock:
            async with self._connect() as conn:
                await conn.execute(
                    """
                    UPDATE edge_outbox_queue
                    SET attempts = attempts + 1
                    WHERE status = 'PENDING'
                      AND outbox_event_id IN (SELECT value FROM json_each(?))
                    """,
                    (ids_json,),
                )
                await conn.commit()

    async def count_pending_outbox(self) -> int:
        """Return count of unacknowledged PENDING events in edge_outbox_queue."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT COUNT(*) AS cnt FROM edge_outbox_queue WHERE status = 'PENDING'"
                )
                row = await cursor.fetchone()
                return int(row["cnt"]) if row is not None else 0

    async def apply_delta_snapshot(self, delta: EdgeDeltaSnapshotResponse) -> None:
        """Atomically upsert policy bundle, devices, identities, vehicles, visitors, and RFID."""
        await self._ensure_initialized()
        now_iso = datetime.now(UTC).isoformat()
        bundle_json = delta.active_policy_bundle.model_dump_json()

        async with self._lock:
            async with self._connect() as conn:
                await conn.execute(
                    """
                    INSERT INTO cached_policy_bundle (singleton_id, bundle_json, updated_at)
                    VALUES (1, ?, ?)
                    ON CONFLICT(singleton_id) DO UPDATE SET
                        bundle_json = excluded.bundle_json,
                        updated_at = excluded.updated_at
                    """,
                    (bundle_json, now_iso),
                )

                for dev in delta.devices:
                    await conn.execute(
                        "DELETE FROM cached_devices WHERE serial_number = ? AND id != ?",
                        (dev.serial_number, str(dev.id)),
                    )
                    await conn.execute(
                        """
                        INSERT INTO cached_devices (
                            id, serial_number, mac_address, display_name, gate_id, lane_type,
                            operational_mode, dock_state, duplicate_cooldown_sec, last_known_ip,
                            last_seen_at, attlog_stamp, operlog_stamp, is_enabled,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            serial_number = excluded.serial_number,
                            mac_address = excluded.mac_address,
                            display_name = excluded.display_name,
                            gate_id = excluded.gate_id,
                            lane_type = excluded.lane_type,
                            operational_mode = excluded.operational_mode,
                            dock_state = excluded.dock_state,
                            duplicate_cooldown_sec = excluded.duplicate_cooldown_sec,
                            last_known_ip = excluded.last_known_ip,
                            last_seen_at = excluded.last_seen_at,
                            attlog_stamp = excluded.attlog_stamp,
                            operlog_stamp = excluded.operlog_stamp,
                            is_enabled = excluded.is_enabled,
                            updated_at = excluded.updated_at
                        """,
                        (
                            str(dev.id),
                            dev.serial_number,
                            dev.mac_address,
                            dev.display_name,
                            dev.gate_id,
                            dev.lane_type.value,
                            dev.operational_mode.value,
                            dev.dock_state.value,
                            dev.duplicate_cooldown_sec,
                            dev.last_known_ip,
                            _iso_opt(dev.last_seen_at),
                            dev.attlog_stamp,
                            dev.operlog_stamp,
                            int(dev.is_enabled),
                            _ensure_utc(dev.created_at).isoformat(),
                            _ensure_utc(dev.updated_at).isoformat(),
                        ),
                    )

                for person in delta.identities:
                    if person.device_pin is not None:
                        await conn.execute(
                            "DELETE FROM cached_identities WHERE device_pin = ? AND id != ?",
                            (person.device_pin, str(person.id)),
                        )
                    perms_json = json.dumps(
                        [p.model_dump(mode="json") for p in person.gate_permissions]
                    )
                    await conn.execute(
                        """
                        INSERT INTO cached_identities (
                            id, device_pin, display_pass_code, full_name, rank_or_title,
                            category, unit_or_org, residency_type, status, pv_status,
                            valid_from, valid_until, presence_state, last_accepted_punch_at,
                            last_gate_id, gate_permissions_json, custom_metadata_json,
                            created_approver_stamp_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            device_pin = excluded.device_pin,
                            display_pass_code = excluded.display_pass_code,
                            full_name = excluded.full_name,
                            rank_or_title = excluded.rank_or_title,
                            category = excluded.category,
                            unit_or_org = excluded.unit_or_org,
                            residency_type = excluded.residency_type,
                            status = excluded.status,
                            pv_status = excluded.pv_status,
                            valid_from = excluded.valid_from,
                            valid_until = excluded.valid_until,
                            presence_state = excluded.presence_state,
                            last_accepted_punch_at = excluded.last_accepted_punch_at,
                            last_gate_id = excluded.last_gate_id,
                            gate_permissions_json = excluded.gate_permissions_json,
                            custom_metadata_json = excluded.custom_metadata_json,
                            created_approver_stamp_json = excluded.created_approver_stamp_json,
                            updated_at = excluded.updated_at
                        """,
                        (
                            str(person.id),
                            person.device_pin,
                            person.display_pass_code,
                            person.full_name,
                            person.rank_or_title,
                            person.category.value,
                            person.unit_or_org,
                            str(person.residency_type),
                            person.status.value,
                            person.pv_status.value,
                            person.valid_from.isoformat(),
                            person.valid_until.isoformat(),
                            person.presence_state.value,
                            _iso_opt(person.last_accepted_punch_at),
                            person.last_gate_id,
                            perms_json,
                            json.dumps(person.custom_metadata),
                            json.dumps(person.created_approver_stamp),
                            _ensure_utc(person.updated_at).isoformat(),
                        ),
                    )

                for veh in delta.vehicles:
                    await conn.execute(
                        "DELETE FROM cached_vehicles WHERE plate_number_normalized = ? AND id != ?",
                        (veh.plate_number_normalized, str(veh.id)),
                    )
                    await conn.execute(
                        """
                        INSERT INTO cached_vehicles (
                            id, vehicle_pass_code, plate_number_normalized, plate_format,
                            owner_identity_id, owner_summary, owner_status, owner_valid_until,
                            owner_category, owner_residency_type, owner_pv_status,
                            owner_custom_metadata_json, vehicle_category, make_model, color,
                            station_permit_no, rfid_tag_uid, rc_number, rc_expiry,
                            dl_number, dl_holder_name, dl_expiry, insurance_policy_no,
                            insurance_provider, insurance_expiry, puc_number, puc_expiry,
                            permit_valid_from, permit_valid_until, exempt_documents_json,
                            status, status_reason, is_blacklisted, presence_state,
                            last_accepted_scan_at, last_gate_id, updated_at
                        ) VALUES (
                            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                        )
                        ON CONFLICT(id) DO UPDATE SET
                            vehicle_pass_code = excluded.vehicle_pass_code,
                            plate_number_normalized = excluded.plate_number_normalized,
                            plate_format = excluded.plate_format,
                            owner_identity_id = excluded.owner_identity_id,
                            owner_summary = excluded.owner_summary,
                            owner_status = excluded.owner_status,
                            owner_valid_until = excluded.owner_valid_until,
                            owner_category = excluded.owner_category,
                            owner_residency_type = excluded.owner_residency_type,
                            owner_pv_status = excluded.owner_pv_status,
                            owner_custom_metadata_json = excluded.owner_custom_metadata_json,
                            vehicle_category = excluded.vehicle_category,
                            make_model = excluded.make_model,
                            color = excluded.color,
                            station_permit_no = excluded.station_permit_no,
                            rfid_tag_uid = excluded.rfid_tag_uid,
                            rc_number = excluded.rc_number,
                            rc_expiry = excluded.rc_expiry,
                            dl_number = excluded.dl_number,
                            dl_holder_name = excluded.dl_holder_name,
                            dl_expiry = excluded.dl_expiry,
                            insurance_policy_no = excluded.insurance_policy_no,
                            insurance_provider = excluded.insurance_provider,
                            insurance_expiry = excluded.insurance_expiry,
                            puc_number = excluded.puc_number,
                            puc_expiry = excluded.puc_expiry,
                            permit_valid_from = excluded.permit_valid_from,
                            permit_valid_until = excluded.permit_valid_until,
                            exempt_documents_json = excluded.exempt_documents_json,
                            status = excluded.status,
                            status_reason = excluded.status_reason,
                            is_blacklisted = excluded.is_blacklisted,
                            presence_state = excluded.presence_state,
                            last_accepted_scan_at = excluded.last_accepted_scan_at,
                            last_gate_id = excluded.last_gate_id,
                            updated_at = excluded.updated_at
                        """,
                        (
                            str(veh.id),
                            veh.vehicle_pass_code,
                            veh.plate_number_normalized,
                            veh.plate_format.value,
                            str(veh.owner_identity_id),
                            veh.owner_summary,
                            veh.owner_status.value if veh.owner_status else None,
                            veh.owner_valid_until.isoformat() if veh.owner_valid_until else None,
                            veh.owner_category.value if veh.owner_category else None,
                            str(veh.owner_residency_type) if veh.owner_residency_type else None,
                            veh.owner_pv_status.value if veh.owner_pv_status else None,
                            json.dumps(veh.owner_custom_metadata),
                            veh.vehicle_category.value,
                            veh.make_model,
                            veh.color,
                            veh.station_permit_no,
                            veh.rfid_tag_uid,
                            veh.rc_number,
                            veh.rc_expiry.isoformat() if veh.rc_expiry else None,
                            veh.dl_number,
                            veh.dl_holder_name,
                            veh.dl_expiry.isoformat() if veh.dl_expiry else None,
                            veh.insurance_policy_no,
                            veh.insurance_provider,
                            veh.insurance_expiry.isoformat() if veh.insurance_expiry else None,
                            veh.puc_number,
                            veh.puc_expiry.isoformat() if veh.puc_expiry else None,
                            veh.permit_valid_from.isoformat(),
                            veh.permit_valid_until.isoformat(),
                            json.dumps(veh.exempt_documents),
                            veh.status.value,
                            veh.status_reason,
                            int(veh.is_blacklisted),
                            veh.presence_state.value,
                            _iso_opt(veh.last_accepted_scan_at),
                            veh.last_gate_id,
                            _ensure_utc(veh.updated_at).isoformat(),
                        ),
                    )

                for vp in delta.visitor_passes:
                    await conn.execute(
                        "DELETE FROM cached_visitor_passes WHERE pass_number = ? AND id != ?",
                        (vp.pass_number, str(vp.id)),
                    )
                    await conn.execute(
                        """
                        INSERT INTO cached_visitor_passes (
                            id, pass_number, visitor_full_name, assigned_zone,
                            granular_subzones_json, host_identity_id, host_quarter_or_unit,
                            escort_identity_id, rfid_card_number, purpose_of_visit,
                            checked_in_gate_id, valid_from, valid_until, checked_out_at,
                            checked_out_gate_id, status, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            pass_number = excluded.pass_number,
                            visitor_full_name = excluded.visitor_full_name,
                            assigned_zone = excluded.assigned_zone,
                            granular_subzones_json = excluded.granular_subzones_json,
                            host_identity_id = excluded.host_identity_id,
                            host_quarter_or_unit = excluded.host_quarter_or_unit,
                            escort_identity_id = excluded.escort_identity_id,
                            rfid_card_number = excluded.rfid_card_number,
                            purpose_of_visit = excluded.purpose_of_visit,
                            checked_in_gate_id = excluded.checked_in_gate_id,
                            valid_from = excluded.valid_from,
                            valid_until = excluded.valid_until,
                            checked_out_at = excluded.checked_out_at,
                            checked_out_gate_id = excluded.checked_out_gate_id,
                            status = excluded.status,
                            updated_at = excluded.updated_at
                        """,
                        (
                            str(vp.id),
                            vp.pass_number,
                            vp.visitor_full_name,
                            vp.assigned_zone.value,
                            json.dumps(vp.granular_subzones),
                            str(vp.host_identity_id),
                            vp.host_quarter_or_unit,
                            str(vp.escort_identity_id) if vp.escort_identity_id else None,
                            vp.rfid_card_number,
                            vp.purpose_of_visit,
                            vp.checked_in_gate_id,
                            _ensure_utc(vp.valid_from).isoformat(),
                            _ensure_utc(vp.valid_until).isoformat(),
                            _iso_opt(vp.checked_out_at),
                            vp.checked_out_gate_id,
                            vp.status.value,
                            _ensure_utc(vp.updated_at).isoformat(),
                        ),
                    )

                for card in delta.rfid_cards:
                    await conn.execute(
                        """
                        INSERT INTO cached_rfid_cards (
                            card_number, card_label, hardware_rfid_uid, color_batch,
                            allowed_zone, status, current_visitor_pass_id, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(card_number) DO UPDATE SET
                            card_label = excluded.card_label,
                            hardware_rfid_uid = excluded.hardware_rfid_uid,
                            color_batch = excluded.color_batch,
                            allowed_zone = excluded.allowed_zone,
                            status = excluded.status,
                            current_visitor_pass_id = excluded.current_visitor_pass_id,
                            updated_at = excluded.updated_at
                        """,
                        (
                            card.card_number,
                            card.card_label,
                            card.hardware_rfid_uid,
                            card.color_batch.value,
                            card.allowed_zone.value,
                            card.status.value,
                            (
                                str(card.current_visitor_pass_id)
                                if card.current_visitor_pass_id
                                else None
                            ),
                            _ensure_utc(card.updated_at).isoformat(),
                        ),
                    )

                await conn.commit()
        if delta.shortcuts:
            await self.set_cached_shortcuts(delta.shortcuts)

    async def set_cached_shortcuts(
        self,
        shortcuts: Sequence[NavigationShortcutResponse],
    ) -> None:
        """Persist active navigation shortcuts for Island-Mode redirect resolution."""
        payload = [
            {
                "slug": item.slug,
                "label": item.label,
                "description": item.description,
                "target_url": item.target_url,
                "is_active": item.is_active,
                "is_system_default": item.is_system_default,
            }
            for item in shortcuts
            if item.is_active
        ]
        await self.set_local_config(
            "navigation_shortcuts",
            json.dumps(payload, separators=(",", ":"), ensure_ascii=True),
        )

    async def get_cached_shortcuts(self) -> list[dict[str, Any]]:
        """Return locally cached active shortcuts (falling back to default /biometric)."""
        raw = await self.get_local_config("navigation_shortcuts")
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [item for item in parsed if isinstance(item, dict)]
            except json.JSONDecodeError:
                pass
        return [
            {
                "slug": "biometric",
                "label": "Biometric Command Dashboard",
                "description": "Primary Trident access control dashboard",
                "target_url": "/app/command",
                "is_active": True,
                "is_system_default": True,
            }
        ]

    async def resolve_cached_shortcut(self, raw_slug: str) -> str | None:
        """Resolve a shortcut slug from cached workstation config for Island Mode."""
        cleaned = raw_slug.strip().lstrip("/").rstrip("/").lower()
        if not cleaned:
            return None
        for item in await self.get_cached_shortcuts():
            if str(item.get("slug") or "").lower() == cleaned and item.get("is_active", True):
                raw_target = str(item.get("target_url") or "")
                try:
                    return validate_local_only_target_url(raw_target)
                except ValueError:
                    return None
        return None

    async def get_effective_workstation_code(self, default_code: str) -> str:
        """Return locally overridden workstation code if configured via /home."""
        saved = await self.get_local_config("workstation_code")
        return saved.strip().upper() if saved and saved.strip() else default_code.strip().upper()

    async def set_effective_workstation_code(self, workstation_code: str) -> str:
        """Persist workstation code configured via /home guided setup."""
        cleaned = workstation_code.strip().upper()
        await self.set_local_config("workstation_code", cleaned)
        return cleaned

    async def get_effective_assigned_gate(self, default_gate: str) -> str:
        """Return locally overridden assigned gate ID if configured via /home."""
        saved = await self.get_local_config("assigned_gate_id")
        return saved.strip().upper() if saved and saved.strip() else default_gate.strip().upper()

    async def set_effective_assigned_gate(self, gate_id: str) -> str:
        """Persist assigned gate ID configured via /home guided setup."""
        cleaned = gate_id.strip().upper()
        await self.set_local_config("assigned_gate_id", cleaned)
        return cleaned

    async def get_sync_state(self) -> EdgeSyncStateSnapshot:
        """Return persisted workstation operating mode and sync watermark state."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    """
                    SELECT workstation_code, operating_mode, last_synced_watermark,
                           last_sync_attempt_at, last_sync_success_at, last_error,
                           last_mirrored_backup_id, last_mirrored_at
                    FROM sync_state WHERE singleton_id = 1
                    """
                )
                row = await cursor.fetchone()
                if row is None:  # pragma: no cover - seeded at initialize()
                    return EdgeSyncStateSnapshot(
                        workstation_code=self._workstation_code,
                        operating_mode=EdgeOperatingMode.DEGRADED_BOOTSTRAPPING,
                        last_synced_watermark=None,
                        last_sync_attempt_at=None,
                        last_sync_success_at=None,
                        last_error=None,
                        last_mirrored_backup_id=None,
                        last_mirrored_at=None,
                    )
                raw_backup_id = row["last_mirrored_backup_id"]
                return EdgeSyncStateSnapshot(
                    workstation_code=str(row["workstation_code"]),
                    operating_mode=EdgeOperatingMode(str(row["operating_mode"])),
                    last_synced_watermark=_parse_dt_opt(row["last_synced_watermark"]),
                    last_sync_attempt_at=_parse_dt_opt(row["last_sync_attempt_at"]),
                    last_sync_success_at=_parse_dt_opt(row["last_sync_success_at"]),
                    last_error=row["last_error"],
                    last_mirrored_backup_id=UUID(str(raw_backup_id)) if raw_backup_id else None,
                    last_mirrored_at=_parse_dt_opt(row["last_mirrored_at"]),
                )

    async def update_sync_state(
        self,
        *,
        operating_mode: EdgeOperatingMode,
        last_synced_watermark: datetime | None = None,
        update_watermark: bool = False,
        last_sync_attempt_at: datetime | None = None,
        last_sync_success_at: datetime | None = None,
        last_error: str | None = None,
        last_mirrored_backup_id: UUID | None = None,
        last_mirrored_at: datetime | None = None,
        update_mirror: bool = False,
    ) -> None:
        """Persist workstation operating mode, watermark, mirror, and error metadata."""
        await self._ensure_initialized()
        mirror_id_str = (
            str(last_mirrored_backup_id) if last_mirrored_backup_id is not None else None
        )
        mirror_at_iso = _iso_opt(last_mirrored_at)
        async with self._lock:
            async with self._connect() as conn:
                if update_watermark:
                    await conn.execute(
                        """
                        UPDATE sync_state
                        SET operating_mode = ?,
                            last_synced_watermark = ?,
                            last_sync_attempt_at = COALESCE(?, last_sync_attempt_at),
                            last_sync_success_at = COALESCE(?, last_sync_success_at),
                            last_error = ?,
                            last_mirrored_backup_id = CASE
                                WHEN ? THEN ? ELSE last_mirrored_backup_id
                            END,
                            last_mirrored_at = CASE
                                WHEN ? THEN ? ELSE last_mirrored_at
                            END
                        WHERE singleton_id = 1
                        """,
                        (
                            operating_mode.value,
                            _iso_opt(last_synced_watermark),
                            _iso_opt(last_sync_attempt_at),
                            _iso_opt(last_sync_success_at),
                            last_error,
                            int(update_mirror),
                            mirror_id_str,
                            int(update_mirror),
                            mirror_at_iso,
                        ),
                    )
                else:
                    await conn.execute(
                        """
                        UPDATE sync_state
                        SET operating_mode = ?,
                            last_sync_attempt_at = COALESCE(?, last_sync_attempt_at),
                            last_sync_success_at = COALESCE(?, last_sync_success_at),
                            last_error = ?,
                            last_mirrored_backup_id = CASE
                                WHEN ? THEN ? ELSE last_mirrored_backup_id
                            END,
                            last_mirrored_at = CASE
                                WHEN ? THEN ? ELSE last_mirrored_at
                            END
                        WHERE singleton_id = 1
                        """,
                        (
                            operating_mode.value,
                            _iso_opt(last_sync_attempt_at),
                            _iso_opt(last_sync_success_at),
                            last_error,
                            int(update_mirror),
                            mirror_id_str,
                            int(update_mirror),
                            mirror_at_iso,
                        ),
                    )
                await conn.commit()

    async def get_policy_bundle(self) -> EdgePolicyBundlePayload | None:
        """Load cached StationPolicy, gate capabilities, custom rules, and access windows."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT bundle_json FROM cached_policy_bundle WHERE singleton_id = 1"
                )
                row = await cursor.fetchone()
                if row is None:
                    return None
                return EdgePolicyBundlePayload.model_validate_json(str(row["bundle_json"]))

    async def get_device_by_serial(self, serial_number: str) -> DeviceResponse | None:
        """Fetch cached eSSL terminal metadata by immutable serial_number."""
        await self._ensure_initialized()
        norm_sn = serial_number.strip().upper()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT * FROM cached_devices WHERE serial_number = ?",
                    (norm_sn,),
                )
                row = await cursor.fetchone()
                return self._row_to_device(row) if row is not None else None

    async def get_device_by_mac_excluding_serial(
        self,
        mac_address: str,
        excluding_serial: str,
    ) -> DeviceResponse | None:
        """Check whether another cached terminal already owns ``mac_address``."""
        await self._ensure_initialized()
        norm_sn = excluding_serial.strip().upper()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT * FROM cached_devices WHERE mac_address = ? AND serial_number != ?",
                    (mac_address, norm_sn),
                )
                row = await cursor.fetchone()
                return self._row_to_device(row) if row is not None else None

    async def update_device_runtime(
        self,
        serial_number: str,
        *,
        mac_address: str | None = None,
        last_known_ip: str | None = None,
        last_seen_at: datetime | None = None,
        attlog_stamp: str | None = None,
        operlog_stamp: str | None = None,
    ) -> None:
        """Update terminal last_seen_at, IP, MAC, or ADMS stamps in local cache."""
        await self._ensure_initialized()
        norm_sn = serial_number.strip().upper()
        async with self._lock:
            async with self._connect() as conn:
                await conn.execute(
                    """
                    UPDATE cached_devices
                    SET mac_address = COALESCE(?, mac_address),
                        last_known_ip = COALESCE(?, last_known_ip),
                        last_seen_at = COALESCE(?, last_seen_at),
                        attlog_stamp = COALESCE(?, attlog_stamp),
                        operlog_stamp = COALESCE(?, operlog_stamp)
                    WHERE serial_number = ?
                    """,
                    (
                        mac_address,
                        last_known_ip,
                        _iso_opt(last_seen_at),
                        attlog_stamp,
                        operlog_stamp,
                        norm_sn,
                    ),
                )
                await conn.commit()

    async def get_identity_by_pin(self, device_pin: int) -> IdentityEdgeCacheItem | None:
        """Fetch cached identity by hardware 32-bit device_pin."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT * FROM cached_identities WHERE device_pin = ?",
                    (device_pin,),
                )
                row = await cursor.fetchone()
                return self._row_to_identity(row) if row is not None else None

    async def get_identity_by_id(self, identity_id: UUID) -> IdentityEdgeCacheItem | None:
        """Fetch cached identity by UUID."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT * FROM cached_identities WHERE id = ?",
                    (str(identity_id),),
                )
                row = await cursor.fetchone()
                return self._row_to_identity(row) if row is not None else None

    async def get_identity_by_code_or_pin(
        self,
        identifier: str,
    ) -> IdentityEdgeCacheItem | None:
        """Resolve cached identity by hardware PIN, display pass code, or UUID."""
        cleaned = identifier.strip()
        if not cleaned:
            return None
        if cleaned.isdigit():
            by_pin = await self.get_identity_by_pin(int(cleaned))
            if by_pin is not None:
                return by_pin
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT * FROM cached_identities WHERE display_pass_code = ? OR id = ? LIMIT 1",
                    (cleaned.upper(), cleaned),
                )
                row = await cursor.fetchone()
                return self._row_to_identity(row) if row is not None else None

    async def list_recent_local_punches(
        self,
        *,
        limit: int = 15,
        offset: int = 0,
        gate_id: str | None = None,
        entry_only: bool = False,
        punch_direction: str | None = None,
        device_serials: list[str] | None = None,
    ) -> list[RecentFrtPunchItem]:
        """Return newest ADMS FRT punches from local outbox for offline BA selection."""
        await self._ensure_initialized()
        raw_gate = gate_id.strip().upper() if gate_id and gate_id.strip() else None
        normalized_gate = None if raw_gate in {None, "ALL"} else raw_gate
        allowed_serials = {
            s.strip() for s in (device_serials or []) if s.strip() and s.strip().upper() != "ALL"
        }
        raw_dir = (punch_direction or ("IN" if entry_only else "BOTH")).strip().upper()
        effective_dir = raw_dir if raw_dir in {"IN", "OUT", "BOTH"} else "BOTH"
        scan_limit = max((offset + limit) * 8, 200)
        async with self._lock:
            async with self._connect() as conn:
                if normalized_gate is not None:
                    cursor = await conn.execute(
                        """
                        SELECT outbox_event_id, occurred_at, gate_id, payload_encrypted
                        FROM edge_outbox_queue
                        WHERE event_kind = ? AND gate_id = ?
                        ORDER BY occurred_at DESC, seq_id DESC
                        LIMIT ?
                        """,
                        (EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH.value, normalized_gate, scan_limit),
                    )
                else:
                    cursor = await conn.execute(
                        """
                        SELECT outbox_event_id, occurred_at, gate_id, payload_encrypted
                        FROM edge_outbox_queue
                        WHERE event_kind = ?
                        ORDER BY occurred_at DESC, seq_id DESC
                        LIMIT ?
                        """,
                        (EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH.value, scan_limit),
                    )
                outbox_rows = await cursor.fetchall()
                dev_cursor = await conn.execute(
                    "SELECT serial_number, display_name FROM cached_devices"
                )
                dev_names = {
                    r["serial_number"]: r["display_name"] for r in await dev_cursor.fetchall()
                }

                results: list[RecentFrtPunchItem] = []
                seen_ids: set[str] = set()
                for ob in outbox_rows:
                    event_id_str = str(ob["outbox_event_id"])
                    raw = self._vault.decrypt_str(
                        str(ob["payload_encrypted"]),
                        aad_context=self.outbox_aad(event_id_str),
                    )
                    payload = OfflineAdmsPunchPayload.model_validate(json.loads(raw))
                    if allowed_serials and payload.device_serial not in allowed_serials:
                        continue
                    is_in_punch = payload.decision == PunchDecision.ACCEPTED_IN or (
                        payload.decision == PunchDecision.DUPLICATE_IGNORED
                        and payload.resulting_presence != PresenceState.OUTSIDE
                    )
                    is_out_punch = payload.decision == PunchDecision.ACCEPTED_OUT or (
                        payload.decision == PunchDecision.DUPLICATE_IGNORED
                        and payload.resulting_presence == PresenceState.OUTSIDE
                    )
                    if effective_dir == "IN" and not is_in_punch:
                        continue
                    if effective_dir == "OUT" and not is_out_punch:
                        continue
                    if effective_dir == "BOTH" and not (is_in_punch or is_out_punch):
                        continue
                    id_key = str(payload.identity_id or payload.device_pin)
                    if id_key in seen_ids:
                        continue
                    person: IdentityEdgeCacheItem | None = None
                    if payload.identity_id is not None:
                        p_cur = await conn.execute(
                            "SELECT * FROM cached_identities WHERE id = ?",
                            (str(payload.identity_id),),
                        )
                        p_row = await p_cur.fetchone()
                        person = self._row_to_identity(p_row) if p_row is not None else None
                    elif payload.device_pin > 0:
                        p_cur = await conn.execute(
                            "SELECT * FROM cached_identities WHERE device_pin = ?",
                            (payload.device_pin,),
                        )
                        p_row = await p_cur.fetchone()
                        person = self._row_to_identity(p_row) if p_row is not None else None
                    if person is None:
                        continue
                    seen_ids.add(id_key)
                    pin_num = person.device_pin or payload.device_pin
                    emp_id = str(pin_num) if pin_num > 0 else person.display_pass_code
                    results.append(
                        RecentFrtPunchItem(
                            tx_id=UUID(ob["outbox_event_id"]),
                            event_time=_ensure_utc(datetime.fromisoformat(ob["occurred_at"])),
                            gate_id=ob["gate_id"],
                            device_serial=payload.device_serial,
                            device_display_name=dev_names.get(
                                payload.device_serial,
                                payload.device_serial,
                            ),
                            device_pin=pin_num,
                            identity_id=person.id,
                            display_pass_code=person.display_pass_code,
                            full_name=person.full_name,
                            rank_or_title=person.rank_or_title,
                            category=person.category.value,
                            decision=payload.decision,
                            resulting_presence=payload.resulting_presence,
                            employee_id=emp_id,
                        )
                    )
                    if len(results) >= offset + limit:
                        break
                return results[offset : offset + limit]

    async def get_vehicle_by_plate(self, plate_norm: str) -> VehicleEdgeCacheItem | None:
        """Fetch cached vehicle record by normalized plate string."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT * FROM cached_vehicles WHERE plate_number_normalized = ?",
                    (plate_norm,),
                )
                row = await cursor.fetchone()
                return self._row_to_vehicle(row) if row is not None else None

    async def get_vehicle_by_id(self, vehicle_id: UUID) -> VehicleEdgeCacheItem | None:
        """Fetch cached vehicle record by UUID."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT * FROM cached_vehicles WHERE id = ?",
                    (str(vehicle_id),),
                )
                row = await cursor.fetchone()
                return self._row_to_vehicle(row) if row is not None else None

    async def get_visitor_pass_by_id(self, pass_id: UUID) -> VisitorPassEdgeCacheItem | None:
        """Fetch cached visitor pass by UUID."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT * FROM cached_visitor_passes WHERE id = ?",
                    (str(pass_id),),
                )
                row = await cursor.fetchone()
                return self._row_to_visitor_pass(row) if row is not None else None

    async def get_rfid_card(self, card_number: int) -> RfidCardResponse | None:
        """Fetch cached serialized 001..200 RFID card state."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cursor = await conn.execute(
                    "SELECT * FROM cached_rfid_cards WHERE card_number = ?",
                    (card_number,),
                )
                row = await cursor.fetchone()
                return self._row_to_rfid_card(row) if row is not None else None

    async def record_adms_punch_and_enqueue(
        self,
        *,
        identity_id: UUID | None,
        decision: PunchDecision,
        resulting_presence: PresenceState | None,
        gate_id: str,
        occurred_at: datetime,
        outbox_item: EdgeOutboxEventItem,
    ) -> None:
        """Atomically update local identity presence (when accepted) and queue outbox event."""
        await self._ensure_initialized()
        occurred_iso = _ensure_utc(occurred_at).isoformat()
        now_iso = datetime.now(UTC).isoformat()
        async with self._lock:
            async with self._connect() as conn:
                if (
                    identity_id is not None
                    and decision in {PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT}
                    and resulting_presence is not None
                ):
                    await conn.execute(
                        """
                        UPDATE cached_identities
                        SET presence_state = ?,
                            last_accepted_punch_at = ?,
                            last_gate_id = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            resulting_presence.value,
                            occurred_iso,
                            gate_id,
                            now_iso,
                            str(identity_id),
                        ),
                    )
                await self._insert_outbox_in_tx(conn, outbox_item)
                await conn.commit()

    async def record_anpr_and_enqueue(
        self,
        *,
        vehicle_id: UUID | None,
        movement_decision: PunchDecision,
        resulting_presence: PresenceState | None,
        gate_id: str,
        scanned_at: datetime,
        outbox_item: EdgeOutboxEventItem,
    ) -> None:
        """Atomically update local vehicle presence (when accepted) and queue ANPR outbox."""
        await self._ensure_initialized()
        scanned_iso = _ensure_utc(scanned_at).isoformat()
        now_iso = datetime.now(UTC).isoformat()
        async with self._lock:
            async with self._connect() as conn:
                if (
                    vehicle_id is not None
                    and movement_decision in {PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT}
                    and resulting_presence is not None
                ):
                    await conn.execute(
                        """
                        UPDATE cached_vehicles
                        SET presence_state = ?,
                            last_accepted_scan_at = ?,
                            last_gate_id = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            resulting_presence.value,
                            scanned_iso,
                            gate_id,
                            now_iso,
                            str(vehicle_id),
                        ),
                    )
                await self._insert_outbox_in_tx(conn, outbox_item)
                await conn.commit()

    async def checkout_visitor_and_enqueue(
        self,
        *,
        pass_id: UUID,
        gate_id: str,
        checked_out_at: datetime,
        rfid_card_number: int | None,
        outbox_item: EdgeOutboxEventItem,
    ) -> VisitorPassEdgeCacheItem:
        """Atomically close visitor pass, release RFID card, and queue outbox event."""
        await self._ensure_initialized()
        out_iso = _ensure_utc(checked_out_at).isoformat()
        now_iso = datetime.now(UTC).isoformat()
        async with self._lock:
            async with self._connect() as conn:
                await conn.execute(
                    """
                    UPDATE cached_visitor_passes
                    SET status = ?,
                        checked_out_at = ?,
                        checked_out_gate_id = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        VisitorPassStatus.CHECKED_OUT_CLOSED.value,
                        out_iso,
                        gate_id,
                        now_iso,
                        str(pass_id),
                    ),
                )
                if rfid_card_number is not None:
                    await conn.execute(
                        """
                        UPDATE cached_rfid_cards
                        SET status = ?,
                            current_visitor_pass_id = NULL,
                            updated_at = ?
                        WHERE card_number = ? AND current_visitor_pass_id = ?
                        """,
                        (
                            RfidCardStatus.AVAILABLE.value,
                            now_iso,
                            rfid_card_number,
                            str(pass_id),
                        ),
                    )
                await self._insert_outbox_in_tx(conn, outbox_item)
                await conn.commit()
                cursor = await conn.execute(
                    "SELECT * FROM cached_visitor_passes WHERE id = ?",
                    (str(pass_id),),
                )
                row = await cursor.fetchone()
                if row is None:  # pragma: no cover - verified by caller before update
                    raise LookupError(f"Visitor pass {pass_id} disappeared")
                return self._row_to_visitor_pass(row)

    async def record_ba_check_and_enqueue(
        self,
        *,
        subject_identity_id: UUID | None,
        subject_visitor_pass_id: UUID | None,
        auto_suspend: bool,
        outbox_item: EdgeOutboxEventItem,
    ) -> tuple[str | None, str | None]:
        """Atomically suspend failed BA subjects locally and queue OFFLINE_BA_CHECK."""
        await self._ensure_initialized()
        now_iso = datetime.now(UTC).isoformat()
        new_status: str | None = None
        status_reason: str | None = None

        async with self._lock:
            async with self._connect() as conn:
                if subject_identity_id is not None:
                    if auto_suspend:
                        await conn.execute(
                            """
                            UPDATE cached_identities
                            SET status = ?, updated_at = ?
                            WHERE id = ? AND status = ?
                            """,
                            (
                                IdentityStatus.SUSPENDED.value,
                                now_iso,
                                str(subject_identity_id),
                                IdentityStatus.ACTIVE.value,
                            ),
                        )
                        await conn.execute(
                            """
                            UPDATE cached_vehicles
                            SET status = ?, status_reason = ?, owner_status = ?, updated_at = ?
                            WHERE owner_identity_id = ? AND status = ? AND is_blacklisted = 0
                            """,
                            (
                                VehicleStatus.SUSPENDED.value,
                                StatusTransitionReason.FAILED_BA_CHECK.value,
                                IdentityStatus.SUSPENDED.value,
                                now_iso,
                                str(subject_identity_id),
                                VehicleStatus.ACTIVE.value,
                            ),
                        )
                    cursor = await conn.execute(
                        "SELECT status FROM cached_identities WHERE id = ?",
                        (str(subject_identity_id),),
                    )
                    row = await cursor.fetchone()
                    new_status = str(row["status"]) if row is not None else None
                    if auto_suspend:
                        status_reason = StatusTransitionReason.FAILED_BA_CHECK.value
                elif subject_visitor_pass_id is not None:
                    if auto_suspend:
                        cur_vp = await conn.execute(
                            "SELECT rfid_card_number FROM cached_visitor_passes WHERE id = ?",
                            (str(subject_visitor_pass_id),),
                        )
                        vp_row = await cur_vp.fetchone()
                        await conn.execute(
                            """
                            UPDATE cached_visitor_passes
                            SET status = ?, updated_at = ?
                            WHERE id = ? AND status IN (?, ?)
                            """,
                            (
                                VisitorPassStatus.REVOKED.value,
                                now_iso,
                                str(subject_visitor_pass_id),
                                VisitorPassStatus.CHECKED_IN_ACTIVE.value,
                                VisitorPassStatus.OVERSTAY_ALERT.value,
                            ),
                        )
                        if vp_row is not None and vp_row["rfid_card_number"] is not None:
                            await conn.execute(
                                """
                                UPDATE cached_rfid_cards
                                SET status = ?, current_visitor_pass_id = NULL, updated_at = ?
                                WHERE card_number = ? AND current_visitor_pass_id = ?
                                """,
                                (
                                    RfidCardStatus.AVAILABLE.value,
                                    now_iso,
                                    int(vp_row["rfid_card_number"]),
                                    str(subject_visitor_pass_id),
                                ),
                            )
                        status_reason = StatusTransitionReason.FAILED_BA_CHECK.value
                    cursor = await conn.execute(
                        "SELECT status FROM cached_visitor_passes WHERE id = ?",
                        (str(subject_visitor_pass_id),),
                    )
                    row = await cursor.fetchone()
                    new_status = str(row["status"]) if row is not None else None

                await self._insert_outbox_in_tx(conn, outbox_item)
                await conn.commit()

        return (new_status, status_reason)

    async def manual_checkout_identity_and_enqueue(
        self,
        *,
        identity_id: UUID,
        gate_id: str,
        checked_out_at: datetime,
        outbox_item: EdgeOutboxEventItem,
    ) -> None:
        """Atomically mark identity OUTSIDE locally and queue OFFLINE_MANUAL_CHECKOUT."""
        await self._ensure_initialized()
        out_iso = _ensure_utc(checked_out_at).isoformat()
        now_iso = datetime.now(UTC).isoformat()
        async with self._lock:
            async with self._connect() as conn:
                await conn.execute(
                    """
                    UPDATE cached_identities
                    SET presence_state = ?,
                        last_accepted_punch_at = ?,
                        last_gate_id = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        PresenceState.OUTSIDE.value,
                        out_iso,
                        gate_id,
                        now_iso,
                        str(identity_id),
                    ),
                )
                await self._insert_outbox_in_tx(conn, outbox_item)
                await conn.commit()

    async def manual_checkout_vehicle_and_enqueue(
        self,
        *,
        vehicle_id: UUID,
        gate_id: str,
        checked_out_at: datetime,
        outbox_item: EdgeOutboxEventItem,
    ) -> None:
        """Atomically mark vehicle OUTSIDE locally and queue OFFLINE_MANUAL_CHECKOUT."""
        await self._ensure_initialized()
        out_iso = _ensure_utc(checked_out_at).isoformat()
        now_iso = datetime.now(UTC).isoformat()
        async with self._lock:
            async with self._connect() as conn:
                await conn.execute(
                    """
                    UPDATE cached_vehicles
                    SET presence_state = ?,
                        last_accepted_scan_at = ?,
                        last_gate_id = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        PresenceState.OUTSIDE.value,
                        out_iso,
                        gate_id,
                        now_iso,
                        str(vehicle_id),
                    ),
                )
                await self._insert_outbox_in_tx(conn, outbox_item)
                await conn.commit()

    async def get_cache_counts(self) -> dict[str, int]:
        """Return zero-PII record counts across local replica tables and outbox."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                counts: dict[str, int] = {}
                for key, query in (
                    (
                        "outbox_pending_count",
                        "SELECT COUNT(*) FROM edge_outbox_queue WHERE status = 'PENDING'",
                    ),
                    ("cached_identities_count", "SELECT COUNT(*) FROM cached_identities"),
                    ("cached_vehicles_count", "SELECT COUNT(*) FROM cached_vehicles"),
                    ("cached_visitors_count", "SELECT COUNT(*) FROM cached_visitor_passes"),
                    ("cached_devices_count", "SELECT COUNT(*) FROM cached_devices"),
                ):
                    cur = await conn.execute(query)
                    row = await cur.fetchone()
                    counts[key] = int(row[0]) if row is not None else 0
                return counts

    async def list_pending_outbox_kinds(self) -> list[EdgeOutboxEventKind]:
        """Return ordered EdgeOutboxEventKind values currently awaiting flush."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cur = await conn.execute(
                    "SELECT event_kind FROM edge_outbox_queue "
                    "WHERE status = 'PENDING' ORDER BY seq_id ASC"
                )
                rows = await cur.fetchall()
                return [EdgeOutboxEventKind(str(r["event_kind"])) for r in rows]

    async def get_local_config(self, config_key: str) -> str | None:
        """Read a workstation-local runtime setting persisted in SQLite."""
        await self._ensure_initialized()
        cleaned_key = config_key.strip()
        if not cleaned_key:
            return None
        async with self._lock:
            async with self._connect() as conn:
                cur = await conn.execute(
                    "SELECT config_value FROM workstation_local_config WHERE config_key = ?",
                    (cleaned_key,),
                )
                row = await cur.fetchone()
                return str(row["config_value"]) if row is not None else None

    async def set_local_config(self, config_key: str, config_value: str) -> None:
        """Persist a workstation-local runtime setting atomically in SQLite."""
        await self._ensure_initialized()
        cleaned_key = config_key.strip()
        now_iso = datetime.now(UTC).isoformat()
        async with self._lock:
            async with self._connect() as conn:
                await conn.execute(
                    """
                    INSERT INTO workstation_local_config (config_key, config_value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(config_key) DO UPDATE SET
                        config_value = excluded.config_value,
                        updated_at = excluded.updated_at
                    """,
                    (cleaned_key, config_value, now_iso),
                )
                await conn.commit()

    async def get_ba_gate_id(self, default_gate_id: str) -> str:
        """Return configured BA analyzer gate ID or fall back to workstation default."""
        configured = await self.get_local_config("ba_gate_id")
        if configured and configured.strip():
            return configured.strip().upper()
        return default_gate_id.strip().upper()

    async def set_ba_gate_id(self, gate_id: str) -> str:
        """Persist configured gate ID for the workstation's connected BA analyzer."""
        normalized = gate_id.strip().upper()
        if not normalized:
            raise ValueError("gate_id must not be blank")
        await self.set_local_config("ba_gate_id", normalized)
        return normalized

    async def get_ba_punch_direction(self) -> Literal["IN", "OUT", "BOTH"]:
        """Return configured BA punch direction filter (IN, OUT, or BOTH)."""
        raw = (await self.get_local_config("ba_punch_direction") or "").strip().upper()
        if raw in {"IN", "OUT", "BOTH"}:
            return raw  # type: ignore[return-value]
        return "IN"

    async def set_ba_punch_direction(self, direction: str) -> Literal["IN", "OUT", "BOTH"]:
        """Persist configured BA punch direction filter."""
        normalized = direction.strip().upper()
        if normalized not in {"IN", "OUT", "BOTH"}:
            raise ValueError("punch_direction must be IN, OUT, or BOTH")
        await self.set_local_config("ba_punch_direction", normalized)
        return normalized  # type: ignore[return-value]

    async def get_ba_device_serials(self) -> list[str]:
        """Return configured FRT device serial filter (empty list means all devices at gate)."""
        raw = await self.get_local_config("ba_device_serials")
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(parsed, list):
            return []
        return [str(item).strip() for item in parsed if str(item).strip()]

    async def set_ba_device_serials(self, serials: list[str]) -> list[str]:
        """Persist configured FRT device serial filter for the BA workstation."""
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in serials:
            tok = str(item).strip()
            if tok and tok.upper() != "ALL" and tok not in seen:
                seen.add(tok)
                cleaned.append(tok)
        await self.set_local_config(
            "ba_device_serials",
            json.dumps(cleaned, separators=(",", ":"), ensure_ascii=True),
        )
        return cleaned

    async def get_ba_disconnect_grace_sec(self, default_sec: int = 60) -> int:
        """Return configured disconnect hold duration in seconds (0 = until removed manually)."""
        raw = await self.get_local_config("ba_disconnect_grace_sec")
        if raw is None:
            return default_sec
        try:
            parsed = int(raw.strip())
        except ValueError:
            return default_sec
        return max(0, min(3600, parsed))

    async def set_ba_disconnect_grace_sec(self, grace_sec: int) -> int:
        """Persist disconnect hold duration in seconds (0 = until removed manually)."""
        clamped = max(0, min(3600, int(grace_sec)))
        await self.set_local_config("ba_disconnect_grace_sec", str(clamped))
        return clamped

    async def list_cached_devices(self) -> list[dict[str, Any]]:
        """Return locally cached ADMS FRT devices sorted by gate and display name."""
        await self._ensure_initialized()
        async with self._lock:
            async with self._connect() as conn:
                cur = await conn.execute(
                    """
                    SELECT serial_number, display_name, gate_id, lane_type,
                           operational_mode, is_enabled
                    FROM cached_devices
                    ORDER BY gate_id ASC, display_name ASC
                    """
                )
                rows = await cur.fetchall()
                return [
                    {
                        "serial_number": str(r["serial_number"]),
                        "display_name": str(r["display_name"]),
                        "gate_id": str(r["gate_id"]),
                        "lane_type": str(r["lane_type"]),
                        "operational_mode": str(r["operational_mode"]),
                        "is_enabled": bool(r["is_enabled"]),
                    }
                    for r in rows
                ]

    async def get_known_ba_device_serials(self) -> list[str]:
        """Return BA analyzer USB serials whose workstation gate setup was already confirmed."""
        raw = await self.get_local_config("ba_known_device_serials")
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(parsed, list):
            return []
        return [str(item).strip() for item in parsed if str(item).strip()]

    async def is_ba_device_first_time(self, device_serial: str | None) -> bool:
        """Return True only when a valid connected BA device has never been setup here."""
        cleaned = (device_serial or "").strip()
        if not cleaned:
            return False
        known = await self.get_known_ba_device_serials()
        return cleaned not in known

    async def mark_ba_device_known(self, device_serial: str | None) -> list[str]:
        """Mark a connected BA device serial as configured on this workstation."""
        cleaned = (device_serial or "").strip()
        known = await self.get_known_ba_device_serials()
        if cleaned and cleaned not in known:
            known.append(cleaned)
            await self.set_local_config("ba_known_device_serials", json.dumps(known))
        return known

    async def get_ba_companion_provisioned_version(
        self,
        device_serial: str | None,
    ) -> int | None:
        """Return last companion APK versionCode provisioned onto this BA serial, if any."""
        cleaned = (device_serial or "").strip()
        if not cleaned:
            return None
        raw = await self.get_local_config("ba_companion_provisioned_versions")
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if not isinstance(parsed, dict):
            return None
        val = parsed.get(cleaned)
        return int(val) if isinstance(val, int) else None

    async def mark_ba_companion_provisioned_version(
        self,
        device_serial: str | None,
        version_code: int,
    ) -> None:
        """Persist provisioned companion APK versionCode for fast single-command reconnects."""
        cleaned = (device_serial or "").strip()
        if not cleaned:
            return
        raw = await self.get_local_config("ba_companion_provisioned_versions")
        mapping: dict[str, int] = {}
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    mapping = {str(k): int(v) for k, v in parsed.items() if isinstance(v, int)}
            except (json.JSONDecodeError, ValueError):
                mapping = {}
        if mapping.get(cleaned) == version_code:
            return
        mapping[cleaned] = version_code
        await self.set_local_config(
            "ba_companion_provisioned_versions",
            json.dumps(mapping, separators=(",", ":"), ensure_ascii=True),
        )

    async def get_recent_ba_records(self, limit: int = 30) -> list[dict[str, Any]]:
        """Return persisted recent BA test records with user details for BA/workstation UI."""
        raw = await self.get_local_config("ba_recent_records")
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(parsed, list):
            return []
        items = [item for item in parsed if isinstance(item, dict)]
        return items[:limit] if limit > 0 else items

    async def append_recent_ba_record(
        self,
        record: dict[str, Any],
        *,
        max_items: int = 30,
    ) -> list[dict[str, Any]]:
        """Prepend a recorded BA test entry and persist the bounded list locally."""
        existing = await self.get_recent_ba_records()
        rec_id = str(record.get("id") or "")
        deduped = [item for item in existing if not rec_id or str(item.get("id") or "") != rec_id]
        updated = [record, *deduped][:max_items]
        await self.set_local_config(
            "ba_recent_records",
            json.dumps(updated, separators=(",", ":"), ensure_ascii=True),
        )
        return updated
