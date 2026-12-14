"""Admin, Pass-Gate desk ticket, remote ENROLL_BIO, resync, and sentry override APIs."""

from datetime import UTC, datetime, time
from typing import Annotated, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.device import DeviceRecord
from core_server.models.identity import IdentityProfile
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
from core_server.services.adms_ingestion_service import AdmsIngestionService
from core_server.services.adms_sync_orchestrator import (
    AdmsConflictError,
    AdmsDeviceNotFoundError,
    AdmsIdentityNotFoundError,
    AdmsSyncOrchestrator,
    AdmsValidationError,
    describe_adms_return_code,
)
from core_server.services.audit_service import AuditService
from core_server.services.transaction_logger import TransactionLogger
from shared_contracts.enums import (
    DeviceCommandStatus,
    IdentityStatus,
    PresenceState,
    PunchDecision,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_DEVICE_MODE,
    APPROVER_ACTION_PASS,
    ApproverStampRecord,
    CancelRemoteEnrollRequest,
    CancelRemoteEnrollResponse,
    DeskLatestApproverTicketResponse,
    DeviceQueueClearResponse,
    DeviceQueueLogEntryResponse,
    DeviceQueueStatusResponse,
    DeviceResyncResponse,
    RemoteEnrollStatusResponse,
    SentryCooldownOverrideRequest,
    SentryCooldownOverrideResponse,
    TriggerRemoteEnrollRequest,
    TriggerRemoteEnrollResponse,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
router = APIRouter(prefix="/api/v1/adms", tags=["adms"])


def _get_orchestrator(request: Request) -> AdmsSyncOrchestrator:
    return cast(AdmsSyncOrchestrator, request.app.state.adms_sync_orchestrator)


def _get_ingestion_service(request: Request) -> AdmsIngestionService:
    return cast(AdmsIngestionService, request.app.state.adms_ingestion_service)


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


def _get_tx_logger(request: Request) -> TransactionLogger:
    return cast(TransactionLogger, request.app.state.tx_logger)


def _ensure_aware_utc_opt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


async def _consume_adms_approver_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
    *,
    allowed_actions: tuple[str, ...] = (APPROVER_ACTION_PASS,),
) -> ApproverStampRecord:
    if not ticket_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing X-Approver-Biometric-Ticket header for privileged ADMS operation",
        )
    last_validation_exc: Exception | None = None
    for idx, expected_action in enumerate(allowed_actions):
        try:
            return await approver_manager.consume_ticket(
                ticket_header,
                expected_action=expected_action,
            )
        except TicketReplayError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except (TicketValidationError, ApproverBiometricError) as exc:
            last_validation_exc = exc
            is_mismatch = "action mismatch" in str(exc).lower()
            if is_mismatch and idx + 1 < len(allowed_actions):
                continue
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=str(last_validation_exc or "Invalid approver ticket"),
    )


