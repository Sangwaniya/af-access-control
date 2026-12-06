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
    PunchDecision,
    StationCategory,
    SystemRole,
    WatchdogAlertKind,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    ApproverStampRecord,
    CommandLogSearchItem,
    DailyInOutReportResponse,
    EnteredNotExitedItem,
    GateWallStateSnapshotResponse,
    LivePresenceSummaryResponse,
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
        unit_or_org=unit_or_org,
        gate_id=gate_id,
    )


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
    gate_id: str | None = None,
    unit_or_org: str | None = None,
    decision: PunchDecision | None = None,
    from_time: datetime | None = None,
    to_time: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[CommandLogSearchItem]:
    """Multi-parameter gate log search returning approver lineage and unit."""
    del principal
    return await command_service.search_gate_logs(
        session,
        name=name,
        gate_id=gate_id,
        unit_or_org=unit_or_org,
        decision=decision,
        from_time=from_time,
        to_time=to_time,
        limit=limit,
        offset=offset,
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
