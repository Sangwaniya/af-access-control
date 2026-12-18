"""Server-named eSSL terminal registry and Gumti docking endpoints."""

from datetime import UTC, datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.device import DeviceRecord, HardwareSpoofAlertError, PendingAdmsDevice
from core_server.security.approver_stamp import (
    ApproverBiometricError,
    ApproverTicketManager,
    TicketReplayError,
    TicketValidationError,
)
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    get_current_principal,
    require_roles,
)
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.audit_service import AuditService
from core_server.services.network_probe import lookup_kernel_arp_mac, probe_lan_ip_mac
from shared_contracts.enums import DeviceCommandStatus, DeviceOperationalMode, SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_DEVICE_MODE,
    APPROVER_ACTION_PASS,
    ApproverStampRecord,
    DeviceApproveRequest,
    DeviceBulkCooldownRequest,
    DeviceBulkCooldownResponse,
    DeviceCreateRequest,
    DeviceDeleteResponse,
    DeviceIpProbeRequest,
    DeviceIpProbeResponse,
    DeviceResponse,
    DeviceUpdateRequest,
    PendingAdmsDeviceResponse,
)

router = APIRouter(prefix="/api/v1/devices", tags=["devices"])


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


def _get_sync_orchestrator(request: Request) -> AdmsSyncOrchestrator:
    return cast(AdmsSyncOrchestrator, request.app.state.adms_sync_orchestrator)


def _device_snapshot(device: DeviceRecord) -> dict[str, Any]:
    return {
        "serial_number": device.serial_number,
        "mac_address": device.mac_address,
        "display_name": device.display_name,
        "gate_id": device.gate_id,
        "lane_type": device.lane_type.value,
        "operational_mode": device.operational_mode.value,
        "dock_state": device.dock_state.value,
        "duplicate_cooldown_sec": device.duplicate_cooldown_sec,
        "last_known_ip": device.last_known_ip,
        "is_enabled": device.is_enabled,
    }


async def _ensure_mac_unbound(
    session: AsyncSession,
    *,
    mac_address: str | None,
    owner_serial: str,
) -> None:
    if mac_address is None:
        return
    stmt = (
        select(DeviceRecord)
        .where(
            DeviceRecord.mac_address == mac_address,
            DeviceRecord.serial_number != owner_serial,
        )
        .limit(1)
    )
    conflict = (await session.execute(stmt)).scalar_one_or_none()
    if conflict is not None:
        raise HardwareSpoofAlertError(
            f"MAC address {mac_address} is already bound to serial {conflict.serial_number}"
        )


