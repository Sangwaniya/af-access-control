"""Server-controlled Gate x Time-Window CRUD endpoints with ADMS preview."""

from datetime import UTC, datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.models.device import GateAccessWindow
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
    APPROVER_ACTION_ACCESS_WINDOW,
    APPROVER_ACTION_PASS,
    ApproverStampRecord,
    GateAccessWindowCreateRequest,
    GateAccessWindowResponse,
    GateAccessWindowUpdateRequest,
)

router = APIRouter(prefix="/api/v1/access-windows", tags=["access-windows"])


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


def _window_snapshot(window: GateAccessWindow) -> dict[str, Any]:
    return {
        "window_code": window.window_code,
        "adms_timezone_id": window.adms_timezone_id,
        "display_name": window.display_name,
        "start_time_ist": window.start_time_ist.isoformat(),
        "end_time_ist": window.end_time_ist.isoformat(),
        "allowed_weekdays": sorted(window.allowed_weekdays),
        "allowed_gate_ids": sorted(window.allowed_gate_ids),
        "is_active": window.is_active,
    }


def _to_window_response(window: GateAccessWindow) -> GateAccessWindowResponse:
    return GateAccessWindowResponse(
        id=window.id,
        window_code=window.window_code,
        adms_timezone_id=window.adms_timezone_id,
        display_name=window.display_name,
        start_time_ist=window.start_time_ist,
        end_time_ist=window.end_time_ist,
        allowed_weekdays=list(window.allowed_weekdays),
        allowed_gate_ids=list(window.allowed_gate_ids),
        is_active=window.is_active,
        updated_by_service_no=window.updated_by_service_no,
        updated_at=window.updated_at,
        adms_command_preview=window.to_adms_timezone_command(cmd_id=1),
    )


async def _consume_window_approver_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord:
    if not ticket_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing X-Approver-Biometric-Ticket header for access window mutation",
        )
    try:
        return await approver_manager.consume_ticket_any(
            ticket_header,
            (APPROVER_ACTION_ACCESS_WINDOW, APPROVER_ACTION_PASS),
        )
    except TicketReplayError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (TicketValidationError, ApproverBiometricError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("", response_model=GateAccessWindowResponse, status_code=status.HTTP_201_CREATED)
async def create_access_window(
    payload: GateAccessWindowCreateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> GateAccessWindowResponse:
    """Create a Gate x Time-Window rule guarded by biometric approver stamp."""
    approver_stamp = await _consume_window_approver_ticket(approver_manager, approver_ticket)

    code_conflict = (
        await session.execute(
            select(GateAccessWindow)
            .where(GateAccessWindow.window_code == payload.window_code)
            .limit(1)
        )
    ).scalar_one_or_none()
    if code_conflict is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"window_code {payload.window_code!r} already exists",
        )

    tz_conflict = (
        await session.execute(
            select(GateAccessWindow)
            .where(GateAccessWindow.adms_timezone_id == payload.adms_timezone_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if tz_conflict is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"adms_timezone_id {payload.adms_timezone_id} is already assigned",
        )

    window = GateAccessWindow(
        window_code=payload.window_code,
        adms_timezone_id=payload.adms_timezone_id,
        display_name=payload.display_name,
        start_time_ist=payload.start_time_ist,
        end_time_ist=payload.end_time_ist,
        allowed_weekdays=sorted(payload.allowed_weekdays),
        allowed_gate_ids=sorted(payload.allowed_gate_ids),
        is_active=True,
        updated_by_service_no=principal.service_no,
        updated_at=datetime.now(UTC),
    )
    session.add(window)
    await session.flush()

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="ACCESS_WINDOW_CREATED",
        target_type="gate_access_windows",
        target_id=window.window_code,
        after_state=_window_snapshot(window),
        approver_stamp=approver_stamp,
    )
    await session.commit()
    return _to_window_response(window)


@router.patch("/{window_code}", response_model=GateAccessWindowResponse)
async def update_access_window(
    window_code: str,
    payload: GateAccessWindowUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> GateAccessWindowResponse:
    """Update a Gate x Time-Window rule guarded by biometric approver stamp."""
    approver_stamp = await _consume_window_approver_ticket(approver_manager, approver_ticket)

    window = (
        await session.execute(
            select(GateAccessWindow)
            .where(GateAccessWindow.window_code == window_code.strip())
            .limit(1)
        )
    ).scalar_one_or_none()
    if window is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Access window {window_code!r} not found",
        )

    if payload.adms_timezone_id is not None and payload.adms_timezone_id != window.adms_timezone_id:
        tz_conflict = (
            await session.execute(
                select(GateAccessWindow)
                .where(
                    GateAccessWindow.adms_timezone_id == payload.adms_timezone_id,
                    GateAccessWindow.window_code != window.window_code,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if tz_conflict is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"adms_timezone_id {payload.adms_timezone_id} is already assigned",
            )

    before_state = _window_snapshot(window)
    if payload.adms_timezone_id is not None:
        window.adms_timezone_id = payload.adms_timezone_id
    if payload.display_name is not None:
        window.display_name = payload.display_name
    if payload.start_time_ist is not None:
        window.start_time_ist = payload.start_time_ist
    if payload.end_time_ist is not None:
        window.end_time_ist = payload.end_time_ist
    if payload.allowed_weekdays is not None:
        window.allowed_weekdays = sorted(payload.allowed_weekdays)
    if payload.allowed_gate_ids is not None:
        window.allowed_gate_ids = sorted(payload.allowed_gate_ids)
    if payload.is_active is not None:
        window.is_active = payload.is_active
    window.updated_by_service_no = principal.service_no
    window.updated_at = datetime.now(UTC)

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="ACCESS_WINDOW_UPDATED",
        target_type="gate_access_windows",
        target_id=window.window_code,
        before_state=before_state,
        after_state=_window_snapshot(window),
        approver_stamp=approver_stamp,
    )
    await session.commit()
    return _to_window_response(window)


@router.get("", response_model=list[GateAccessWindowResponse])
async def list_access_windows(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[GateAccessWindowResponse]:
    """List configured Gate x Time-Window rules ordered by ADMS slot."""
    del principal
    stmt = select(GateAccessWindow).order_by(GateAccessWindow.adms_timezone_id.asc())
    windows = (await session.execute(stmt)).scalars().all()
    return [_to_window_response(window) for window in windows]
