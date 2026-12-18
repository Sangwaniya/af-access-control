"""Visitor pass, offline RAM-only QR parser, 001-200 RFID pool, and BA Check endpoints."""

from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.api.biometrics import consume_pass_approver_ticket, get_approver_manager
from core_server.db import get_db_session
from core_server.security.approver_stamp import ApproverTicketManager
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    get_current_principal,
    require_roles,
)
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.offline_qr_parser import OfflineQrParseError, parse_offline_visitor_qr
from core_server.services.policy_governance_service import PolicyGovernanceService
from core_server.services.visitor_service import (
    VisitorConflictError,
    VisitorNotFoundError,
    VisitorService,
    VisitorValidationError,
)
from shared_contracts.enums import (
    BreathalyzerResult,
    RfidCardColorBatch,
    RfidCardStatus,
    RoleCapabilityKey,
    SecurityZone,
    SystemRole,
    VisitorPassStatus,
)
from shared_contracts.schemas import (
    BreathalyzerCheckCreateRequest,
    BreathalyzerCheckResponse,
    BreathalyzerRegisterResponse,
    BreathalyzerRemarksUpdateRequest,
    OfflineQrParseRequest,
    ParsedOfflineVisitorDemographics,
    RfidCardResponse,
    RfidCardStatusUpdateRequest,
    RfidDailyResetResponse,
    RfidPoolSeedResponse,
    VisitorPassCheckoutRequest,
    VisitorPassCreateRequest,
    VisitorPassResponse,
)

router = APIRouter(prefix="/api/v1/visitors", tags=["visitors"])


def _get_visitor_service(request: Request) -> VisitorService:
    return cast(VisitorService, request.app.state.visitor_service)


def _get_adms_orchestrator(request: Request) -> AdmsSyncOrchestrator:
    return cast(AdmsSyncOrchestrator, request.app.state.adms_sync_orchestrator)


def _get_policy_service(request: Request) -> PolicyGovernanceService | None:
    return cast(
        PolicyGovernanceService | None,
        getattr(request.app.state, "policy_governance_service", None),
    )


def _translate_visitor_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, VisitorNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, VisitorConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, (VisitorValidationError, OfflineQrParseError)):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.post("/rfid-cards/seed", response_model=RfidPoolSeedResponse)
async def seed_station_rfid_cards(
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
) -> RfidPoolSeedResponse:
    """Idempotently seed the 200 color-coded serialized station RFID cards (001..200)."""
    return await visitor_service.seed_200_station_rfid_cards(session, principal=principal)


@router.get("/rfid-cards", response_model=list[RfidCardResponse])
async def list_rfid_cards(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
    status_filter: Annotated[RfidCardStatus | None, Query(alias="status")] = None,
    color_batch: RfidCardColorBatch | None = None,
    allowed_zone: SecurityZone | None = None,
) -> list[RfidCardResponse]:
    """List physical 001..200 RFID cards with optional status, color batch, and zone filters."""
    del principal
    return await visitor_service.list_rfid_cards(
        session,
        status=status_filter,
        color_batch=color_batch,
        allowed_zone=allowed_zone,
    )


@router.post("/rfid-cards/daily-reset", response_model=RfidDailyResetResponse)
async def unlink_expired_visitor_rfid_cards(
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.GATE_SENTRY,
                SystemRole.DATA_FEEDER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
) -> RfidDailyResetResponse:
    """Release expired/completed visitor pass RFID cards back to AVAILABLE pool."""
    return await visitor_service.unlink_expired_visitor_rfid_cards(
        session,
        actor=principal,
        commit=True,
    )