async def _consume_device_approver_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord:
    if not ticket_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing X-Approver-Biometric-Ticket header for privileged device change",
        )
    try:
        return await approver_manager.consume_ticket_any(
            ticket_header,
            (APPROVER_ACTION_DEVICE_MODE, APPROVER_ACTION_PASS),
        )
    except TicketReplayError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (TicketValidationError, ApproverBiometricError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("", response_model=DeviceResponse, status_code=status.HTTP_201_CREATED)
async def register_device(
    payload: DeviceCreateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_sync_orchestrator)],
) -> DeviceResponse:
    """Register an eSSL terminal by serial number and/or auto-resolved IP/MAC."""
    resolved_mac = payload.mac_address
    if resolved_mac is None and payload.last_known_ip is not None:
        resolved_mac, _ = lookup_kernel_arp_mac(payload.last_known_ip)
        if resolved_mac is None and payload.serial_number is None:
            probe_res = await probe_lan_ip_mac(payload.last_known_ip)
            resolved_mac = probe_res.mac_address

    pending_match: PendingAdmsDevice | None = None
    if payload.serial_number is None:
        conds = []
        if resolved_mac is not None:
            conds.append(PendingAdmsDevice.mac_address == resolved_mac)
        if payload.last_known_ip is not None:
            conds.append(PendingAdmsDevice.last_known_ip == payload.last_known_ip)
        if conds:
            pending_match = (
                await session.execute(
                    select(PendingAdmsDevice)
                    .where(or_(*conds))
                    .order_by(PendingAdmsDevice.last_seen_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        if pending_match is not None:
            resolved_serial = pending_match.serial_number
            resolved_mac = resolved_mac or pending_match.mac_address
        elif resolved_mac is not None:
            resolved_serial = f"AUTO-MAC-{resolved_mac.replace(':', '')}"
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "Could not auto-detect Hardware Serial or MAC from IP. Wait for the FRT "
                    "to connect under Pending Approvals, or run Fetch Serial & MAC / enter MAC."
                ),
            )
    else:
        resolved_serial = payload.serial_number
        pending_match = (
            await session.execute(
                select(PendingAdmsDevice)
                .where(PendingAdmsDevice.serial_number == resolved_serial)
                .limit(1)
            )
        ).scalar_one_or_none()
        if pending_match is not None and resolved_mac is None:
            resolved_mac = pending_match.mac_address

    existing_stmt = (
        select(DeviceRecord).where(DeviceRecord.serial_number == resolved_serial).limit(1)
    )
    if (await session.execute(existing_stmt)).scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Device {resolved_serial} is already registered",
        )

    try:
        await _ensure_mac_unbound(
            session,
            mac_address=resolved_mac,
            owner_serial=resolved_serial,
        )
    except HardwareSpoofAlertError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    now_utc = datetime.now(UTC)
    device = DeviceRecord(
        serial_number=resolved_serial,
        mac_address=resolved_mac,
        display_name=payload.display_name,
        gate_id=payload.gate_id,
        lane_type=payload.lane_type,
        operational_mode=payload.operational_mode,
        dock_state=payload.dock_state,
        duplicate_cooldown_sec=payload.duplicate_cooldown_sec,
        last_known_ip=(
            payload.last_known_ip
            or (pending_match.last_known_ip if pending_match is not None else None)
        ),
        last_seen_at=(
            pending_match.last_seen_at
            if pending_match is not None
            else (now_utc if payload.last_known_ip is not None else None)
        ),
        created_at=now_utc,
        updated_at=now_utc,
    )
    session.add(device)
    await session.execute(
        delete(PendingAdmsDevice).where(PendingAdmsDevice.serial_number == resolved_serial)
    )
    await session.flush()

    if device.is_enabled and device.operational_mode is not DeviceOperationalMode.DORMANT_STANDBY:
        await orchestrator.sync_device_for_gate_or_role_change(
            session,
            device,
            previous_gate_id=None,
            previous_mode=None,
            actor=principal,
            mark_sync_barrier=True,
        )

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="DEVICE_REGISTERED",
        target_type="devices",
        target_id=device.serial_number,
        after_state=_device_snapshot(device),
    )
    await session.commit()
    return DeviceResponse.model_validate(device)


