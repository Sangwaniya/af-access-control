"""Command center presence, watchdog, manual checkout, TV wall, and report APIs."""

from datetime import UTC, date, datetime
from typing import Annotated, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.security.approver_stamp import (
    ApproverBiometricError,
    ApproverTicketManager,
    TicketReplayError,
    TicketValidationError,
)
from core_server.security.auth_rbac import (
    KioskDisplayPrincipal,
    OperatorPrincipal,
    get_current_principal,
    require_gate_wall_viewer,
    require_roles,
)
from core_server.services.command_watchdog_service import (
    CommandConflictError,
    CommandNotFoundError,
    CommandValidationError,
    CommandWatchdogService,
)
from core_server.services.live_event_bus import LiveEventBus
from shared_contracts.enums import (
    AlertSeverity,
    AlertStatus,
    PresenceState,
    PunchDecision,
    StationCategory,
    SystemRole,
    WatchdogAlertKind,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    ApproverStampRecord,
    CommandKpiDrilldownResponse,
    CommandLogSearchItem,
    DailyInOutReportResponse,
    EnteredNotExitedItem,
    GateWallStateSnapshotResponse,
    LivePresenceSummaryResponse,
    LivingInCutoffUpdateRequest,
    LivingInLeaveRequest,
    LivingInManualPresenceRequest,
    LivingInPersonItem,
    LivingInTrackerResponse,
    ManualCheckoutRequest,
    ManualCheckoutResponse,
    WatchdogAlertActionRequest,
    WatchdogAlertResponse,
    WatchdogSweepRequest,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
router = APIRouter(prefix="/api/v1/command", tags=["command"])


def _get_command_service(request: Request) -> CommandWatchdogService:
    return cast(CommandWatchdogService, request.app.state.command_watchdog_service)


def _get_live_event_bus(request: Request) -> LiveEventBus:
    return cast(LiveEventBus, request.app.state.live_event_bus)


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _translate_command_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, CommandNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, CommandConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, CommandValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


async def _consume_optional_pass_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord | None:
    if not ticket_header:
        return None
    try:
        return await approver_manager.consume_ticket(
            ticket_header,
            expected_action=APPROVER_ACTION_PASS,
        )
    except TicketReplayError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (TicketValidationError, ApproverBiometricError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get("/presence-summary", response_model=LivePresenceSummaryResponse)
async def get_presence_summary(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
) -> LivePresenceSummaryResponse:
    """Return real-time station headcounts by category, residency, visitors, and vehicles."""
    del principal
    return await command_service.get_live_presence_summary(session)


@router.get("/entered-not-exited", response_model=list[EnteredNotExitedItem])
async def list_entered_not_exited(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    exclude_quarter_residents: bool = True,
    overstay_only: bool = False,
    category: StationCategory | None = None,
    residency_type: str | None = None,
    unit_or_org: str | None = None,
    gate_id: str | None = None,
) -> list[EnteredNotExitedItem]:
    """List personnel, visitors, and vehicles inside base awaiting exit with approver summary."""
    del principal
    return await command_service.list_entered_not_exited(
        session,
        exclude_quarter_residents=exclude_quarter_residents,
        overstay_only=overstay_only,
        category=category,
        residency_type=residency_type,
        unit_or_org=unit_or_org,
        gate_id=gate_id,
    )


@router.get("/kpi-drilldown", response_model=CommandKpiDrilldownResponse)
async def get_command_kpi_drilldown(
    box_key: str,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    unit_or_org: str | None = None,
    residency_type: str | None = None,
    gate_id: str | None = None,
    category: StationCategory | None = None,
    search: str | None = None,
) -> CommandKpiDrilldownResponse:
    """Return drilldown contact roster or alerts when clicking any Command KPI box."""
    del principal
    return await command_service.get_kpi_drilldown(
        session,
        box_key=box_key,
        unit_or_org=unit_or_org,
        residency_type=residency_type,
        gate_id=gate_id,
        category=category,
        search=search,
    )


@router.get("/kpi-drilldown/export")
async def export_command_kpi_drilldown(
    box_key: str,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    export_format: str = "pdf",
    unit_or_org: str | None = None,
    residency_type: str | None = None,
    gate_id: str | None = None,
    category: StationCategory | None = None,
    search: str | None = None,
) -> Response:
    """Export filtered Station Live Command KPI popup rows as PDF, XLSX, DOCX, or CSV."""
    try:
        content, media_type, filename = await command_service.export_command_report(
            session,
            kind="kpi_drilldown",
            export_format=export_format,
            box_key=box_key,
            unit_or_org=unit_or_org,
            residency_type=residency_type,
            gate_id=gate_id,
            category=category,
            search=search,
            actor=principal,
        )
    except PermissionError as exc:
        raise _translate_command_error(exc) from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/living-in", response_model=LivingInTrackerResponse)
async def get_living_in_tracker(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    presence_state: PresenceState | None = None,
    overdue_only: bool = False,
    unit_or_org: str | None = None,
) -> LivingInTrackerResponse:
    """Return Living-In (Cpl & Below) roster with inside/outside, overdue, & leave status."""
    del principal
    return await command_service.get_living_in_tracker(
        session,
        presence_filter=presence_state,
        overdue_only=overdue_only,
        unit_or_org=unit_or_org,
    )


@router.post("/living-in/{identity_id}/leave", response_model=LivingInPersonItem)
async def set_living_in_leave(
    identity_id: UUID,
    payload: LivingInLeaveRequest,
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
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
) -> LivingInPersonItem:
    """Mark a Living-In personnel on leave/holiday window so cutoff absences are ignored."""
    try:
        return await command_service.set_living_in_leave(
            session,
            identity_id=identity_id,
            payload=payload,
            actor=principal,
        )
    except (CommandNotFoundError, CommandValidationError) as exc:
        raise _translate_command_error(exc) from exc


@router.delete("/living-in/{identity_id}/leave", response_model=LivingInPersonItem)
async def clear_living_in_leave(
    identity_id: UUID,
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
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
) -> LivingInPersonItem:
    """Clear a previously set Living-In leave/holiday window."""
    try:
        return await command_service.set_living_in_leave(
            session,
            identity_id=identity_id,
            payload=None,
            actor=principal,
        )
    except CommandNotFoundError as exc:
        raise _translate_command_error(exc) from exc


@router.post("/living-in/{identity_id}/manual-presence", response_model=ManualCheckoutResponse)
async def manual_living_in_presence(
    identity_id: UUID,
    payload: LivingInManualPresenceRequest,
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
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
) -> ManualCheckoutResponse:
    """Manually mark a Living-In personnel INSIDE or OUTSIDE via Duty Officer roll call."""
    try:
        return await command_service.manual_living_in_presence(
            session,
            identity_id=identity_id,
            payload=payload,
            actor=principal,
        )
    except (CommandNotFoundError, CommandValidationError) as exc:
        raise _translate_command_error(exc) from exc


@router.put("/living-in/cutoff")
async def update_living_in_cutoff(
    payload: LivingInCutoffUpdateRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
) -> dict[str, str]:
    """Update the daily IST return cutoff time for Living-In (Cpl & Below) personnel."""
    updated_cutoff = await command_service.update_living_in_cutoff(
        session,
        payload=payload,
        actor=principal,
    )
    return {"cutoff_time_ist": updated_cutoff}


@router.post("/watchdog/sweep", response_model=list[WatchdogAlertResponse])
async def run_watchdog_sweep(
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
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    payload: WatchdogSweepRequest | None = None,
) -> list[WatchdogAlertResponse]:
    """Run idempotent overstay watchdog sweep across workers, visitors, and vehicles."""
    resolved_payload = payload or WatchdogSweepRequest()
    try:
        return await command_service.run_overstay_watchdog_sweep(
            session,
            resolved_payload,
            actor=principal,
        )
    except PermissionError as exc:
        raise _translate_command_error(exc) from exc


@router.get("/watchdog/alerts", response_model=list[WatchdogAlertResponse])
async def list_watchdog_alerts(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    status_filter: Annotated[AlertStatus | None, Query(alias="status")] = None,
    severity: AlertSeverity | None = None,
    alert_kind: WatchdogAlertKind | None = None,
    gate_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[WatchdogAlertResponse]:
    """Query security watchdog alerts by status, severity, kind, and gate."""
    del principal
    return await command_service.list_watchdog_alerts(
        session,
        status=status_filter,
        severity=severity,
        alert_kind=alert_kind,
        gate_id=gate_id,
        limit=limit,
        offset=offset,
    )


@router.post("/watchdog/alerts/{alert_id}/acknowledge", response_model=WatchdogAlertResponse)
async def acknowledge_watchdog_alert(
    alert_id: UUID,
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
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    payload: WatchdogAlertActionRequest | None = None,
) -> WatchdogAlertResponse:
    """Acknowledge (or optionally resolve) an open security watchdog alert."""
    action = payload or WatchdogAlertActionRequest()
    try:
        return await command_service.acknowledge_or_resolve_alert(
            session,
            alert_id=alert_id,
            actor=principal,
            resolve=action.resolve,
            note=action.note,
        )
    except (
        PermissionError,
        CommandNotFoundError,
        CommandConflictError,
        CommandValidationError,
    ) as exc:
        raise _translate_command_error(exc) from exc


@router.post("/watchdog/alerts/{alert_id}/resolve", response_model=WatchdogAlertResponse)
async def resolve_watchdog_alert(
    alert_id: UUID,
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
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    payload: WatchdogAlertActionRequest | None = None,
) -> WatchdogAlertResponse:
    """Explicitly resolve an OPEN or ACKNOWLEDGED security watchdog alert."""
    action = payload or WatchdogAlertActionRequest(resolve=True)
    try:
        return await command_service.acknowledge_or_resolve_alert(
            session,
            alert_id=alert_id,
            actor=principal,
            resolve=True,
            note=action.note,
        )
    except (
        PermissionError,
        CommandNotFoundError,
        CommandConflictError,
        CommandValidationError,
    ) as exc:
        raise _translate_command_error(exc) from exc


@router.post("/manual-checkout", response_model=ManualCheckoutResponse)
async def manual_workstation_checkout(
    payload: ManualCheckoutRequest,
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
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> ManualCheckoutResponse:
    """Execute audited manual workstation checkout for a person, visitor pass, or vehicle."""
    approver_stamp = await _consume_optional_pass_ticket(approver_manager, approver_ticket)
    try:
        return await command_service.manual_workstation_checkout(
            session,
            payload,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        CommandNotFoundError,
        CommandConflictError,
        CommandValidationError,
    ) as exc:
        raise _translate_command_error(exc) from exc


@router.get("/gates/{gate_id}/wall-state", response_model=GateWallStateSnapshotResponse)
async def get_gate_wall_state(
    gate_id: str,
    principal: Annotated[
        OperatorPrincipal | KioskDisplayPrincipal,
        Depends(require_gate_wall_viewer),
    ],
    live_event_bus: Annotated[LiveEventBus, Depends(_get_live_event_bus)],
) -> GateWallStateSnapshotResponse:
    """Return instant in-memory sticky 55-inch Smart TV gate state with zero disk I/O."""
    del principal
    return live_event_bus.get_gate_wall_snapshot(gate_id)


@router.get("/reports/daily-summary", response_model=DailyInOutReportResponse)
async def get_daily_summary_report(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    report_date: date | None = None,
) -> DailyInOutReportResponse:
    """Return daily IST IN/OUT/denied metrics and unit-wise breakdown."""
    try:
        return await command_service.generate_daily_in_out_report(
            session,
            report_date=report_date,
            actor=principal,
        )
    except PermissionError as exc:
        raise _translate_command_error(exc) from exc


@router.get("/reports/search", response_model=list[CommandLogSearchItem])
async def search_command_gate_logs(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    name: str | None = None,
    identity_id: UUID | None = None,
    service_no: str | None = None,
    search: str | None = None,
    category: StationCategory | None = None,
    gate_id: str | None = None,
    unit_or_org: str | None = None,
    residency_type: str | None = None,
    decision: PunchDecision | None = None,
    from_time: datetime | None = None,
    to_time: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[CommandLogSearchItem]:
    """Multi-parameter gate log search returning approver lineage, residency, and unit."""
    del principal
    return await command_service.search_gate_logs(
        session,
        name=name,
        identity_id=identity_id,
        service_no=service_no,
        search=search,
        category=category,
        gate_id=gate_id,
        unit_or_org=unit_or_org,
        residency_type=residency_type,
        decision=decision,
        from_time=from_time,
        to_time=to_time,
        limit=limit,
        offset=offset,
    )


@router.get("/reports/export")
async def export_command_report(
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    kind: str = "evacuation",
    export_format: str = "pdf",
    exclude_quarter_residents: bool = False,
    residency_type: str | None = None,
    unit_or_org: str | None = None,
    gate_id: str | None = None,
    name: str | None = None,
    identity_id: UUID | None = None,
    service_no: str | None = None,
    search: str | None = None,
    category: StationCategory | None = None,
    box_key: str | None = None,
    decision: PunchDecision | None = None,
    from_time: datetime | None = None,
    to_time: datetime | None = None,
) -> Response:
    """Export command evacuation, Living-In, or transaction logs as PDF, DOCX, XLSX, or CSV."""
    try:
        content, media_type, filename = await command_service.export_command_report(
            session,
            kind=kind,
            export_format=export_format,
            exclude_quarter_residents=exclude_quarter_residents,
            residency_type=residency_type,
            unit_or_org=unit_or_org,
            gate_id=gate_id,
            name=name,
            identity_id=identity_id,
            service_no=service_no,
            search=search,
            category=category,
            box_key=box_key,
            decision=decision,
            from_time=from_time,
            to_time=to_time,
            actor=principal,
        )
    except PermissionError as exc:
        raise _translate_command_error(exc) from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/reports/evacuation-roll.csv")
async def download_evacuation_roll_csv(
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    command_service: Annotated[CommandWatchdogService, Depends(_get_command_service)],
    exclude_quarter_residents: bool = False,
) -> Response:
    """Export RFC-4180 emergency evacuation muster CSV for all subjects on base."""
    try:
        csv_body = await command_service.export_evacuation_roll_csv(
            session,
            exclude_quarter_residents=exclude_quarter_residents,
            actor=principal,
        )
    except PermissionError as exc:
        raise _translate_command_error(exc) from exc
    stamp = datetime.now(UTC).astimezone(_IST_TZ).strftime("%Y%m%d_%H%M")
    return Response(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="afs_sulur_evacuation_roll_{stamp}.csv"'
        },
    )