def _translate_adms_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (AdmsDeviceNotFoundError, AdmsIdentityNotFoundError)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, AdmsConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, AdmsValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.get("/queues", response_model=list[DeviceQueueStatusResponse])
async def get_device_queues_status(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[DeviceQueueStatusResponse]:
    """Return live ADMS command queue watermark depths across all registered terminals."""
    del principal
    devices = (
        (
            await session.execute(
                select(DeviceRecord).order_by(
                    DeviceRecord.gate_id.asc(),
                    DeviceRecord.serial_number.asc(),
                )
            )
        )
        .scalars()
        .all()
    )

    counts_stmt = select(
        DeviceCommandQueue.device_serial,
        DeviceCommandQueue.status,
        func.count(DeviceCommandQueue.cmd_id),
    ).group_by(DeviceCommandQueue.device_serial, DeviceCommandQueue.status)
    count_rows = (await session.execute(counts_stmt)).all()

    counts_by_serial: dict[str, dict[DeviceCommandStatus, int]] = {}
    for dev_sn, cmd_status, row_count in count_rows:
        counts_by_serial.setdefault(dev_sn, {})[cmd_status] = int(row_count)

    failed_rows = (
        (
            await session.execute(
                select(DeviceCommandQueue)
                .where(DeviceCommandQueue.status == DeviceCommandStatus.FAILED_TERMINAL)
                .order_by(DeviceCommandQueue.cmd_id.desc())
                .limit(200)
            )
        )
        .scalars()
        .all()
    )
    latest_error_by_serial: dict[str, DeviceCommandQueue] = {}
    for f_row in failed_rows:
        if f_row.device_serial not in latest_error_by_serial:
            latest_error_by_serial[f_row.device_serial] = f_row

    results: list[DeviceQueueStatusResponse] = []
    for dev in devices:
        dev_counts = counts_by_serial.get(dev.serial_number, {})
        last_err = latest_error_by_serial.get(dev.serial_number)
        results.append(
            DeviceQueueStatusResponse(
                serial_number=dev.serial_number,
                display_name=dev.display_name,
                gate_id=dev.gate_id,
                operational_mode=dev.operational_mode,
                dock_state=dev.dock_state,
                last_seen_at=_ensure_aware_utc_opt(dev.last_seen_at),
                pending_count=dev_counts.get(DeviceCommandStatus.PENDING, 0),
                sent_inflight_count=dev_counts.get(DeviceCommandStatus.SENT, 0),
                acked_ok_count=dev_counts.get(DeviceCommandStatus.ACKED_OK, 0),
                failed_count=dev_counts.get(DeviceCommandStatus.FAILED_TERMINAL, 0),
                last_error_code=last_err.last_return_code if last_err is not None else None,
                last_error_verb=last_err.command_verb.value if last_err is not None else None,
                last_error_detail=(
                    describe_adms_return_code(last_err.last_return_code)
                    if last_err is not None
                    else None
                ),
                last_error_at=(
                    _ensure_aware_utc_opt(last_err.acked_at or last_err.queued_at)
                    if last_err is not None
                    else None
                ),
            )
        )
    return results


@router.get("/devices/{serial_number}/queue-logs", response_model=list[DeviceQueueLogEntryResponse])
async def get_device_queue_logs(
    serial_number: str,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
) -> list[DeviceQueueLogEntryResponse]:
    """Return recent ADMS command queue status & terminal error codes for diagnostics."""
    del principal
    try:
        return await orchestrator.get_device_queue_logs(session, serial_number)
    except AdmsDeviceNotFoundError as exc:
        raise _translate_adms_error(exc) from exc


@router.post("/devices/{serial_number}/clear-failed-queue", response_model=DeviceQueueClearResponse)
async def clear_failed_device_queue(
    serial_number: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
) -> DeviceQueueClearResponse:
    """Clear terminal FAILED_TERMINAL queue rows by marking them SUPERSEDED."""
    del principal
    try:
        cleared = await orchestrator.clear_failed_device_queue(session, serial_number)
        await session.commit()
        return DeviceQueueClearResponse(
            serial_number=serial_number.strip().upper(),
            cleared_failed_commands=cleared,
        )
    except AdmsDeviceNotFoundError as exc:
        raise _translate_adms_error(exc) from exc


@router.post(
    "/devices/{serial_number}/trigger-enroll",
    response_model=TriggerRemoteEnrollResponse,
)
async def trigger_remote_biometric_enroll(
    serial_number: str,
    payload: TriggerRemoteEnrollRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
) -> TriggerRemoteEnrollResponse:
    """Queue USERINFO + ENROLL_BIO camera/sensor capture onto a Pass Gate or Desk FRT."""
    try:
        response = await orchestrator.trigger_remote_enroll(
            session,
            serial_number,
            payload,
            principal,
        )
        await session.commit()
        return response
    except (
        AdmsDeviceNotFoundError,
        AdmsIdentityNotFoundError,
        AdmsConflictError,
        AdmsValidationError,
    ) as exc:
        raise _translate_adms_error(exc) from exc


@router.post(
    "/devices/{serial_number}/cancel-enroll",
    response_model=CancelRemoteEnrollResponse,
)
async def cancel_remote_biometric_enroll(
    serial_number: str,
    payload: CancelRemoteEnrollRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
) -> CancelRemoteEnrollResponse:
    """Stop active remote FRT enrollment and close terminal registration mode immediately."""
    try:
        response = await orchestrator.cancel_remote_enroll(
            session,
            serial_number,
            payload,
            principal,
        )
        await session.commit()
        return response
    except (AdmsDeviceNotFoundError, AdmsIdentityNotFoundError, AdmsValidationError) as exc:
        raise _translate_adms_error(exc) from exc


@router.get(
    "/devices/{serial_number}/enroll-status",
    response_model=RemoteEnrollStatusResponse,
)
async def get_remote_biometric_enroll_status(
    serial_number: str,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
    identity_id: UUID | None = None,
    operator_id: UUID | None = None,
    visitor_pass_id: UUID | None = None,
    since: datetime | None = None,
) -> RemoteEnrollStatusResponse:
    """Poll captured Face/Finger templates and queue progress for a timed FRT popup."""
    del principal
    try:
        return await orchestrator.get_remote_enroll_status(
            session,
            serial_number,
            identity_id=identity_id,
            operator_id=operator_id,
            visitor_pass_id=visitor_pass_id,
            since=since,
        )
    except (AdmsDeviceNotFoundError, AdmsIdentityNotFoundError, AdmsValidationError) as exc:
        raise _translate_adms_error(exc) from exc


@router.get(
    "/desks/{serial_number}/latest-approver-ticket",
    response_model=DeskLatestApproverTicketResponse,
)
async def get_desk_latest_approver_ticket(
    serial_number: str,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    ingestion_service: Annotated[AdmsIngestionService, Depends(_get_ingestion_service)],
) -> DeskLatestApproverTicketResponse:
    """Fetch the fresh (<60s) ApproverBiometricTicket minted by a live desk/Pass-Gate scan."""
    del principal
    try:
        return await ingestion_service.get_latest_desk_approver_ticket(session, serial_number)
    except AdmsDeviceNotFoundError as exc:
        raise _translate_adms_error(exc) from exc


@router.post("/devices/{serial_number}/resync", response_model=DeviceResyncResponse)
async def resync_device_queue(
    serial_number: str,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> DeviceResyncResponse:
    """Repopulate all permitted ACTIVE identities and biometric templates onto a terminal."""
    approver_stamp: ApproverStampRecord | None = None
    if approver_ticket and approver_ticket.strip():
        approver_stamp = await _consume_adms_approver_ticket(
            approver_manager,
            approver_ticket,
            allowed_actions=(APPROVER_ACTION_PASS, APPROVER_ACTION_DEVICE_MODE),
        )
    try:
        queued_count = await orchestrator.resync_entire_device(
            session,
            serial_number,
            principal,
            approver_stamp,
        )
        device = (
            await session.execute(
                select(DeviceRecord)
                .where(DeviceRecord.serial_number == serial_number.strip().upper())
                .limit(1)
            )
        ).scalar_one()
        await session.commit()
        return DeviceResyncResponse(
            serial_number=device.serial_number,
            gate_id=device.gate_id,
            queued_commands=queued_count,
        )
    except (AdmsDeviceNotFoundError, AdmsValidationError) as exc:
        raise _translate_adms_error(exc) from exc


@router.post("/sentry-override", response_model=SentryCooldownOverrideResponse)
async def sentry_cooldown_override(
    payload: SentryCooldownOverrideRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.GATE_SENTRY,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    tx_logger: Annotated[TransactionLogger, Depends(_get_tx_logger)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> SentryCooldownOverrideResponse:
    """Bypass the 60s gate cooldown under biometric approval with full forensic lineage."""
    approver_stamp = await _consume_adms_approver_ticket(
        approver_manager,
        approver_ticket,
        allowed_actions=(APPROVER_ACTION_PASS,),
    )

    identity = (
        await session.execute(
            select(IdentityProfile).where(IdentityProfile.id == payload.identity_id).limit(1)
        )
    ).scalar_one_or_none()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Identity {payload.identity_id} not found",
        )
    if identity.device_pin is None:
        raise HTTPException(
            status_code=422,
            detail=f"Identity {identity.display_pass_code} has no allocated hardware device_pin",
        )
    now_ist = datetime.now(_IST_TZ)
    today_ist = now_ist.date()
    now_hm = now_ist.time().replace(second=0, microsecond=0)
    from_time = getattr(identity, "valid_from_time", None) or time(0, 0)
    until_time = getattr(identity, "valid_until_time", None) or time(23, 59)
    is_expired = (
        identity.valid_until < today_ist
        or (identity.valid_until == today_ist and now_hm > until_time)
        or identity.valid_from > today_ist
        or (identity.valid_from == today_ist and now_hm < from_time)
    )
    if identity.status is not IdentityStatus.ACTIVE or is_expired:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot override cooldown for non-active or expired identity "
                f"{identity.display_pass_code}"
            ),
        )

    device = (
        await session.execute(
            select(DeviceRecord).where(DeviceRecord.serial_number == payload.device_serial).limit(1)
        )
    ).scalar_one_or_none()
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Device {payload.device_serial} not found",
        )
    if not device.is_enabled:
        raise HTTPException(
            status_code=422,
            detail=f"Device {payload.device_serial} is currently disabled",
        )

    now_utc = datetime.now(UTC)
    previous_presence = identity.presence_state
    decision = (
        PunchDecision.ACCEPTED_IN
        if payload.forced_direction is PresenceState.INSIDE
        else PunchDecision.ACCEPTED_OUT
    )

    identity.presence_state = payload.forced_direction
    identity.last_accepted_punch_at = now_utc
    identity.last_gate_id = device.gate_id
    identity.last_device_serial = device.serial_number
    identity.updated_at = now_utc

    tx, _ = await tx_logger.record_gate_transaction(
        session,
        event_time=now_utc,
        device_serial=device.serial_number,
        device_display_name=device.display_name,
        gate_id=device.gate_id,
        device_pin=identity.device_pin,
        verify_method=VerificationMethod.SENTRY_OVERRIDE_BIO,
        decision=decision,
        resulting_presence=payload.forced_direction,
        identity_id=identity.id,
        service_no_snapshot=identity.display_pass_code,
        full_name_snapshot=identity.full_name,
        category_snapshot=identity.category.value,
        approver_lineage=approver_stamp,
        raw_payload={
            "reason_note": payload.reason_note,
            "override_by": principal.service_no,
            "forced_direction": payload.forced_direction.value,
        },
    )

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="SENTRY_COOLDOWN_OVERRIDE",
        target_type="identities",
        target_id=identity.display_pass_code,
        before_state={"presence_state": previous_presence.value},
        after_state={
            "presence_state": payload.forced_direction.value,
            "device_serial": device.serial_number,
            "gate_id": device.gate_id,
            "verify_method": VerificationMethod.SENTRY_OVERRIDE_BIO.value,
            "decision": decision.value,
            "reason_note": payload.reason_note,
        },
        approver_stamp=approver_stamp,
    )
    await session.commit()

    return SentryCooldownOverrideResponse(
        identity_id=identity.id,
        display_pass_code=identity.display_pass_code,
        device_serial=device.serial_number,
        gate_id=device.gate_id,
        previous_presence=previous_presence,
        resulting_presence=payload.forced_direction,
        decision=decision,
        verify_method=VerificationMethod.SENTRY_OVERRIDE_BIO,
        transaction_id=tx.id,
        approver_stamp=approver_stamp,
    )