@router.get("", response_model=list[DeviceResponse])
async def list_devices(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[DeviceResponse]:
    """List all registered hardware terminals ordered by gate and serial number."""
    del principal
    stmt = select(DeviceRecord).order_by(
        DeviceRecord.gate_id.asc(),
        DeviceRecord.serial_number.asc(),
    )
    devices = (await session.execute(stmt)).scalars().all()
    return [DeviceResponse.model_validate(device) for device in devices]


@router.post("/probe-mac", response_model=DeviceIpProbeResponse)
async def probe_device_mac(
    payload: DeviceIpProbeRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DeviceIpProbeResponse:
    """Probe a LAN IPv4 address for ARP MAC and match pending/registered hardware serial."""
    del principal
    probe = await probe_lan_ip_mac(payload.ip_address)

    match_filters = [DeviceRecord.last_known_ip == probe.ip_address]
    pending_filters = [PendingAdmsDevice.last_known_ip == probe.ip_address]
    if probe.mac_address is not None:
        match_filters.append(DeviceRecord.mac_address == probe.mac_address)
        pending_filters.append(PendingAdmsDevice.mac_address == probe.mac_address)

    existing = (
        await session.execute(select(DeviceRecord).where(or_(*match_filters)).limit(1))
    ).scalar_one_or_none()
    if existing is not None:
        resolved_mac = probe.mac_address or existing.mac_address
        return DeviceIpProbeResponse(
            ip_address=probe.ip_address,
            mac_address=resolved_mac,
            reachable=probe.reachable or True,
            interface=probe.interface,
            serial_number=existing.serial_number,
            pending_approval=False,
            already_registered=True,
            detail=(
                f"Matched registered FRT {existing.serial_number} ({existing.display_name}) "
                f"at {probe.ip_address}" + (f" · MAC {resolved_mac}" if resolved_mac else "")
            ),
        )

    pending = (
        await session.execute(
            select(PendingAdmsDevice)
            .where(or_(*pending_filters))
            .order_by(PendingAdmsDevice.last_seen_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if pending is not None:
        resolved_mac = probe.mac_address or pending.mac_address
        return DeviceIpProbeResponse(
            ip_address=probe.ip_address,
            mac_address=resolved_mac,
            reachable=probe.reachable or True,
            interface=probe.interface,
            serial_number=pending.serial_number,
            pending_approval=True,
            already_registered=False,
            detail=(
                f"Auto-detected FRT serial {pending.serial_number} "
                + (f"(MAC {resolved_mac}) " if resolved_mac else "")
                + f"at {probe.ip_address} from ADMS quarantine — ready to bind!"
            ),
        )

    return probe


@router.get("/pending", response_model=list[PendingAdmsDeviceResponse])
async def list_pending_devices(
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[PendingAdmsDeviceResponse]:
    """List quarantined unapproved ADMS terminals awaiting MASTER_ADMIN approval."""
    del principal
    stmt = select(PendingAdmsDevice).order_by(PendingAdmsDevice.last_seen_at.desc())
    rows = (await session.execute(stmt)).scalars().all()
    return [PendingAdmsDeviceResponse.model_validate(row) for row in rows]


@router.post(
    "/pending/{serial_number}/approve",
    response_model=DeviceResponse,
    status_code=status.HTTP_201_CREATED,
)
async def approve_pending_device(
    serial_number: str,
    payload: DeviceApproveRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_sync_orchestrator)],
) -> DeviceResponse:
    """Approve a pending ADMS terminal, bind MAC/IP, assign role & gate, and sync users."""
    norm_serial = serial_number.strip().upper()
    pending = (
        await session.execute(
            select(PendingAdmsDevice).where(PendingAdmsDevice.serial_number == norm_serial).limit(1)
        )
    ).scalar_one_or_none()
    if pending is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pending device {norm_serial} not found",
        )
    if (
        await session.execute(
            select(DeviceRecord).where(DeviceRecord.serial_number == norm_serial).limit(1)
        )
    ).scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Device {norm_serial} is already registered",
        )

    target_ip = payload.last_known_ip or pending.last_known_ip
    resolved_mac = payload.mac_address
    if resolved_mac is None and target_ip is not None:
        resolved_mac, _ = lookup_kernel_arp_mac(target_ip)
    if resolved_mac is None:
        resolved_mac = pending.mac_address

    try:
        await _ensure_mac_unbound(
            session,
            mac_address=resolved_mac,
            owner_serial=norm_serial,
        )
    except HardwareSpoofAlertError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    now_utc = datetime.now(UTC)
    device = DeviceRecord(
        serial_number=norm_serial,
        mac_address=resolved_mac,
        display_name=payload.display_name,
        gate_id=payload.gate_id,
        lane_type=payload.lane_type,
        operational_mode=payload.operational_mode,
        dock_state=payload.dock_state,
        duplicate_cooldown_sec=payload.duplicate_cooldown_sec,
        last_known_ip=target_ip,
        last_seen_at=pending.last_seen_at or now_utc,
        created_at=now_utc,
        updated_at=now_utc,
    )
    session.add(device)
    await session.delete(pending)
    await session.flush()

    await orchestrator.sync_device_for_gate_or_role_change(
        session,
        device,
        previous_gate_id=None,
        previous_mode=None,
        actor=principal,
        mark_sync_barrier=True,
    )
    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="DEVICE_PENDING_APPROVED",
        target_type="devices",
        target_id=device.serial_number,
        after_state=_device_snapshot(device),
    )
    await session.commit()
    return DeviceResponse.model_validate(device)


@router.post("/bulk-cooldown", response_model=DeviceBulkCooldownResponse)
async def bulk_update_device_cooldown(
    payload: DeviceBulkCooldownRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_sync_orchestrator)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
) -> DeviceBulkCooldownResponse:
    """Update duplicate cooldown across active gate terminals and push ADMS options."""
    now_utc = datetime.now(UTC)
    target_modes = (
        [
            DeviceOperationalMode.BIDIRECTIONAL_GATE,
            DeviceOperationalMode.DEDICATED_ENTRY,
            DeviceOperationalMode.DEDICATED_EXIT,
            DeviceOperationalMode.HANDHELD_ROAMING,
        ]
        if payload.only_gate_terminals
        else [
            DeviceOperationalMode.BIDIRECTIONAL_GATE,
            DeviceOperationalMode.DEDICATED_ENTRY,
            DeviceOperationalMode.DEDICATED_EXIT,
            DeviceOperationalMode.HANDHELD_ROAMING,
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        ]
    )
    stmt = (
        select(DeviceRecord)
        .where(
            DeviceRecord.is_enabled.is_(True),
            DeviceRecord.operational_mode.in_(target_modes),
        )
        .order_by(DeviceRecord.serial_number.asc())
    )
    devices = (await session.execute(stmt)).scalars().all()
    queued_cmds = 0
    serials: list[str] = []
    for dev in devices:
        dev.duplicate_cooldown_sec = payload.duplicate_cooldown_sec
        dev.updated_at = now_utc
        serials.append(dev.serial_number)
        queued_cmds += await orchestrator.enqueue_duplicate_interval_options(
            session,
            dev,
            now_utc=now_utc,
        )
    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="DEVICES_BULK_COOLDOWN_UPDATED",
        target_type="devices",
        target_id="FLEET_COOLDOWN",
        after_state={
            "duplicate_cooldown_sec": payload.duplicate_cooldown_sec,
            "only_gate_terminals": payload.only_gate_terminals,
            "updated_device_count": len(serials),
            "queued_commands_count": queued_cmds,
        },
    )
    await session.commit()
    return DeviceBulkCooldownResponse(
        updated_device_count=len(serials),
        queued_commands_count=queued_cmds,
        duplicate_cooldown_sec=payload.duplicate_cooldown_sec,
        device_serials=serials,
    )