@router.patch("/rfid-cards/{card_number}/status", response_model=RfidCardResponse)
async def update_rfid_card_status(
    card_number: int,
    payload: RfidCardStatusUpdateRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(get_approver_manager)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> RfidCardResponse:
    """Mark an RFID card LOST_BLACKLISTED, DAMAGED_RETIRED, or AVAILABLE under approval."""
    approver_stamp = await consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        return await visitor_service.update_rfid_card_status(
            session,
            card_number=card_number,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (VisitorNotFoundError, VisitorConflictError, VisitorValidationError) as exc:
        raise _translate_visitor_error(exc) from exc


@router.post("/parse-offline-qr", response_model=ParsedOfflineVisitorDemographics)
async def parse_offline_qr(
    payload: OfflineQrParseRequest,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
) -> ParsedOfflineVisitorDemographics:
    """Parse an offline visitor QR payload strictly in RAM with zero national ID digits."""
    del principal
    try:
        return parse_offline_visitor_qr(payload.raw_qr_payload)
    except OfflineQrParseError as exc:
        raise _translate_visitor_error(exc) from exc


@router.post(
    "/passes",
    response_model=VisitorPassResponse,
    status_code=status.HTTP_201_CREATED,
)
async def issue_visitor_pass(
    payload: VisitorPassCreateRequest,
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
    approver_manager: Annotated[ApproverTicketManager, Depends(get_approver_manager)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
    policy_service: Annotated[PolicyGovernanceService | None, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> VisitorPassResponse:
    """Issue a visitor pass with zone escort validation, RFID checkout, and ApprovalLineage."""
    if policy_service is not None:
        try:
            await policy_service.assert_role_capability(
                session,
                actor=principal,
                capability_key=RoleCapabilityKey.ISSUE_VISITOR_PASS,
            )
        except PermissionError as exc:
            raise _translate_visitor_error(exc) from exc
    approver_stamp = await consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        return await visitor_service.issue_visitor_pass(
            session,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        VisitorNotFoundError,
        VisitorConflictError,
        VisitorValidationError,
    ) as exc:
        raise _translate_visitor_error(exc) from exc


@router.get("/passes", response_model=list[VisitorPassResponse])
async def list_visitor_passes(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
    status_filter: Annotated[VisitorPassStatus | None, Query(alias="status")] = None,
    assigned_zone: SecurityZone | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[VisitorPassResponse]:
    """List visitor passes with ApprovalLineage, host, escort, and printable pass summary."""
    del principal
    return await visitor_service.list_visitor_passes(
        session,
        status=status_filter,
        assigned_zone=assigned_zone,
        limit=limit,
        offset=offset,
    )


@router.get("/passes/{pass_id}/photo")
async def get_visitor_pass_photo(
    pass_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
) -> Response:
    """Serve decrypted visitor photo bytes for slip/badge printing."""
    del principal
    try:
        raw_bytes, mime_type = await visitor_service.get_visitor_photo_bytes(session, pass_id)
    except VisitorNotFoundError as exc:
        raise _translate_visitor_error(exc) from exc
    return Response(
        content=raw_bytes,
        media_type=mime_type,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/passes/{pass_id}", response_model=VisitorPassResponse)
async def get_visitor_pass(
    pass_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
) -> VisitorPassResponse:
    """Fetch a single visitor pass with ApprovalLineage, host, escort, and RFID badge."""
    del principal
    try:
        return await visitor_service.get_visitor_pass(session, pass_id)
    except VisitorNotFoundError as exc:
        raise _translate_visitor_error(exc) from exc


@router.post("/passes/{pass_id}/checkout", response_model=VisitorPassResponse)
async def checkout_visitor_pass(
    pass_id: UUID,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
                SystemRole.GATE_SENTRY,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
    payload: VisitorPassCheckoutRequest | None = None,
) -> VisitorPassResponse:
    """Close a visitor pass, log ACCEPTED_OUT, and atomically return its RFID card."""
    resolved_payload = payload or VisitorPassCheckoutRequest()
    try:
        return await visitor_service.checkout_visitor_pass(
            session,
            pass_id=pass_id,
            payload=resolved_payload,
            principal=principal,
        )
    except (VisitorNotFoundError, VisitorConflictError, VisitorValidationError) as exc:
        raise _translate_visitor_error(exc) from exc


@router.post(
    "/ba-checks",
    response_model=BreathalyzerCheckResponse,
    status_code=status.HTTP_201_CREATED,
)
async def record_breathalyzer_check(
    payload: BreathalyzerCheckCreateRequest,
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
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
) -> BreathalyzerCheckResponse:
    """Record a Sentry Breathalyzer test and auto-suspend access on positive/refused BAC."""
    try:
        result = await visitor_service.record_breathalyzer_check(
            session,
            payload=payload,
            principal=principal,
        )
    except (VisitorNotFoundError, VisitorConflictError, VisitorValidationError) as exc:
        raise _translate_visitor_error(exc) from exc
    if result.auto_suspended_access and result.subject_identity_id is not None:
        await adms_orchestrator.sync_identity_to_authorized_devices(
            session,
            result.subject_identity_id,
        )
        await session.commit()
    return result


@router.get("/ba-checks", response_model=BreathalyzerRegisterResponse)
async def list_breathalyzer_checks(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
    gate_id: str | None = None,
    result: BreathalyzerResult | None = None,
    analyzer_serial_no: str | None = None,
    auto_suspended_only: bool = False,
    search: str | None = None,
    checked_from: datetime | None = None,
    checked_to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> BreathalyzerRegisterResponse:
    """List gate Breathalyzer register rows, summary counters, and per-gate tallies."""
    del principal
    return await visitor_service.list_breathalyzer_checks(
        session,
        gate_id=gate_id,
        result=result,
        analyzer_serial_no=analyzer_serial_no,
        auto_suspended_only=auto_suspended_only,
        search=search,
        checked_from=checked_from,
        checked_to=checked_to,
        limit=limit,
        offset=offset,
    )


@router.patch("/ba-checks/{ba_check_id}/remarks", response_model=BreathalyzerCheckResponse)
async def update_breathalyzer_check_remarks(
    ba_check_id: UUID,
    payload: BreathalyzerRemarksUpdateRequest,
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
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
) -> BreathalyzerCheckResponse:
    """Add or edit operational remarks on a saved Breathalyzer check row."""
    try:
        return await visitor_service.update_ba_check_notes(
            session,
            ba_check_id=ba_check_id,
            payload=payload,
            actor=principal,
        )
    except VisitorNotFoundError as exc:
        raise _translate_visitor_error(exc) from exc
