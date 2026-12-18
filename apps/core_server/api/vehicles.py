"""Vehicle registry, 3-tier compliance matrix, blacklist, and RTX 3050 ANPR endpoints."""

from datetime import date
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.api.biometrics import consume_pass_approver_ticket, get_approver_manager
from core_server.db import get_db_session
from core_server.security.approver_stamp import ApproverTicketManager
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    WorkstationNodePrincipal,
    get_current_principal,
    get_operator_or_edge_node,
    require_roles,
    require_roles_or_edge_node,
)
from core_server.services.policy_governance_service import PolicyGovernanceService
from core_server.services.vehicle_service import (
    InvalidPlateFormatError,
    VehicleConflictError,
    VehicleNotFoundError,
    VehicleService,
    VehicleValidationError,
)
from shared_contracts.enums import (
    ComplianceAlertTier,
    RoleCapabilityKey,
    SystemRole,
    VehicleStatus,
)
from shared_contracts.schemas import (
    AnprGateDecisionResponse,
    AnprScanEventRequest,
    VehicleBlacklistRequest,
    VehicleDetailResponse,
    VehicleDocumentsUpdateRequest,
    VehicleEnrollRequest,
)

router = APIRouter(prefix="/api/v1/vehicles", tags=["vehicles"])


def _get_vehicle_service(request: Request) -> VehicleService:
    return cast(VehicleService, request.app.state.vehicle_service)


def _get_policy_service(request: Request) -> PolicyGovernanceService | None:
    return cast(
        PolicyGovernanceService | None,
        getattr(request.app.state, "policy_governance_service", None),
    )


def _translate_vehicle_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, VehicleNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, VehicleConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, (VehicleValidationError, InvalidPlateFormatError)):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.post("", response_model=VehicleDetailResponse, status_code=status.HTTP_201_CREATED)
async def enroll_vehicle(
    payload: VehicleEnrollRequest,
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
    vehicle_service: Annotated[VehicleService, Depends(_get_vehicle_service)],
    policy_service: Annotated[PolicyGovernanceService | None, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> VehicleDetailResponse:
    """Enroll a vehicle (.C1/.C2) under an ACTIVE owner with live biometric ApprovalLineage."""
    if policy_service is not None:
        try:
            await policy_service.assert_role_capability(
                session,
                actor=principal,
                capability_key=RoleCapabilityKey.REGISTER_AND_UPDATE_VEHICLE,
            )
        except PermissionError as exc:
            raise _translate_vehicle_error(exc) from exc
    approver_stamp = await consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        return await vehicle_service.enroll_vehicle(
            session,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        VehicleNotFoundError,
        VehicleConflictError,
        VehicleValidationError,
    ) as exc:
        raise _translate_vehicle_error(exc) from exc


@router.get("", response_model=list[VehicleDetailResponse])
async def search_vehicles(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    vehicle_service: Annotated[VehicleService, Depends(_get_vehicle_service)],
    plate_number: str | None = None,
    vehicle_pass_code: str | None = None,
    owner_identity_id: UUID | None = None,
    alert_tier: ComplianceAlertTier | None = None,
    status_filter: Annotated[VehicleStatus | None, Query(alias="status")] = None,
    as_of_date: date | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[VehicleDetailResponse]:
    """Search enrolled vehicles by auto-normalized plate, .C pass code, owner, or alert tier."""
    del principal
    return await vehicle_service.search_vehicles(
        session,
        plate_number=plate_number,
        vehicle_pass_code=vehicle_pass_code,
        owner_identity_id=owner_identity_id,
        alert_tier=alert_tier,
        status=status_filter,
        as_of_date=as_of_date,
        limit=limit,
        offset=offset,
    )


@router.get("/{vehicle_id_or_plate}", response_model=VehicleDetailResponse)
async def get_vehicle(
    vehicle_id_or_plate: str,
    principal: Annotated[
        OperatorPrincipal | WorkstationNodePrincipal,
        Depends(get_operator_or_edge_node),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    vehicle_service: Annotated[VehicleService, Depends(_get_vehicle_service)],
    as_of_date: date | None = None,
) -> VehicleDetailResponse:
    """Fetch a vehicle by UUID, normalized plate number, or .C pass code."""
    del principal
    try:
        return await vehicle_service.get_vehicle(
            session,
            vehicle_id_or_plate,
            as_of_date=as_of_date,
        )
    except VehicleNotFoundError as exc:
        raise _translate_vehicle_error(exc) from exc


@router.patch("/{vehicle_id}/documents", response_model=VehicleDetailResponse)
async def update_vehicle_documents(
    vehicle_id: UUID,
    payload: VehicleDocumentsUpdateRequest,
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
    vehicle_service: Annotated[VehicleService, Depends(_get_vehicle_service)],
    policy_service: Annotated[PolicyGovernanceService | None, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> VehicleDetailResponse:
    """Renew RC/DL/Insurance/PUC/Permit dates while keeping created_approver_stamp immutable."""
    if policy_service is not None:
        try:
            await policy_service.assert_role_capability(
                session,
                actor=principal,
                capability_key=RoleCapabilityKey.REGISTER_AND_UPDATE_VEHICLE,
            )
        except PermissionError as exc:
            raise _translate_vehicle_error(exc) from exc
    approver_stamp = await consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        return await vehicle_service.update_documents(
            session,
            vehicle_id=vehicle_id,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        VehicleNotFoundError,
        VehicleConflictError,
        VehicleValidationError,
    ) as exc:
        raise _translate_vehicle_error(exc) from exc


@router.post("/{vehicle_id}/blacklist", response_model=VehicleDetailResponse)
async def blacklist_or_suspend_vehicle(
    vehicle_id: UUID,
    payload: VehicleBlacklistRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(get_approver_manager)],
    vehicle_service: Annotated[VehicleService, Depends(_get_vehicle_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> VehicleDetailResponse:
    """Blacklist, manually suspend, or reinstate a vehicle under biometric approval."""
    approver_stamp = await consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        return await vehicle_service.update_blacklist_status(
            session,
            vehicle_id=vehicle_id,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (VehicleNotFoundError, VehicleConflictError, VehicleValidationError) as exc:
        raise _translate_vehicle_error(exc) from exc


@router.post("/edge/anpr-event", response_model=AnprGateDecisionResponse)
async def ingest_edge_anpr_event(
    payload: AnprScanEventRequest,
    principal: Annotated[
        OperatorPrincipal | WorkstationNodePrincipal,
        Depends(
            require_roles_or_edge_node(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.GATE_SENTRY,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    vehicle_service: Annotated[VehicleService, Depends(_get_vehicle_service)],
) -> AnprGateDecisionResponse:
    """Evaluate Edge RTX 3050 ANPR / manual plate scan with 60s dedup and 55-inch TV banner."""
    del principal
    try:
        return await vehicle_service.process_anpr_scan(session, payload=payload)
    except InvalidPlateFormatError as exc:
        raise _translate_vehicle_error(exc) from exc