@router.patch("/{serial_number}", response_model=DeviceResponse)
async def update_device(
    serial_number: str,
    payload: DeviceUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_sync_orchestrator)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> DeviceResponse:
    """Update terminal display name, Gumti dock/IP state, gate location, or operational mode."""
    normalized_serial = serial_number.strip().upper()
    stmt = select(DeviceRecord).where(DeviceRecord.serial_number == normalized_serial).limit(1)
    device = (await session.execute(stmt)).scalar_one_or_none()
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Device {normalized_serial} not found",
        )

    requires_biometric = (
        payload.operational_mode is not None and payload.operational_mode != device.operational_mode
    ) or (payload.is_enabled is False and device.is_enabled is True)

    approver_stamp: ApproverStampRecord | None = None
    if requires_biometric:
        approver_stamp = await _consume_device_approver_ticket(approver_manager, approver_ticket)

    resolved_mac = payload.mac_address
    if resolved_mac is None and payload.last_known_ip is not None and device.mac_address is None:
        resolved_mac, _ = lookup_kernel_arp_mac(payload.last_known_ip)

    try:
        await _ensure_mac_unbound(
            session,
            mac_address=resolved_mac,
            owner_serial=device.serial_number,
        )
    except HardwareSpoofAlertError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    before_state = _device_snapshot(device)
    previous_gate_id = device.gate_id
    previous_mode = device.operational_mode
    previous_enabled = device.is_enabled
    previous_cooldown = device.duplicate_cooldown_sec
    now_utc = datetime.now(UTC)

    if payload.display_name is not None:
        device.display_name = payload.display_name
    if payload.gate_id is not None:
        device.gate_id = payload.gate_id
    if payload.lane_type is not None:
        device.lane_type = payload.lane_type
    if payload.operational_mode is not None:
        device.operational_mode = payload.operational_mode
    if payload.dock_state is not None:
        device.dock_state = payload.dock_state
        device.last_seen_at = now_utc
    if payload.duplicate_cooldown_sec is not None:
        device.duplicate_cooldown_sec = payload.duplicate_cooldown_sec
    if resolved_mac is not None:
        device.mac_address = resolved_mac
    if payload.last_known_ip is not None:
        device.last_known_ip = payload.last_known_ip
        device.last_seen_at = now_utc
    if payload.is_enabled is not None:
        device.is_enabled = payload.is_enabled
    device.updated_at = now_utc

    gate_or_mode_changed = (
        device.gate_id != previous_gate_id or device.operational_mode != previous_mode
    )
    reenabled = not previous_enabled and device.is_enabled
    if gate_or_mode_changed or reenabled or (not device.is_enabled and previous_enabled):
        await orchestrator.sync_device_for_gate_or_role_change(
            session,
            device,
            previous_gate_id=previous_gate_id,
            previous_mode=previous_mode,
            actor=principal,
            approver_stamp=approver_stamp,
            mark_sync_barrier=gate_or_mode_changed,
        )

    cooldown_changed = (
        payload.duplicate_cooldown_sec is not None
        and device.duplicate_cooldown_sec != previous_cooldown
    )
    if cooldown_changed and not (
        gate_or_mode_changed or reenabled or (not device.is_enabled and previous_enabled)
    ):
        await orchestrator.enqueue_duplicate_interval_options(
            session,
            device,
            now_utc=now_utc,
        )

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="DEVICE_MODE_CHANGED" if requires_biometric else "DEVICE_UPDATED",
        target_type="devices",
        target_id=device.serial_number,
        before_state=before_state,
        after_state=_device_snapshot(device),
        approver_stamp=approver_stamp,
    )
    await session.commit()
    return DeviceResponse.model_validate(device)


