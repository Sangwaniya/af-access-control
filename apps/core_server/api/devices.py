"""Server-named eSSL terminal registry and Gumti docking endpoints."""

from datetime import UTC, datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.models.device import DeviceRecord, HardwareSpoofAlertError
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
from core_server.services.audit_service import AuditService
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_DEVICE_MODE,
    ApproverStampRecord,
    DeviceCreateRequest,
    DeviceResponse,
    DeviceUpdateRequest,
)

router = APIRouter(prefix="/api/v1/devices", tags=["devices"])


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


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
        return await approver_manager.consume_ticket(
            ticket_header,
            expected_action=APPROVER_ACTION_DEVICE_MODE,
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
) -> DeviceResponse:
    """Register an immutable eSSL terminal bound by serial_number and optional MAC address."""
    existing_stmt = (
        select(DeviceRecord).where(DeviceRecord.serial_number == payload.serial_number).limit(1)
    )
    if (await session.execute(existing_stmt)).scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Device {payload.serial_number} is already registered",
        )

    try:
        await _ensure_mac_unbound(
            session,
            mac_address=payload.mac_address,
            owner_serial=payload.serial_number,
        )
    except HardwareSpoofAlertError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    now_utc = datetime.now(UTC)
    device = DeviceRecord(
        serial_number=payload.serial_number,
        mac_address=payload.mac_address,
        display_name=payload.display_name,
        gate_id=payload.gate_id,
        lane_type=payload.lane_type,
        operational_mode=payload.operational_mode,
        dock_state=payload.dock_state,
        duplicate_cooldown_sec=payload.duplicate_cooldown_sec,
        last_known_ip=payload.last_known_ip,
        last_seen_at=now_utc if payload.last_known_ip is not None else None,
        created_at=now_utc,
        updated_at=now_utc,
    )
    session.add(device)
    await session.flush()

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


@router.patch("/{serial_number}", response_model=DeviceResponse)
async def update_device(
    serial_number: str,
    payload: DeviceUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> DeviceResponse:
    """Update terminal display name, Gumti dock/IP state, or operational mode."""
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

    try:
        await _ensure_mac_unbound(
            session,
            mac_address=payload.mac_address,
            owner_serial=device.serial_number,
        )
    except HardwareSpoofAlertError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    before_state = _device_snapshot(device)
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
    if payload.mac_address is not None:
        device.mac_address = payload.mac_address
    if payload.last_known_ip is not None:
        device.last_known_ip = payload.last_known_ip
        device.last_seen_at = now_utc
    if payload.is_enabled is not None:
        device.is_enabled = payload.is_enabled
    device.updated_at = now_utc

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
