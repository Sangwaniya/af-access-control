"""Core Server workstation registry, watermark delta-sync, and idempotent outbox reconciler."""

from __future__ import annotations

import base64
import binascii
import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_sensitive_identifiers, scrub_value
from core_server.models.device import DeviceRecord, GateAccessWindow
from core_server.models.identity import IdentityGatePermission, IdentityProfile
from core_server.models.navigation_shortcut import NavigationShortcut
from core_server.models.transaction import GateTransaction
from core_server.models.vehicle import VehicleGateLog, VehicleRecord
from core_server.models.visitor_rfid import (
    BreathalyzerCheck,
    RfidCardInventory,
    VisitorPass,
)
from core_server.models.watchdog_alert import SecurityWatchdogAlert
from core_server.models.workstation_node import EdgeReconciledEvent, WorkstationNode
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    TokenService,
    WorkstationNodePrincipal,
)
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.audit_service import AuditService
from core_server.services.network_probe import lookup_kernel_arp_mac, normalize_mac
from core_server.services.policy_governance_service import PolicyGovernanceService
from core_server.services.transaction_logger import TransactionLogger
from core_server.services.vehicle_service import cascade_owner_vehicles_in_session
from shared_contracts.enums import (
    AlertStatus,
    BreathalyzerResult,
    EdgeOperatingMode,
    EdgeOutboxEventKind,
    IdentityStatus,
    LaneType,
    ManualCheckoutSubjectKind,
    PresenceState,
    PunchDecision,
    RfidCardStatus,
    StatusTransitionReason,
    VehicleCategory,
    VerificationMethod,
    VisitorPassStatus,
    WorkstationRole,
)
from shared_contracts.schemas import (
    ApprovalLineageSummary,
    ApproverStampRecord,
    DeviceResponse,
    EdgeDeltaSnapshotResponse,
    EdgeHeartbeatRequest,
    EdgeHeartbeatResponse,
    EdgeOutboxEventItem,
    EdgePolicyBundlePayload,
    EdgeReconcileBatchRequest,
    EdgeReconcileBatchResponse,
    GateAccessWindowResponse,
    GatePermissionInput,
    IdentityEdgeCacheItem,
    NavigationShortcutResponse,
    OfflineAdmsPunchPayload,
    OfflineBaCheckPayload,
    OfflineManualCheckoutPayload,
    OfflineVehicleAnprPayload,
    OfflineVisitorCheckoutPayload,
    RecentFrtPunchesResponse,
    RecentFrtPunchItem,
    RfidCardResponse,
    VehicleEdgeCacheItem,
    VisitorPassEdgeCacheItem,
    WorkstationNodeDeleteResponse,
    WorkstationNodeRegisterRequest,
    WorkstationNodeResponse,
    WorkstationNodeTokenResponse,
    WorkstationNodeUpdateRequest,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")


class EdgeSyncNotFoundError(LookupError):
    """Raised when a workstation node or referenced reconciliation target does not exist."""


class EdgeSyncForbiddenError(PermissionError):
    """Raised when an unregistered or disabled workstation node contacts edge-sync APIs."""


class EdgeSyncValidationError(ValueError):
    """Raised when pagination cursor or reconciliation parameters are invalid."""


class EdgeSyncConflictError(ValueError):
    """Raised when workstation MAC address or state conflicts with an existing node."""


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _ensure_utc_opt(dt: datetime | None) -> datetime | None:
    return _ensure_utc(dt) if dt is not None else None


def _for_db_ts(dt: datetime) -> datetime:
    return _ensure_utc(dt).replace(tzinfo=UTC)


def _encode_cursor(state: dict[str, Any]) -> str:
    raw = json.dumps(state, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None) -> dict[str, Any]:
    if not cursor:
        return {}
    padded = f"{cursor}{'=' * (-len(cursor) % 4)}"
    try:
        decoded = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise EdgeSyncValidationError("Invalid edge delta pagination cursor") from exc
    if not isinstance(decoded, dict):
        raise EdgeSyncValidationError("Malformed edge delta pagination cursor")
    return decoded


def _parse_ts_pk_cursor(
    raw_entry: Any,
    *,
    int_pk: bool = False,
) -> tuple[datetime, UUID | int] | None:
    if raw_entry is None or raw_entry == "DONE":
        return None
    if not isinstance(raw_entry, list) or len(raw_entry) != 2:
        raise EdgeSyncValidationError("Invalid edge delta cursor entry")
    try:
        ts = _ensure_utc(datetime.fromisoformat(str(raw_entry[0])))
        pk: UUID | int = int(raw_entry[1]) if int_pk else UUID(str(raw_entry[1]))
    except (TypeError, ValueError) as exc:
        raise EdgeSyncValidationError("Corrupted timestamp/pk in edge delta cursor") from exc
    return (ts, pk)


def _format_owner_summary(owner: IdentityProfile) -> str:
    rank_prefix = f"{owner.rank_or_title} " if owner.rank_or_title else ""
    return f"{rank_prefix}{owner.full_name} ({owner.display_pass_code})"


def _lane_for_vehicle_category(category: VehicleCategory) -> LaneType:
    if category is VehicleCategory.TWO_WHEELER:
        return LaneType.TWO_WHEELER
    if category in {VehicleCategory.HEAVY_COMMERCIAL, VehicleCategory.SCHOOL_BUS}:
        return LaneType.HEAVY_VEHICLE
    return LaneType.FOUR_WHEELER


class EdgeSyncService:
    """Manages workstation nodes, paginated delta snapshots, and outbox reconciliation."""

    def __init__(
        self,
        *,
        token_service: TokenService,
        audit_service: AuditService,
        tx_logger: TransactionLogger,
        policy_service: PolicyGovernanceService,
        adms_orchestrator: AdmsSyncOrchestrator,
    ) -> None:
        self._token_service = token_service
        self._audit_service = audit_service
        self._tx_logger = tx_logger
        self._policy_service = policy_service
        self._adms_orchestrator = adms_orchestrator
        self._node_peripherals: dict[str, dict[str, Any]] = {}

    def _to_node_response(self, node: WorkstationNode) -> WorkstationNodeResponse:
        periph = self._node_peripherals.get(node.workstation_code, {})
        return WorkstationNodeResponse(
            id=node.id,
            workstation_code=node.workstation_code,
            display_name=node.display_name,
            assigned_gate_id=node.assigned_gate_id,
            lan_ip_address=node.lan_ip_address,
            mac_address=node.mac_address,
            workstation_role=node.workstation_role,
            is_hot_standby=node.is_hot_standby,
            operating_mode=node.operating_mode,
            software_version=node.software_version,
            last_synced_watermark=_ensure_utc_opt(node.last_synced_watermark),
            last_heartbeat_at=_ensure_utc_opt(node.last_heartbeat_at),
            outbox_pending_count=node.outbox_pending_count,
            ssd_free_gb=node.ssd_free_gb,
            hdd_free_gb=node.hdd_free_gb,
            replication_lag_ms=node.replication_lag_ms,
            last_mirrored_backup_id=node.last_mirrored_backup_id,
            last_mirrored_at=_ensure_utc_opt(node.last_mirrored_at),
            is_enabled=node.is_enabled,
            is_archived=node.is_archived,
            registered_by_service_no=node.registered_by_service_no,
            created_at=_ensure_utc(node.created_at),
            updated_at=_ensure_utc(node.updated_at),
            adb_ba_enabled=bool(periph.get("adb_ba_enabled", False)),
            adb_ba_state=periph.get("adb_ba_state"),
            adb_ba_serial=periph.get("adb_ba_serial"),
            adb_ba_model=periph.get("adb_ba_model"),
            adb_ba_battery_level=periph.get("adb_ba_battery_level"),
            adb_ba_usb_powered=periph.get("adb_ba_usb_powered"),
            adb_ba_detail=periph.get("adb_ba_detail"),
            qr_reader_enabled=bool(periph.get("qr_reader_enabled", False)),
            anpr_enabled=bool(periph.get("anpr_enabled", False)),
        )

    async def get_active_node(
        self,
        session: AsyncSession,
        workstation_code: str,
    ) -> WorkstationNode:
        """Fetch an active (non-archived) workstation node by code or raise 404."""
        normalized_code = workstation_code.strip().upper()
        node = (
            await session.execute(
                select(WorkstationNode)
                .where(
                    WorkstationNode.workstation_code == normalized_code,
                    WorkstationNode.is_archived.is_(False),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if node is None:
            raise EdgeSyncNotFoundError(f"Workstation node {normalized_code} not found")
        return node

    async def _ensure_mac_unbound(
        self,
        session: AsyncSession,
        *,
        mac_address: str | None,
        owner_code: str,
    ) -> None:
        if mac_address is None:
            return
        conflict = (
            await session.execute(
                select(WorkstationNode)
                .where(
                    WorkstationNode.mac_address == mac_address,
                    WorkstationNode.workstation_code != owner_code,
                    WorkstationNode.is_archived.is_(False),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if conflict is not None:
            raise EdgeSyncConflictError(
                f"MAC address {mac_address} is already bound to workstation "
                f"{conflict.workstation_code}"
            )

    async def verify_enabled_node(
        self,
        session: AsyncSession,
        principal: WorkstationNodePrincipal,
    ) -> WorkstationNode:
        """Verify that the authenticated workstation node exists and is enabled."""
        return await self._require_enabled_node(session, principal)

    async def _require_enabled_node(
        self,
        session: AsyncSession,
        principal: WorkstationNodePrincipal,
        *,
        reported_mac: str | None = None,
        client_ip: str | None = None,
    ) -> WorkstationNode:
        node = (
            await session.execute(
                select(WorkstationNode)
                .where(
                    WorkstationNode.id == principal.node_id,
                    WorkstationNode.workstation_code == principal.workstation_code,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if node is None or not node.is_enabled or node.is_archived:
            raise EdgeSyncForbiddenError(
                f"Workstation node {principal.workstation_code} is disabled or unregistered"
            )

        norm_reported = normalize_mac(reported_mac)
        arp_mac, _ = lookup_kernel_arp_mac(client_ip) if client_ip is not None else (None, None)
        effective_mac = norm_reported or arp_mac

        if effective_mac is not None:
            foreign = (
                await session.execute(
                    select(WorkstationNode)
                    .where(
                        WorkstationNode.mac_address == effective_mac,
                        WorkstationNode.id != node.id,
                        WorkstationNode.is_archived.is_(False),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if foreign is not None or (
                node.mac_address is not None and effective_mac != node.mac_address
            ):
                await self._audit_service.record_event(
                    session,
                    actor_id=None,
                    actor_service_no=node.workstation_code,
                    actor_role="EDGE_NODE",
                    action_type="WORKSTATION_MAC_SPOOF_DETECTED",
                    target_type="workstation_nodes",
                    target_id=node.workstation_code,
                    before_state={"bound_mac": node.mac_address},
                    after_state={
                        "claimed_mac": effective_mac,
                        "client_ip": client_ip,
                        "conflict_workstation": foreign.workstation_code if foreign else None,
                    },
                )
                await session.commit()
                raise EdgeSyncForbiddenError(
                    f"Workstation {node.workstation_code} failed hardware MAC binding verification"
                )
            if node.mac_address is None:
                node.mac_address = effective_mac

        return node

    async def register_node(
        self,
        session: AsyncSession,
        *,
        payload: WorkstationNodeRegisterRequest,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> WorkstationNodeTokenResponse:
        """Register or update a workstation node and mint a scoped EDGE_NODE token."""
        now_utc = datetime.now(UTC)
        resolved_mac = payload.mac_address
        if resolved_mac is None and payload.lan_ip_address is not None:
            resolved_mac, _ = lookup_kernel_arp_mac(payload.lan_ip_address)
        await self._ensure_mac_unbound(
            session,
            mac_address=resolved_mac,
            owner_code=payload.workstation_code,
        )

        existing = (
            await session.execute(
                select(WorkstationNode)
                .where(WorkstationNode.workstation_code == payload.workstation_code)
                .limit(1)
            )
        ).scalar_one_or_none()

        if existing is None:
            node = WorkstationNode(
                id=uuid4(),
                workstation_code=payload.workstation_code,
                display_name=payload.display_name,
                assigned_gate_id=payload.assigned_gate_id,
                lan_ip_address=payload.lan_ip_address,
                mac_address=resolved_mac,
                workstation_role=payload.workstation_role,
                is_hot_standby=payload.is_hot_standby,
                operating_mode=EdgeOperatingMode.DEGRADED_BOOTSTRAPPING,
                software_version=payload.software_version,
                outbox_pending_count=0,
                is_enabled=True,
                is_archived=False,
                registered_by_service_no=actor.service_no,
                created_at=now_utc,
                updated_at=now_utc,
            )
            session.add(node)
            await session.flush()
            before_state: dict[str, Any] | None = None
            action_type = "WORKSTATION_NODE_REGISTERED"
        else:
            before_state = {
                "display_name": existing.display_name,
                "assigned_gate_id": existing.assigned_gate_id,
                "lan_ip_address": existing.lan_ip_address,
                "mac_address": existing.mac_address,
                "workstation_role": (
                    existing.workstation_role.value if existing.workstation_role else None
                ),
                "is_hot_standby": existing.is_hot_standby,
                "software_version": existing.software_version,
                "is_enabled": existing.is_enabled,
                "is_archived": existing.is_archived,
            }
            existing.display_name = payload.display_name
            existing.assigned_gate_id = payload.assigned_gate_id
            if payload.lan_ip_address is not None:
                existing.lan_ip_address = payload.lan_ip_address
            if resolved_mac is not None:
                existing.mac_address = resolved_mac
            existing.workstation_role = payload.workstation_role
            existing.is_hot_standby = payload.is_hot_standby
            existing.software_version = payload.software_version
            existing.is_enabled = True
            existing.is_archived = False
            existing.registered_by_service_no = actor.service_no
            existing.updated_at = now_utc
            node = existing
            action_type = "WORKSTATION_NODE_UPDATED"
            await session.flush()

        edge_token, expires_at = self._token_service.issue_edge_node_token(
            node_id=node.id,
            workstation_code=node.workstation_code,
            assigned_gate_id=node.assigned_gate_id,
            is_hot_standby=node.is_hot_standby,
            ttl_days=payload.ttl_days,
            now=now_utc,
        )

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type=action_type,
            target_type="workstation_nodes",
            target_id=node.workstation_code,
            before_state=before_state,
            after_state={
                "node_id": str(node.id),
                "workstation_code": node.workstation_code,
                "display_name": node.display_name,
                "assigned_gate_id": node.assigned_gate_id,
                "lan_ip_address": node.lan_ip_address,
                "mac_address": node.mac_address,
                "workstation_role": (
                    node.workstation_role.value if node.workstation_role else None
                ),
                "is_hot_standby": node.is_hot_standby,
                "software_version": node.software_version,
                "ttl_days": payload.ttl_days,
                "expires_at": expires_at.isoformat(),
            },
            approver_stamp=approver_stamp,
            recorded_at=now_utc,
        )
        await session.commit()

        return WorkstationNodeTokenResponse(
            node_id=node.id,
            workstation_code=node.workstation_code,
            display_name=node.display_name,
            assigned_gate_id=node.assigned_gate_id,
            workstation_role=node.workstation_role or WorkstationRole.MAIN_GATE_WORKSTATION,
            mac_address=node.mac_address,
            is_hot_standby=node.is_hot_standby,
            edge_node_token=edge_token,
            expires_at=expires_at,
        )

    async def update_node(
        self,
        session: AsyncSession,
        *,
        workstation_code: str,
        payload: WorkstationNodeUpdateRequest,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord | None = None,
    ) -> WorkstationNodeResponse:
        """Update workstation display name, gate location, IP/MAC binding, role, or status."""
        node = await self.get_active_node(session, workstation_code)
        resolved_mac = payload.mac_address
        if resolved_mac is None and payload.lan_ip_address is not None and node.mac_address is None:
            resolved_mac, _ = lookup_kernel_arp_mac(payload.lan_ip_address)
        await self._ensure_mac_unbound(
            session,
            mac_address=resolved_mac,
            owner_code=node.workstation_code,
        )

        before_state = {
            "display_name": node.display_name,
            "assigned_gate_id": node.assigned_gate_id,
            "lan_ip_address": node.lan_ip_address,
            "mac_address": node.mac_address,
            "workstation_role": node.workstation_role.value if node.workstation_role else None,
            "is_hot_standby": node.is_hot_standby,
            "is_enabled": node.is_enabled,
        }
        now_utc = datetime.now(UTC)

        if payload.display_name is not None:
            node.display_name = payload.display_name
        if payload.assigned_gate_id is not None:
            node.assigned_gate_id = payload.assigned_gate_id
        if payload.lan_ip_address is not None:
            node.lan_ip_address = payload.lan_ip_address
        if resolved_mac is not None:
            node.mac_address = resolved_mac
        if payload.workstation_role is not None:
            node.workstation_role = payload.workstation_role
        if payload.is_hot_standby is not None:
            node.is_hot_standby = payload.is_hot_standby
        if payload.is_enabled is not None:
            node.is_enabled = payload.is_enabled
        node.updated_at = now_utc

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type=(
                "WORKSTATION_NODE_ROLE_CHANGED"
                if approver_stamp is not None
                else "WORKSTATION_NODE_UPDATED"
            ),
            target_type="workstation_nodes",
            target_id=node.workstation_code,
            before_state=before_state,
            after_state={
                "display_name": node.display_name,
                "assigned_gate_id": node.assigned_gate_id,
                "lan_ip_address": node.lan_ip_address,
                "mac_address": node.mac_address,
                "workstation_role": (
                    node.workstation_role.value if node.workstation_role else None
                ),
                "is_hot_standby": node.is_hot_standby,
                "is_enabled": node.is_enabled,
            },
            approver_stamp=approver_stamp,
            recorded_at=now_utc,
        )
        await session.commit()
        return self._to_node_response(node)

    async def delete_node(
        self,
        session: AsyncSession,
        *,
        workstation_code: str,
        actor: OperatorPrincipal,
    ) -> WorkstationNodeDeleteResponse:
        """Delete a workstation node (or archive/disable it if historical outbox rows exist)."""
        node = await self.get_active_node(session, workstation_code)
        now_utc = datetime.now(UTC)
        before_state = {
            "node_id": str(node.id),
            "workstation_code": node.workstation_code,
            "display_name": node.display_name,
            "assigned_gate_id": node.assigned_gate_id,
            "lan_ip_address": node.lan_ip_address,
            "mac_address": node.mac_address,
            "workstation_role": node.workstation_role.value if node.workstation_role else None,
            "is_hot_standby": node.is_hot_standby,
        }

        has_history = (
            await session.execute(
                select(EdgeReconciledEvent.outbox_event_id)
                .where(EdgeReconciledEvent.node_id == node.id)
                .limit(1)
            )
        ).scalar_one_or_none() is not None

        if has_history:
            node.is_enabled = False
            node.is_archived = True
            node.mac_address = None
            node.updated_at = now_utc
            archived_for_history = True
            detail = (
                f"Workstation {node.workstation_code} disabled and archived "
                "(reconciled event history preserved)."
            )
        else:
            await session.delete(node)
            archived_for_history = False
            detail = f"Workstation {node.workstation_code} permanently removed."

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="WORKSTATION_NODE_REMOVED",
            target_type="workstation_nodes",
            target_id=workstation_code.strip().upper(),
            before_state=before_state,
            after_state={"archived_for_history": archived_for_history},
            recorded_at=now_utc,
        )
        await session.commit()
        return WorkstationNodeDeleteResponse(
            workstation_code=workstation_code.strip().upper(),
            removed=True,
            archived_for_history=archived_for_history,
            detail=detail,
        )

    async def list_nodes(self, session: AsyncSession) -> list[WorkstationNodeResponse]:
        """Return all active (non-archived) workstation nodes ordered by gate and code."""
        rows = (
            (
                await session.execute(
                    select(WorkstationNode)
                    .where(WorkstationNode.is_archived.is_(False))
                    .order_by(
                        WorkstationNode.assigned_gate_id.asc(),
                        WorkstationNode.workstation_code.asc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        return [self._to_node_response(row) for row in rows]

    async def record_heartbeat(
        self,
        session: AsyncSession,
        *,
        principal: WorkstationNodePrincipal,
        payload: EdgeHeartbeatRequest,
        reported_mac: str | None = None,
        client_ip: str | None = None,
    ) -> EdgeHeartbeatResponse:
        """Update workstation telemetry heartbeat and reject disabled or spoofed nodes."""
        node = await self._require_enabled_node(
            session,
            principal,
            reported_mac=reported_mac,
            client_ip=client_ip,
        )
        now_utc = datetime.now(UTC)

        node.operating_mode = payload.operating_mode
        if payload.last_synced_watermark is not None:
            node.last_synced_watermark = _ensure_utc(payload.last_synced_watermark)
        node.outbox_pending_count = payload.outbox_pending_count
        if payload.ssd_free_gb is not None:
            node.ssd_free_gb = payload.ssd_free_gb
        if payload.hdd_free_gb is not None:
            node.hdd_free_gb = payload.hdd_free_gb
        if payload.replication_lag_ms is not None:
            node.replication_lag_ms = payload.replication_lag_ms
        if payload.last_mirrored_backup_id is not None:
            node.last_mirrored_backup_id = payload.last_mirrored_backup_id
            node.last_mirrored_at = (
                _ensure_utc(payload.last_mirrored_at)
                if payload.last_mirrored_at is not None
                else now_utc
            )
        elif payload.last_mirrored_at is not None:
            node.last_mirrored_at = _ensure_utc(payload.last_mirrored_at)
        node.software_version = payload.software_version
        if payload.lan_ip_address is not None:
            node.lan_ip_address = payload.lan_ip_address
        node.last_heartbeat_at = now_utc
        node.updated_at = now_utc
        self._node_peripherals[node.workstation_code] = {
            "adb_ba_enabled": payload.adb_ba_enabled,
            "adb_ba_state": payload.adb_ba_state,
            "adb_ba_serial": payload.adb_ba_serial,
            "adb_ba_model": payload.adb_ba_model,
            "adb_ba_battery_level": payload.adb_ba_battery_level,
            "adb_ba_usb_powered": payload.adb_ba_usb_powered,
            "adb_ba_detail": payload.adb_ba_detail,
            "qr_reader_enabled": payload.qr_reader_enabled,
            "anpr_enabled": payload.anpr_enabled,
        }
        await session.commit()

        return EdgeHeartbeatResponse(
            node_id=node.id,
            workstation_code=node.workstation_code,
            operating_mode=node.operating_mode,
            last_heartbeat_at=_ensure_utc(node.last_heartbeat_at),
            last_synced_watermark=_ensure_utc_opt(node.last_synced_watermark),
            outbox_pending_count=node.outbox_pending_count,
            replication_lag_ms=node.replication_lag_ms,
            last_mirrored_backup_id=node.last_mirrored_backup_id,
            last_mirrored_at=_ensure_utc_opt(node.last_mirrored_at),
            server_time_utc=now_utc,
        )

    async def _build_policy_bundle(
        self,
        session: AsyncSession,
        *,
        as_of_time: datetime,
    ) -> EdgePolicyBundlePayload:
        active_policy = await self._policy_service.get_active_policy_version(session)
        gate_caps = await self._policy_service.list_gate_capabilities(
            session,
            as_of_time=as_of_time,
        )
        custom_rules = await self._policy_service.list_custom_rules(session)
        window_rows = (
            (
                await session.execute(
                    select(GateAccessWindow).order_by(GateAccessWindow.adms_timezone_id.asc())
                )
            )
            .scalars()
            .all()
        )
        access_windows = [
            GateAccessWindowResponse(
                id=win.id,
                window_code=win.window_code,
                adms_timezone_id=win.adms_timezone_id,
                display_name=win.display_name,
                start_time_ist=win.start_time_ist,
                end_time_ist=win.end_time_ist,
                allowed_weekdays=list(win.allowed_weekdays),
                allowed_gate_ids=list(win.allowed_gate_ids),
                is_active=win.is_active,
                updated_by_service_no=win.updated_by_service_no,
                updated_at=_ensure_utc(win.updated_at),
                adms_command_preview=win.to_adms_timezone_command(cmd_id=1),
            )
            for win in window_rows
        ]
        return EdgePolicyBundlePayload(
            active_policy=active_policy,
            gate_capabilities=gate_caps,
            custom_rules=custom_rules,
            access_windows=access_windows,
        )

    async def _fetch_paginated_rows(
        self,
        session: AsyncSession,
        *,
        model: Any,
        ts_col: Any,
        pk_col: Any,
        since: datetime | None,
        cursor_state: Any,
        limit: int,
        int_pk: bool = False,
        extra_since_filter: Any = None,
    ) -> tuple[list[Any], Any, datetime | None]:
        if cursor_state == "DONE":
            return ([], "DONE", None)

        stmt = select(model)
        parsed = _parse_ts_pk_cursor(cursor_state, int_pk=int_pk)
        if parsed is not None:
            last_ts, last_pk = parsed
            stmt = stmt.where(
                or_(
                    ts_col > _for_db_ts(last_ts),
                    and_(ts_col == _for_db_ts(last_ts), pk_col > last_pk),
                )
            )
            if extra_since_filter is not None:
                stmt = stmt.where(extra_since_filter)
        elif since is not None:
            since_filter = ts_col >= _for_db_ts(since)
            if extra_since_filter is not None:
                stmt = stmt.where(or_(extra_since_filter, since_filter))
            else:
                stmt = stmt.where(since_filter)

        stmt = stmt.order_by(ts_col.asc(), pk_col.asc()).limit(limit + 1)
        rows = list((await session.execute(stmt)).scalars().all())
        if len(rows) > limit:
            page_rows = rows[:limit]
            next_unreturned = rows[limit]
            last_row = page_rows[-1]
            last_ts_val = _ensure_utc(getattr(last_row, ts_col.key))
            last_pk_val = getattr(last_row, pk_col.key)
            next_ts_val = _ensure_utc(getattr(next_unreturned, ts_col.key))
            return (page_rows, [last_ts_val.isoformat(), str(last_pk_val)], next_ts_val)
        return (rows, "DONE", None)

    async def build_delta_snapshot(
        self,
        session: AsyncSession,
        *,
        principal: WorkstationNodePrincipal,
        since_utc: datetime | None = None,
        limit: int = 500,
        cursor: str | None = None,
    ) -> EdgeDeltaSnapshotResponse:
        """Build a paginated, zero-biometric-template watermark delta snapshot."""
        await self._require_enabled_node(session, principal)
        if limit < 1 or limit > 2000:
            raise EdgeSyncValidationError("limit must be between 1 and 2000")

        server_watermark_utc = datetime.now(UTC)
        since = _ensure_utc(since_utc) if since_utc is not None else None
        cursor_map = _decode_cursor(cursor)

        bundle = await self._build_policy_bundle(session, as_of_time=server_watermark_utc)

        dev_rows, dev_next, dev_next_ts = await self._fetch_paginated_rows(
            session,
            model=DeviceRecord,
            ts_col=DeviceRecord.updated_at,
            pk_col=DeviceRecord.id,
            since=since,
            cursor_state=cursor_map.get("devices"),
            limit=limit,
        )
        id_rows, id_next, id_next_ts = await self._fetch_paginated_rows(
            session,
            model=IdentityProfile,
            ts_col=IdentityProfile.updated_at,
            pk_col=IdentityProfile.id,
            since=since,
            cursor_state=cursor_map.get("identities"),
            limit=limit,
        )
        veh_rows, veh_next, veh_next_ts = await self._fetch_paginated_rows(
            session,
            model=VehicleRecord,
            ts_col=VehicleRecord.updated_at,
            pk_col=VehicleRecord.id,
            since=since,
            cursor_state=cursor_map.get("vehicles"),
            limit=limit,
        )
        vp_active_filter = VisitorPass.status.in_(
            [VisitorPassStatus.CHECKED_IN_ACTIVE, VisitorPassStatus.OVERSTAY_ALERT]
        )
        vp_rows, vp_next, vp_next_ts = await self._fetch_paginated_rows(
            session,
            model=VisitorPass,
            ts_col=VisitorPass.updated_at,
            pk_col=VisitorPass.id,
            since=since,
            cursor_state=cursor_map.get("visitors"),
            limit=limit,
            extra_since_filter=vp_active_filter if since is not None else None,
        )
        rfid_rows, rfid_next, rfid_next_ts = await self._fetch_paginated_rows(
            session,
            model=RfidCardInventory,
            ts_col=RfidCardInventory.updated_at,
            pk_col=RfidCardInventory.card_number,
            since=since,
            cursor_state=cursor_map.get("rfid"),
            limit=limit,
            int_pk=True,
        )

        # Hydrate IdentityGatePermission rows for identity page
        perms_by_identity: dict[UUID, list[GatePermissionInput]] = defaultdict(list)
        if id_rows:
            id_uuids = [row.id for row in id_rows]
            perm_rows = (
                (
                    await session.execute(
                        select(IdentityGatePermission)
                        .where(IdentityGatePermission.identity_id.in_(id_uuids))
                        .order_by(IdentityGatePermission.gate_id.asc())
                    )
                )
                .scalars()
                .all()
            )
            for perm in perm_rows:
                perms_by_identity[perm.identity_id].append(
                    GatePermissionInput(
                        gate_id=perm.gate_id,
                        window_code=perm.window_code,
                        is_allowed=perm.is_allowed,
                    )
                )

        # Hydrate owner summaries for vehicle page
        owners_by_id: dict[UUID, IdentityProfile] = {}
        if veh_rows:
            owner_ids = list({veh.owner_identity_id for veh in veh_rows})
            owner_rows = (
                (
                    await session.execute(
                        select(IdentityProfile).where(IdentityProfile.id.in_(owner_ids))
                    )
                )
                .scalars()
                .all()
            )
            owners_by_id = {owner.id: owner for owner in owner_rows}

        devices_out = [
            DeviceResponse(
                id=d.id,
                serial_number=d.serial_number,
                mac_address=d.mac_address,
                display_name=d.display_name,
                gate_id=d.gate_id,
                lane_type=d.lane_type,
                operational_mode=d.operational_mode,
                dock_state=d.dock_state,
                duplicate_cooldown_sec=d.duplicate_cooldown_sec,
                last_known_ip=d.last_known_ip,
                last_seen_at=_ensure_utc_opt(d.last_seen_at),
                attlog_stamp=d.attlog_stamp,
                operlog_stamp=d.operlog_stamp,
                is_enabled=d.is_enabled,
                created_at=_ensure_utc(d.created_at),
                updated_at=_ensure_utc(d.updated_at),
            )
            for d in dev_rows
        ]
        identities_out = [
            IdentityEdgeCacheItem(
                id=person.id,
                device_pin=person.device_pin,
                display_pass_code=person.display_pass_code,
                full_name=person.full_name,
                rank_or_title=person.rank_or_title,
                category=person.category,
                unit_or_org=person.unit_or_org,
                residency_type=person.residency_type,
                status=person.status,
                pv_status=person.pv_status,
                valid_from=person.valid_from,
                valid_until=person.valid_until,
                presence_state=person.presence_state,
                last_accepted_punch_at=_ensure_utc_opt(person.last_accepted_punch_at),
                last_gate_id=person.last_gate_id,
                gate_permissions=perms_by_identity.get(person.id, []),
                custom_metadata=scrub_value(dict(person.custom_metadata or {})),
                created_approver_stamp=scrub_value(dict(person.created_approver_stamp or {})),
                updated_at=_ensure_utc(person.updated_at),
            )
            for person in id_rows
        ]
        vehicles_out = [
            VehicleEdgeCacheItem(
                id=veh.id,
                vehicle_pass_code=veh.vehicle_pass_code,
                plate_number_normalized=veh.plate_number_normalized,
                plate_format=veh.plate_format,
                owner_identity_id=veh.owner_identity_id,
                owner_summary=(
                    _format_owner_summary(owners_by_id[veh.owner_identity_id])
                    if veh.owner_identity_id in owners_by_id
                    else None
                ),
                owner_status=(
                    owners_by_id[veh.owner_identity_id].status
                    if veh.owner_identity_id in owners_by_id
                    else None
                ),
                owner_valid_until=(
                    owners_by_id[veh.owner_identity_id].valid_until
                    if veh.owner_identity_id in owners_by_id
                    else None
                ),
                owner_category=(
                    owners_by_id[veh.owner_identity_id].category
                    if veh.owner_identity_id in owners_by_id
                    else None
                ),
                owner_residency_type=(
                    owners_by_id[veh.owner_identity_id].residency_type
                    if veh.owner_identity_id in owners_by_id
                    else None
                ),
                owner_pv_status=(
                    owners_by_id[veh.owner_identity_id].pv_status
                    if veh.owner_identity_id in owners_by_id
                    else None
                ),
                owner_custom_metadata=(
                    scrub_value(dict(owners_by_id[veh.owner_identity_id].custom_metadata or {}))
                    if veh.owner_identity_id in owners_by_id
                    else {}
                ),
                vehicle_category=veh.vehicle_category,
                make_model=veh.make_model,
                color=veh.color,
                station_permit_no=veh.station_permit_no,
                rfid_tag_uid=veh.rfid_tag_uid,
                rc_number=veh.rc_number,
                rc_expiry=veh.rc_expiry,
                dl_number=veh.dl_number,
                dl_holder_name=veh.dl_holder_name,
                dl_expiry=veh.dl_expiry,
                insurance_policy_no=veh.insurance_policy_no,
                insurance_provider=veh.insurance_provider,
                insurance_expiry=veh.insurance_expiry,
                puc_number=veh.puc_number,
                puc_expiry=veh.puc_expiry,
                permit_valid_from=veh.permit_valid_from,
                permit_valid_until=veh.permit_valid_until,
                exempt_documents=list(veh.exempt_documents or []),
                status=veh.status,
                status_reason=veh.status_reason,
                is_blacklisted=veh.is_blacklisted,
                presence_state=veh.presence_state,
                last_accepted_scan_at=_ensure_utc_opt(veh.last_accepted_scan_at),
                last_gate_id=veh.last_gate_id,
                updated_at=_ensure_utc(veh.updated_at),
            )
            for veh in veh_rows
        ]
        visitors_out = [
            VisitorPassEdgeCacheItem(
                id=vp.id,
                pass_number=vp.pass_number,
                visitor_full_name=vp.visitor_full_name,
                assigned_zone=vp.assigned_zone,
                granular_subzones=list(vp.granular_subzones or []),
                host_identity_id=vp.host_identity_id,
                host_quarter_or_unit=vp.host_quarter_or_unit,
                escort_identity_id=vp.escort_identity_id,
                rfid_card_number=vp.rfid_card_number,
                purpose_of_visit=vp.purpose_of_visit,
                checked_in_gate_id=vp.checked_in_gate_id,
                valid_from=_ensure_utc(vp.valid_from),
                valid_until=_ensure_utc(vp.valid_until),
                checked_out_at=_ensure_utc_opt(vp.checked_out_at),
                checked_out_gate_id=vp.checked_out_gate_id,
                status=vp.status,
                updated_at=_ensure_utc(vp.updated_at),
            )
            for vp in vp_rows
        ]
        rfid_out = [
            RfidCardResponse(
                card_number=card.card_number,
                card_label=card.card_label,
                hardware_rfid_uid=card.hardware_rfid_uid,
                color_batch=card.color_batch,
                allowed_zone=card.allowed_zone,
                status=card.status,
                current_visitor_pass_id=card.current_visitor_pass_id,
                updated_at=_ensure_utc(card.updated_at),
            )
            for card in rfid_rows
        ]
        shortcut_rows = (
            (
                await session.execute(
                    select(NavigationShortcut)
                    .where(NavigationShortcut.is_active.is_(True))
                    .order_by(NavigationShortcut.slug.asc())
                )
            )
            .scalars()
            .all()
        )
        shortcuts_out = [NavigationShortcutResponse.model_validate(s) for s in shortcut_rows]

        next_candidates = [
            ts for ts in (dev_next_ts, id_next_ts, veh_next_ts, vp_next_ts, rfid_next_ts) if ts
        ]
        has_more = bool(next_candidates)
        next_since_utc = min(next_candidates) if next_candidates else None
        next_cursor = (
            _encode_cursor(
                {
                    "devices": dev_next,
                    "identities": id_next,
                    "vehicles": veh_next,
                    "visitors": vp_next,
                    "rfid": rfid_next,
                }
            )
            if has_more
            else None
        )

        return EdgeDeltaSnapshotResponse(
            server_watermark_utc=server_watermark_utc,
            active_policy_bundle=bundle,
            devices=devices_out,
            identities=identities_out,
            vehicles=vehicles_out,
            visitor_passes=visitors_out,
            rfid_cards=rfid_out,
            shortcuts=shortcuts_out,
            next_since_utc=next_since_utc,
            next_cursor=next_cursor,
            has_more=has_more,
        )

    async def _resolve_alerts(
        self,
        session: AsyncSession,
        *,
        subject_kind: ManualCheckoutSubjectKind,
        subject_id: UUID,
        resolved_by: str,
        resolved_at: datetime,
        note: str,
    ) -> None:
        await session.execute(
            update(SecurityWatchdogAlert)
            .where(
                SecurityWatchdogAlert.subject_kind == subject_kind,
                SecurityWatchdogAlert.subject_id == subject_id,
                SecurityWatchdogAlert.status.in_([AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED]),
            )
            .values(
                status=AlertStatus.RESOLVED,
                resolved_by_service_no=resolved_by,
                resolved_at=resolved_at,
                resolution_note=note[:240],
            )
        )

    async def _reconcile_adms_punch(
        self,
        session: AsyncSession,
        *,
        event: EdgeOutboxEventItem,
        payload: OfflineAdmsPunchPayload,
        now_utc: datetime,
    ) -> str:
        identity: IdentityProfile | None = None
        if payload.identity_id is not None:
            identity = (
                await session.execute(
                    select(IdentityProfile)
                    .where(IdentityProfile.id == payload.identity_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
        if identity is None:
            identity = (
                await session.execute(
                    select(IdentityProfile)
                    .where(IdentityProfile.device_pin == payload.device_pin)
                    .limit(1)
                )
            ).scalar_one_or_none()

        lineage: ApprovalLineageSummary | None = None
        if identity is not None and identity.created_approver_stamp:
            created_stamp = ApproverStampRecord.model_validate(identity.created_approver_stamp)
            renewal_stamp = (
                ApproverStampRecord.model_validate(identity.last_renewal_approver_stamp)
                if identity.last_renewal_approver_stamp is not None
                else None
            )
            lineage = ApprovalLineageSummary(
                created_approval=created_stamp,
                last_renewal_approval=renewal_stamp,
            )

        scrubbed_dict = scrub_sensitive_identifiers(
            None,
            "edge_reconcile_adms",
            {"raw_attlog_line": payload.raw_attlog_line},
        )
        scrubbed_line = str(scrubbed_dict.get("raw_attlog_line", ""))

        await self._tx_logger.record_gate_transaction(
            session,
            event_time=event.occurred_at,
            device_serial=payload.device_serial,
            device_display_name=payload.device_display_name,
            gate_id=event.gate_id,
            device_pin=payload.device_pin,
            verify_method=payload.verify_method,
            decision=payload.decision,
            resulting_presence=payload.resulting_presence,
            identity_id=identity.id if identity is not None else payload.identity_id,
            service_no_snapshot=identity.display_pass_code if identity is not None else None,
            full_name_snapshot=identity.full_name if identity is not None else None,
            category_snapshot=identity.category.value if identity is not None else None,
            approver_lineage=lineage,
            raw_payload=scrubbed_line,
        )

        if (
            identity is not None
            and payload.decision in {PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT}
            and payload.resulting_presence is not None
        ):
            last_punch = _ensure_utc_opt(identity.last_accepted_punch_at)
            if last_punch is None or event.occurred_at >= last_punch:
                identity.presence_state = payload.resulting_presence
                identity.last_accepted_punch_at = event.occurred_at
                identity.last_gate_id = event.gate_id
                identity.last_device_serial = payload.device_serial
                identity.updated_at = now_utc
            if payload.decision is PunchDecision.ACCEPTED_OUT:
                await self._resolve_alerts(
                    session,
                    subject_kind=ManualCheckoutSubjectKind.IDENTITY,
                    subject_id=identity.id,
                    resolved_by="EDGE_RECONCILE_EXIT",
                    resolved_at=event.occurred_at,
                    note="AUTO_RESOLVED_ON_EDGE_RECONCILE_EXIT",
                )
            await session.flush()

        return f"ADMS:{payload.decision.value}:PIN={payload.device_pin}"

    async def _reconcile_vehicle_anpr(
        self,
        session: AsyncSession,
        *,
        event: EdgeOutboxEventItem,
        payload: OfflineVehicleAnprPayload,
        now_utc: datetime,
    ) -> str:
        vehicle: VehicleRecord | None = None
        if payload.vehicle_id is not None:
            vehicle = (
                await session.execute(
                    select(VehicleRecord).where(VehicleRecord.id == payload.vehicle_id).limit(1)
                )
            ).scalar_one_or_none()
        if vehicle is None:
            vehicle = (
                await session.execute(
                    select(VehicleRecord)
                    .where(VehicleRecord.plate_number_normalized == payload.plate_number_normalized)
                    .limit(1)
                )
            ).scalar_one_or_none()

        gate_log = VehicleGateLog(
            scanned_at=event.occurred_at,
            gate_id=event.gate_id,
            lane_type=payload.lane_type,
            camera_id=payload.camera_id,
            source_mode=payload.source_mode,
            plate_number_normalized=payload.plate_number_normalized,
            raw_ocr_text=payload.raw_plate_text[:64],
            ocr_confidence=payload.ocr_confidence,
            vehicle_id=vehicle.id if vehicle is not None else payload.vehicle_id,
            owner_identity_id=(
                vehicle.owner_identity_id if vehicle is not None else payload.owner_identity_id
            ),
            alert_tier=payload.alert_tier,
            primary_reason=payload.primary_reason,
            movement_decision=payload.movement_decision,
            resulting_presence=payload.resulting_presence,
            led_banner_snapshot=scrub_value(payload.led_banner_snapshot.model_dump(mode="json")),
        )
        session.add(gate_log)

        if (
            vehicle is not None
            and payload.movement_decision in {PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT}
            and payload.resulting_presence is not None
        ):
            last_scan = _ensure_utc_opt(vehicle.last_accepted_scan_at)
            if last_scan is None or event.occurred_at >= last_scan:
                vehicle.presence_state = payload.resulting_presence
                vehicle.last_accepted_scan_at = event.occurred_at
                vehicle.last_gate_id = event.gate_id
                vehicle.updated_at = now_utc
            if (
                payload.movement_decision is PunchDecision.ACCEPTED_OUT
                and payload.resulting_presence is PresenceState.OUTSIDE
            ):
                await self._resolve_alerts(
                    session,
                    subject_kind=ManualCheckoutSubjectKind.VEHICLE,
                    subject_id=vehicle.id,
                    resolved_by="EDGE_RECONCILE_ANPR_EXIT",
                    resolved_at=event.occurred_at,
                    note="AUTO_RESOLVED_ON_EDGE_ANPR_EXIT",
                )
        await session.flush()
        return f"ANPR:{payload.plate_number_normalized}:{payload.movement_decision.value}"

    async def _reconcile_visitor_checkout(
        self,
        session: AsyncSession,
        *,
        node: WorkstationNode,
        event: EdgeOutboxEventItem,
        payload: OfflineVisitorCheckoutPayload,
        now_utc: datetime,
    ) -> str:
        visitor_pass = (
            await session.execute(
                select(VisitorPass).where(VisitorPass.id == payload.visitor_pass_id).limit(1)
            )
        ).scalar_one_or_none()
        if visitor_pass is None:
            return f"VISITOR_NOT_FOUND:{payload.visitor_pass_id}"

        if visitor_pass.status in {
            VisitorPassStatus.CHECKED_IN_ACTIVE,
            VisitorPassStatus.OVERSTAY_ALERT,
        }:
            before_status = visitor_pass.status.value
            visitor_pass.status = VisitorPassStatus.CHECKED_OUT_CLOSED
            visitor_pass.checked_out_at = event.occurred_at
            visitor_pass.checked_out_gate_id = event.gate_id
            visitor_pass.updated_at = now_utc

            if visitor_pass.rfid_card_number is not None:
                await session.execute(
                    update(RfidCardInventory)
                    .where(
                        RfidCardInventory.card_number == visitor_pass.rfid_card_number,
                        RfidCardInventory.status == RfidCardStatus.ISSUED,
                        RfidCardInventory.current_visitor_pass_id == visitor_pass.id,
                    )
                    .values(
                        status=RfidCardStatus.AVAILABLE,
                        current_visitor_pass_id=None,
                        updated_at=now_utc,
                    )
                )

            await self._tx_logger.record_gate_transaction(
                session,
                event_time=event.occurred_at,
                device_serial=payload.device_serial or node.workstation_code,
                device_display_name=f"Edge Island Checkout ({event.gate_id})",
                gate_id=event.gate_id,
                device_pin=visitor_pass.rfid_card_number or 0,
                verify_method=(
                    VerificationMethod.RFID_CARD
                    if visitor_pass.rfid_card_number is not None
                    else VerificationMethod.SENTRY_OVERRIDE_BIO
                ),
                decision=PunchDecision.ACCEPTED_OUT,
                resulting_presence=PresenceState.OUTSIDE,
                identity_id=None,
                service_no_snapshot=visitor_pass.pass_number,
                full_name_snapshot=visitor_pass.visitor_full_name,
                category_snapshot=f"VISITOR_{visitor_pass.assigned_zone.value}",
            )
            await self._resolve_alerts(
                session,
                subject_kind=ManualCheckoutSubjectKind.VISITOR_PASS,
                subject_id=visitor_pass.id,
                resolved_by=payload.actor_service_no,
                resolved_at=event.occurred_at,
                note="VISITOR_CHECKOUT_RECONCILED_FROM_EDGE",
            )
            await self._audit_service.record_event(
                session,
                actor_id=node.id,
                actor_service_no=payload.actor_service_no,
                actor_role="EDGE_NODE",
                action_type="VISITOR_PASS_CHECKED_OUT",
                target_type="visitor_passes",
                target_id=visitor_pass.pass_number,
                before_state={"status": before_status},
                after_state={
                    "status": visitor_pass.status.value,
                    "checked_out_gate_id": event.gate_id,
                    "rfid_card_released": visitor_pass.rfid_card_number,
                    "notes": payload.notes,
                    "reconciled_from_node": node.workstation_code,
                },
                recorded_at=now_utc,
            )
            await session.flush()
            return f"VISITOR_CHECKED_OUT:{visitor_pass.pass_number}"
        return f"VISITOR_ALREADY_{visitor_pass.status.value}:{visitor_pass.pass_number}"

    async def _reconcile_ba_check(
        self,
        session: AsyncSession,
        *,
        node: WorkstationNode,
        event: EdgeOutboxEventItem,
        payload: OfflineBaCheckPayload,
        now_utc: datetime,
    ) -> str:
        auto_suspend = payload.bac_mg_per_100ml > 0.0 or payload.result in {
            BreathalyzerResult.FAIL_POSITIVE_BAC,
            BreathalyzerResult.REFUSED_TEST,
        }
        identity: IdentityProfile | None = None
        visitor_pass: VisitorPass | None = None
        subject_code = "UNKNOWN"
        target_type = "identities"
        before_state: dict[str, Any] = {}
        subject_new_status: str | None = None
        subject_status_reason: str | None = None

        if payload.subject_identity_id is not None:
            identity = (
                await session.execute(
                    select(IdentityProfile)
                    .where(IdentityProfile.id == payload.subject_identity_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if identity is not None:
                subject_code = identity.display_pass_code
                before_state = {
                    "subject_code": identity.display_pass_code,
                    "status": identity.status.value,
                    "status_reason": identity.status_reason,
                }
                if auto_suspend and identity.status is IdentityStatus.ACTIVE:
                    identity.status = IdentityStatus.SUSPENDED
                    identity.status_reason = StatusTransitionReason.FAILED_BA_CHECK.value
                    identity.status_changed_at = event.occurred_at.astimezone(_IST_TZ)
                    identity.updated_at = now_utc
                    await cascade_owner_vehicles_in_session(
                        session,
                        owner_identity_id=identity.id,
                        owner_display_pass_code=identity.display_pass_code,
                        new_owner_status=IdentityStatus.SUSPENDED,
                        now_utc=now_utc,
                    )
                    await session.flush()
                    await self._adms_orchestrator.sync_identity_to_authorized_devices(
                        session,
                        identity.id,
                    )
                subject_new_status = identity.status.value
                subject_status_reason = identity.status_reason
        elif payload.subject_visitor_pass_id is not None:
            target_type = "visitor_passes"
            visitor_pass = (
                await session.execute(
                    select(VisitorPass)
                    .where(VisitorPass.id == payload.subject_visitor_pass_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if visitor_pass is not None:
                subject_code = visitor_pass.pass_number
                before_state = {
                    "subject_code": visitor_pass.pass_number,
                    "status": visitor_pass.status.value,
                    "rfid_card_number": visitor_pass.rfid_card_number,
                }
                if auto_suspend and visitor_pass.status in {
                    VisitorPassStatus.CHECKED_IN_ACTIVE,
                    VisitorPassStatus.OVERSTAY_ALERT,
                }:
                    visitor_pass.status = VisitorPassStatus.REVOKED
                    visitor_pass.updated_at = now_utc
                    if visitor_pass.rfid_card_number is not None:
                        await session.execute(
                            update(RfidCardInventory)
                            .where(
                                RfidCardInventory.card_number == visitor_pass.rfid_card_number,
                                RfidCardInventory.status == RfidCardStatus.ISSUED,
                                RfidCardInventory.current_visitor_pass_id == visitor_pass.id,
                            )
                            .values(
                                status=RfidCardStatus.AVAILABLE,
                                current_visitor_pass_id=None,
                                updated_at=now_utc,
                            )
                        )
                subject_new_status = visitor_pass.status.value
                subject_status_reason = (
                    StatusTransitionReason.FAILED_BA_CHECK.value if auto_suspend else None
                )

        check = BreathalyzerCheck(
            checked_at=event.occurred_at,
            gate_id=event.gate_id,
            device_serial=payload.device_serial,
            analyzer_serial_no=payload.analyzer_serial_no,
            subject_identity_id=payload.subject_identity_id,
            subject_visitor_pass_id=payload.subject_visitor_pass_id,
            bac_mg_per_100ml=payload.bac_mg_per_100ml,
            result=payload.result,
            auto_suspended_access=auto_suspend,
            conducted_by_service_no=payload.conducted_by_service_no,
            notes=payload.notes,
        )
        session.add(check)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=node.id,
            actor_service_no=payload.conducted_by_service_no,
            actor_role="EDGE_NODE",
            action_type=(
                "BREATHALYZER_FAILED_AUTO_SUSPEND" if auto_suspend else "BREATHALYZER_PASS_RECORDED"
            ),
            target_type=target_type,
            target_id=subject_code,
            before_state=before_state,
            after_state={
                "check_id": str(check.id),
                "gate_id": check.gate_id,
                "analyzer_serial_no": check.analyzer_serial_no,
                "bac_mg_per_100ml": check.bac_mg_per_100ml,
                "result": check.result.value,
                "auto_suspended_access": check.auto_suspended_access,
                "subject_new_status": subject_new_status,
                "subject_status_reason": subject_status_reason,
                "reconciled_from_node": node.workstation_code,
            },
            recorded_at=now_utc,
        )
        await session.flush()
        return f"BA:{subject_code}:{payload.result.value}"

    async def _reconcile_manual_checkout(
        self,
        session: AsyncSession,
        *,
        node: WorkstationNode,
        event: EdgeOutboxEventItem,
        payload: OfflineManualCheckoutPayload,
        now_utc: datetime,
    ) -> str:
        device_serial = payload.device_serial or node.workstation_code
        if payload.subject_kind is ManualCheckoutSubjectKind.IDENTITY:
            identity = (
                await session.execute(
                    select(IdentityProfile).where(IdentityProfile.id == payload.subject_id).limit(1)
                )
            ).scalar_one_or_none()
            if identity is None:
                return f"MANUAL_CHECKOUT_NOT_FOUND:{payload.subject_id}"
            last_punch = _ensure_utc_opt(identity.last_accepted_punch_at)
            if identity.presence_state is PresenceState.INSIDE and (
                last_punch is None or event.occurred_at >= last_punch
            ):
                identity.presence_state = PresenceState.OUTSIDE
                identity.last_accepted_punch_at = event.occurred_at
                identity.last_gate_id = event.gate_id
                identity.last_device_serial = device_serial
                identity.updated_at = now_utc
                await self._tx_logger.record_gate_transaction(
                    session,
                    event_time=event.occurred_at,
                    device_serial=device_serial,
                    device_display_name=f"Edge Manual Checkout ({event.gate_id})",
                    gate_id=event.gate_id,
                    device_pin=identity.device_pin or 0,
                    verify_method=VerificationMethod.SENTRY_OVERRIDE_BIO,
                    decision=PunchDecision.ACCEPTED_OUT,
                    resulting_presence=PresenceState.OUTSIDE,
                    identity_id=identity.id,
                    service_no_snapshot=identity.display_pass_code,
                    full_name_snapshot=identity.full_name,
                    category_snapshot=identity.category.value,
                    raw_payload={
                        "manual_checkout_by": payload.actor_service_no,
                        "reason_note": payload.reason_note,
                    },
                )
                await self._resolve_alerts(
                    session,
                    subject_kind=ManualCheckoutSubjectKind.IDENTITY,
                    subject_id=identity.id,
                    resolved_by=payload.actor_service_no,
                    resolved_at=event.occurred_at,
                    note=f"EDGE_MANUAL_CHECKOUT: {payload.reason_note}",
                )
                await self._audit_service.record_event(
                    session,
                    actor_id=node.id,
                    actor_service_no=payload.actor_service_no,
                    actor_role="EDGE_NODE",
                    action_type="MANUAL_WORKSTATION_CHECKOUT",
                    target_type="identities",
                    target_id=identity.display_pass_code,
                    before_state={"presence_state": PresenceState.INSIDE.value},
                    after_state={
                        "presence_state": PresenceState.OUTSIDE.value,
                        "gate_id": event.gate_id,
                        "reason_note": payload.reason_note,
                        "reconciled_from_node": node.workstation_code,
                    },
                    recorded_at=now_utc,
                )
                await session.flush()
                return f"MANUAL_OUT_IDENTITY:{identity.display_pass_code}"
            return f"MANUAL_SKIPPED_IDENTITY:{identity.display_pass_code}"

        if payload.subject_kind is ManualCheckoutSubjectKind.VISITOR_PASS:
            return await self._reconcile_visitor_checkout(
                session,
                node=node,
                event=event,
                payload=OfflineVisitorCheckoutPayload(
                    visitor_pass_id=payload.subject_id,
                    device_serial=device_serial,
                    actor_service_no=payload.actor_service_no,
                    notes=payload.reason_note,
                ),
                now_utc=now_utc,
            )

        vehicle = (
            await session.execute(
                select(VehicleRecord).where(VehicleRecord.id == payload.subject_id).limit(1)
            )
        ).scalar_one_or_none()
        if vehicle is None:
            return f"MANUAL_CHECKOUT_VEHICLE_NOT_FOUND:{payload.subject_id}"
        last_scan = _ensure_utc_opt(vehicle.last_accepted_scan_at)
        if vehicle.presence_state is PresenceState.INSIDE and (
            last_scan is None or event.occurred_at >= last_scan
        ):
            vehicle.presence_state = PresenceState.OUTSIDE
            vehicle.last_accepted_scan_at = event.occurred_at
            vehicle.last_gate_id = event.gate_id
            vehicle.updated_at = now_utc
            session.add(
                VehicleGateLog(
                    scanned_at=event.occurred_at,
                    gate_id=event.gate_id,
                    lane_type=_lane_for_vehicle_category(vehicle.vehicle_category),
                    camera_id=device_serial,
                    source_mode="SENTRY_MANUAL",
                    plate_number_normalized=vehicle.plate_number_normalized,
                    raw_ocr_text=vehicle.plate_number_normalized,
                    ocr_confidence=1.0,
                    vehicle_id=vehicle.id,
                    owner_identity_id=vehicle.owner_identity_id,
                    alert_tier="GREEN",
                    primary_reason="EDGE_MANUAL_CHECKOUT",
                    movement_decision=PunchDecision.ACCEPTED_OUT,
                    resulting_presence=PresenceState.OUTSIDE,
                    led_banner_snapshot={
                        "gate_id": event.gate_id,
                        "plate_display": vehicle.plate_number_normalized,
                        "movement_decision": PunchDecision.ACCEPTED_OUT.value,
                    },
                )
            )
            await self._resolve_alerts(
                session,
                subject_kind=ManualCheckoutSubjectKind.VEHICLE,
                subject_id=vehicle.id,
                resolved_by=payload.actor_service_no,
                resolved_at=event.occurred_at,
                note=f"EDGE_MANUAL_CHECKOUT: {payload.reason_note}",
            )
            await self._audit_service.record_event(
                session,
                actor_id=node.id,
                actor_service_no=payload.actor_service_no,
                actor_role="EDGE_NODE",
                action_type="MANUAL_WORKSTATION_CHECKOUT",
                target_type="vehicles",
                target_id=vehicle.vehicle_pass_code,
                before_state={"presence_state": PresenceState.INSIDE.value},
                after_state={
                    "presence_state": PresenceState.OUTSIDE.value,
                    "gate_id": event.gate_id,
                    "reason_note": payload.reason_note,
                    "reconciled_from_node": node.workstation_code,
                },
                recorded_at=now_utc,
            )
            await session.flush()
            return f"MANUAL_OUT_VEHICLE:{vehicle.plate_number_normalized}"
        return f"MANUAL_SKIPPED_VEHICLE:{vehicle.plate_number_normalized}"

    async def reconcile_batch(
        self,
        session: AsyncSession,
        *,
        principal: WorkstationNodePrincipal,
        payload: EdgeReconcileBatchRequest,
    ) -> EdgeReconcileBatchResponse:
        """Idempotently reconcile chronologically ordered offline workstation outbox events."""
        node = await self._require_enabled_node(session, principal)
        now_utc = datetime.now(UTC)

        event_ids = [ev.outbox_event_id for ev in payload.events]
        existing_ids = set(
            (
                await session.execute(
                    select(EdgeReconciledEvent.outbox_event_id).where(
                        EdgeReconciledEvent.outbox_event_id.in_(event_ids)
                    )
                )
            )
            .scalars()
            .all()
        )
        seen_in_batch: set[UUID] = set()
        acked_outbox_ids: list[UUID] = []
        applied_count = 0
        duplicate_skipped_count = 0

        for ev in payload.events:
            acked_outbox_ids.append(ev.outbox_event_id)
            if ev.outbox_event_id in existing_ids or ev.outbox_event_id in seen_in_batch:
                duplicate_skipped_count += 1
                continue
            seen_in_batch.add(ev.outbox_event_id)

            if ev.event_kind is EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH and isinstance(
                ev.payload, OfflineAdmsPunchPayload
            ):
                summary = await self._reconcile_adms_punch(
                    session,
                    event=ev,
                    payload=ev.payload,
                    now_utc=now_utc,
                )
            elif ev.event_kind is EdgeOutboxEventKind.OFFLINE_VEHICLE_ANPR and isinstance(
                ev.payload, OfflineVehicleAnprPayload
            ):
                summary = await self._reconcile_vehicle_anpr(
                    session,
                    event=ev,
                    payload=ev.payload,
                    now_utc=now_utc,
                )
            elif ev.event_kind is EdgeOutboxEventKind.OFFLINE_VISITOR_CHECKOUT and isinstance(
                ev.payload, OfflineVisitorCheckoutPayload
            ):
                summary = await self._reconcile_visitor_checkout(
                    session,
                    node=node,
                    event=ev,
                    payload=ev.payload,
                    now_utc=now_utc,
                )
            elif ev.event_kind is EdgeOutboxEventKind.OFFLINE_BA_CHECK and isinstance(
                ev.payload, OfflineBaCheckPayload
            ):
                summary = await self._reconcile_ba_check(
                    session,
                    node=node,
                    event=ev,
                    payload=ev.payload,
                    now_utc=now_utc,
                )
            elif ev.event_kind is EdgeOutboxEventKind.OFFLINE_MANUAL_CHECKOUT and isinstance(
                ev.payload, OfflineManualCheckoutPayload
            ):
                summary = await self._reconcile_manual_checkout(
                    session,
                    node=node,
                    event=ev,
                    payload=ev.payload,
                    now_utc=now_utc,
                )
            else:  # pragma: no cover - schema guarded by EdgeOutboxEventItem
                raise EdgeSyncValidationError(f"Unsupported outbox event kind: {ev.event_kind}")

            session.add(
                EdgeReconciledEvent(
                    outbox_event_id=ev.outbox_event_id,
                    node_id=node.id,
                    workstation_code=node.workstation_code,
                    event_kind=ev.event_kind,
                    gate_id=ev.gate_id,
                    occurred_at=ev.occurred_at,
                    reconciled_at=now_utc,
                    result_summary=summary[:160],
                )
            )
            applied_count += 1

        node.outbox_pending_count = max(0, node.outbox_pending_count - applied_count)
        node.updated_at = now_utc

        await self._audit_service.record_event(
            session,
            actor_id=node.id,
            actor_service_no=principal.workstation_code,
            actor_role="EDGE_NODE",
            action_type="EDGE_OUTBOX_BATCH_RECONCILED",
            target_type="workstation_nodes",
            target_id=principal.workstation_code,
            after_state={
                "node_id": str(node.id),
                "received_count": len(payload.events),
                "applied_count": applied_count,
                "duplicate_skipped_count": duplicate_skipped_count,
                "acked_outbox_ids": [str(uid) for uid in acked_outbox_ids],
            },
            recorded_at=now_utc,
        )
        await session.commit()

        return EdgeReconcileBatchResponse(
            acked_outbox_ids=acked_outbox_ids,
            applied_count=applied_count,
            duplicate_skipped_count=duplicate_skipped_count,
        )

    async def list_recent_frt_punches(
        self,
        session: AsyncSession,
        *,
        limit: int = 10,
        offset: int = 0,
        gate_id: str | None = None,
        entry_only: bool = False,
        punch_direction: str | None = None,
        device_serials: list[str] | None = None,
    ) -> RecentFrtPunchesResponse:
        """Return newest real FRT gate punches enriched with IdentityProfile metadata."""
        now_utc = datetime.now(UTC)
        cleaned_gate = gate_id.strip().upper() if gate_id and gate_id.strip() else None
        normalized_gate = None if cleaned_gate in {None, "ALL"} else cleaned_gate
        normalized_serials = [
            s.strip() for s in (device_serials or []) if s.strip() and s.strip().upper() != "ALL"
        ]
        raw_dir = (punch_direction or ("IN" if entry_only else "BOTH")).strip().upper()
        effective_dir: Literal["IN", "OUT", "BOTH"] = (
            raw_dir if raw_dir in {"IN", "OUT", "BOTH"} else "BOTH"  # type: ignore[assignment]
        )

        scan_limit = max((offset + limit) * 8, 400)
        stmt = (
            select(GateTransaction)
            .where(GateTransaction.identity_id.is_not(None))
            .order_by(GateTransaction.event_time.desc())
            .limit(scan_limit)
        )
        if normalized_gate is not None:
            stmt = stmt.where(GateTransaction.gate_id == normalized_gate)
        if normalized_serials:
            stmt = stmt.where(GateTransaction.device_serial.in_(normalized_serials))
        if effective_dir == "IN":
            stmt = stmt.where(
                GateTransaction.decision.in_(
                    [PunchDecision.ACCEPTED_IN, PunchDecision.DUPLICATE_IGNORED]
                )
            )
        elif effective_dir == "OUT":
            stmt = stmt.where(
                GateTransaction.decision.in_(
                    [PunchDecision.ACCEPTED_OUT, PunchDecision.DUPLICATE_IGNORED]
                )
            )
        else:
            stmt = stmt.where(
                GateTransaction.decision.in_(
                    [
                        PunchDecision.ACCEPTED_IN,
                        PunchDecision.ACCEPTED_OUT,
                        PunchDecision.DUPLICATE_IGNORED,
                    ]
                )
            )
        tx_rows = (await session.execute(stmt)).scalars().all()

        identity_ids = {row.identity_id for row in tx_rows if row.identity_id is not None}
        identities_by_id: dict[UUID, IdentityProfile] = {}
        if identity_ids:
            id_rows = (
                (
                    await session.execute(
                        select(IdentityProfile).where(IdentityProfile.id.in_(identity_ids))
                    )
                )
                .scalars()
                .all()
            )
            identities_by_id = {person.id: person for person in id_rows}

        seen_identities: set[UUID] = set()
        deduped_items: list[RecentFrtPunchItem] = []
        for tx in tx_rows:
            if tx.identity_id is None or tx.identity_id in seen_identities:
                continue
            if (
                effective_dir == "IN"
                and tx.decision == PunchDecision.DUPLICATE_IGNORED
                and tx.resulting_presence == PresenceState.OUTSIDE
            ):
                continue
            if (
                effective_dir == "OUT"
                and tx.decision == PunchDecision.DUPLICATE_IGNORED
                and tx.resulting_presence != PresenceState.OUTSIDE
            ):
                continue
            seen_identities.add(tx.identity_id)
            person = identities_by_id.get(tx.identity_id)
            pass_code = (
                person.display_pass_code
                if person is not None
                else (tx.service_no_snapshot or f"PIN-{tx.device_pin}")
            )
            full_name = (
                person.full_name
                if person is not None
                else (tx.full_name_snapshot or f"User #{tx.device_pin}")
            )
            device_pin = (
                person.device_pin
                if person is not None and person.device_pin is not None
                else tx.device_pin
            )
            deduped_items.append(
                RecentFrtPunchItem(
                    tx_id=tx.id,
                    event_time=_ensure_utc(tx.event_time),
                    gate_id=tx.gate_id,
                    device_serial=tx.device_serial,
                    device_display_name=tx.device_display_name,
                    device_pin=device_pin,
                    identity_id=tx.identity_id,
                    display_pass_code=pass_code,
                    full_name=full_name,
                    rank_or_title=person.rank_or_title if person is not None else None,
                    category=(
                        person.category.value if person is not None else tx.category_snapshot
                    ),
                    decision=tx.decision,
                    resulting_presence=tx.resulting_presence,
                    employee_id=str(device_pin) if device_pin > 0 else pass_code,
                )
            )

        total_count = len(deduped_items)
        page_items = deduped_items[offset : offset + limit]
        has_more = (offset + len(page_items)) < total_count
        return RecentFrtPunchesResponse(
            items=page_items,
            server_time_utc=now_utc,
            gate_id=normalized_gate or "ALL",
            punch_direction=effective_dir,
            device_serials=normalized_serials,
            limit=limit,
            offset=offset,
            total_count=total_count,
            has_more=has_more,
        )