@router.delete("/{serial_number}", response_model=DeviceDeleteResponse)
async def delete_device(
    serial_number: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
) -> DeviceDeleteResponse:
    """Remove a registered FRT terminal (or dismiss a pending discovered terminal)."""
    normalized_serial = serial_number.strip().upper()
    device = (
        await session.execute(
            select(DeviceRecord).where(DeviceRecord.serial_number == normalized_serial).limit(1)
        )
    ).scalar_one_or_none()
    if device is not None:
        before_state = _device_snapshot(device)
        sup_res = await session.execute(
            update(DeviceCommandQueue)
            .where(
                DeviceCommandQueue.device_serial == normalized_serial,
                DeviceCommandQueue.status.in_(
                    [DeviceCommandStatus.PENDING, DeviceCommandStatus.SENT]
                ),
            )
            .values(status=DeviceCommandStatus.SUPERSEDED)
        )
        superseded_count = int(getattr(sup_res, "rowcount", 0) or 0)
        await session.delete(device)
        await audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="DEVICE_REMOVED",
            target_type="devices",
            target_id=normalized_serial,
            before_state=before_state,
            after_state={"superseded_commands": superseded_count},
        )
        await session.commit()
        return DeviceDeleteResponse(
            serial_number=normalized_serial,
            removed=True,
            superseded_commands=superseded_count,
            detail=(
                f"Removed terminal {normalized_serial} and superseded "
                f"{superseded_count} pending commands."
            ),
        )

    pending = (
        await session.execute(
            select(PendingAdmsDevice)
            .where(PendingAdmsDevice.serial_number == normalized_serial)
            .limit(1)
        )
    ).scalar_one_or_none()
    if pending is not None:
        await session.delete(pending)
        await audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="DEVICE_PENDING_DISMISSED",
            target_type="pending_adms_devices",
            target_id=normalized_serial,
        )
        await session.commit()
        return DeviceDeleteResponse(
            serial_number=normalized_serial,
            removed=True,
            superseded_commands=0,
            detail=f"Dismissed pending quarantined device {normalized_serial}.",
        )

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Device {normalized_serial} not found",
    )
