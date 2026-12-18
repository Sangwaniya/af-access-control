"""360-degree identity enrollment, Pass Gate auto-IN, lineage, and gate-access endpoints."""

from typing import Annotated, Literal, cast
from uuid import UUID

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
    OperatorPrincipal,
    get_current_principal,
    require_roles,
)
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.identity_document_service import (
    IdentityDocumentNotFoundError,
    IdentityDocumentService,
)
from core_server.services.identity_service import (
    IdentityConflictError,
    IdentityNotFoundError,
    IdentityService,
    IdentityValidationError,
)
from core_server.services.policy_governance_service import (
    PolicyGovernanceService,
    capability_for_enrollment_module,
)
from core_server.services.vehicle_service import (
    InvalidPlateFormatError,
    VehicleConflictError,
    VehicleNotFoundError,
    VehicleService,
    VehicleValidationError,
)
from shared_contracts.enums import (
    EnrollmentModule,
    IdentityStatus,
    PresenceState,
    RoleCapabilityKey,
    StationCategory,
    SystemRole,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    ActivateStudentBiometricsRequest,
    AddSponsorRequest,
    ApproverStampRecord,
    GatePermissionsSyncPlanResponse,
    GatePermissionsUpdateRequest,
    IdentityDetailResponse,
    IdentityDocumentSummaryResponse,
    IdentityDocumentUploadRequest,
    IdentityEnrollRequest,
    IdentityRenewRequest,
    IdentityUpdateRequest,
    LinkSpouseRequest,
    SchoolEnrollRequest,
    SchoolEnrollResponse,
    VehicleEnrollRequest,
)

router = APIRouter(prefix="/api/v1/identities", tags=["identities"])


def _get_document_service(request: Request) -> IdentityDocumentService:
    return cast(IdentityDocumentService, request.app.state.identity_document_service)


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _get_identity_service(request: Request) -> IdentityService:
    return cast(IdentityService, request.app.state.identity_service)


def _get_adms_orchestrator(request: Request) -> AdmsSyncOrchestrator:
    return cast(AdmsSyncOrchestrator, request.app.state.adms_sync_orchestrator)


def _get_policy_service(request: Request) -> PolicyGovernanceService | None:
    return cast(
        PolicyGovernanceService | None,
        getattr(request.app.state, "policy_governance_service", None),
    )


def _get_vehicle_service(request: Request) -> VehicleService | None:
    return cast(
        VehicleService | None,
        getattr(request.app.state, "vehicle_service", None),
    )


async def _assert_capability_or_403(
    session: AsyncSession,
    policy_service: PolicyGovernanceService | None,
    *,
    principal: OperatorPrincipal,
    capability_key: RoleCapabilityKey,
) -> None:
    if policy_service is None:
        return
    try:
        await policy_service.assert_role_capability(
            session,
            actor=principal,
            capability_key=capability_key,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


async def _assert_enrollment_allowed_or_403(
    session: AsyncSession,
    policy_service: PolicyGovernanceService | None,
    *,
    principal: OperatorPrincipal,
    payload: IdentityEnrollRequest,
) -> None:
    if policy_service is None:
        return
    try:
        await policy_service.assert_enrollment_allowed(
            session,
            actor=principal,
            module=payload.enrollment_module,
            category=payload.category,
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


async def _consume_pass_approver_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord:
    if not ticket_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing X-Approver-Biometric-Ticket header for privileged pass operation",
        )
    try:
        return await approver_manager.consume_ticket(
            ticket_header,
            expected_action=APPROVER_ACTION_PASS,
        )
    except TicketReplayError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (TicketValidationError, ApproverBiometricError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


def _translate_identity_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, IdentityNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, IdentityConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, IdentityValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, VehicleNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, VehicleConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, (InvalidPlateFormatError, VehicleValidationError)):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.post("", response_model=IdentityDetailResponse, status_code=status.HTTP_201_CREATED)
async def enroll_identity(
    payload: IdentityEnrollRequest,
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
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    policy_service: Annotated[PolicyGovernanceService | None, Depends(_get_policy_service)],
    vehicle_service: Annotated[VehicleService | None, Depends(_get_vehicle_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> IdentityDetailResponse:
    """Enroll an identity and any attached vehicles atomically under biometric approval."""
    await _assert_enrollment_allowed_or_403(
        session,
        policy_service,
        principal=principal,
        payload=payload,
    )
    if payload.attached_vehicles:
        await _assert_capability_or_403(
            session,
            policy_service,
            principal=principal,
            capability_key=RoleCapabilityKey.REGISTER_AND_UPDATE_VEHICLE,
        )
        if vehicle_service is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Vehicle service is unavailable for combined pass + vehicle enrollment",
            )
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    has_attached = bool(payload.attached_vehicles)
    try:
        result = await identity_service.enroll_identity(
            session,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
            commit=not has_attached,
        )
        if has_attached and vehicle_service is not None:
            for attached in payload.attached_vehicles:
                veh_req = VehicleEnrollRequest(
                    owner_identity_id=result.id,
                    **attached.model_dump(),
                )
                await vehicle_service.enroll_vehicle(
                    session,
                    payload=veh_req,
                    principal=principal,
                    approver_stamp=approver_stamp,
                    commit=False,
                )
    except (
        PermissionError,
        IdentityNotFoundError,
        IdentityConflictError,
        IdentityValidationError,
        VehicleNotFoundError,
        VehicleConflictError,
        InvalidPlateFormatError,
        VehicleValidationError,
    ) as exc:
        if has_attached:
            await session.rollback()
        raise _translate_identity_error(exc) from exc
    if result.device_pin is not None:
        await adms_orchestrator.sync_identity_to_authorized_devices(session, result.id)
    if result.device_pin is not None or has_attached:
        await session.commit()
    return result


@router.post(
    "/school-enroll",
    response_model=SchoolEnrollResponse,
    status_code=status.HTTP_201_CREATED,
)
async def enroll_school_batch(
    payload: SchoolEnrollRequest,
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
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    policy_service: Annotated[PolicyGovernanceService | None, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> SchoolEnrollResponse:
    """Enroll a dormant school student together with 1+ biometric guardian passes."""
    await _assert_capability_or_403(
        session,
        policy_service,
        principal=principal,
        capability_key=RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL,
    )
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        result = await identity_service.enroll_school_batch(
            session,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        IdentityNotFoundError,
        IdentityConflictError,
        IdentityValidationError,
    ) as exc:
        raise _translate_identity_error(exc) from exc
    if result.student.device_pin is not None:
        await adms_orchestrator.sync_identity_to_authorized_devices(session, result.student.id)
    for guardian in result.guardians:
        await adms_orchestrator.sync_identity_to_authorized_devices(session, guardian.id)
    await session.commit()
    return result


@router.post(
    "/students/{student_id}/activate-biometrics",
    response_model=IdentityDetailResponse,
)
async def activate_student_biometrics(
    student_id: UUID,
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
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    policy_service: Annotated[PolicyGovernanceService | None, Depends(_get_policy_service)],
    payload: ActivateStudentBiometricsRequest | None = None,
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> IdentityDetailResponse:
    """Allocate a hardware device_pin to a previously dormant school student."""
    await _assert_capability_or_403(
        session,
        policy_service,
        principal=principal,
        capability_key=RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL,
    )
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    resolved_payload = payload or ActivateStudentBiometricsRequest()
    try:
        result = await identity_service.activate_student_biometrics(
            session,
            student_id=student_id,
            payload=resolved_payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        IdentityNotFoundError,
        IdentityConflictError,
        IdentityValidationError,
    ) as exc:
        raise _translate_identity_error(exc) from exc
    await adms_orchestrator.sync_identity_to_authorized_devices(session, result.id)
    await session.commit()
    return result


@router.get("", response_model=list[IdentityDetailResponse])
async def search_identities(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    search_text: str | None = None,
    display_pass_code: str | None = None,
    service_or_emp_no: str | None = None,
    full_name: str | None = None,
    unit_or_org: str | None = None,
    residency_type: str | None = None,
    category: StationCategory | None = None,
    status_filter: Annotated[IdentityStatus | None, Query(alias="status")] = None,
    presence_state: PresenceState | None = None,
    enrollment_module: EnrollmentModule | None = None,
    sort_by: Literal["recent_added", "recent_updated", "pass_code", "expiry_soon"] = "recent_added",
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[IdentityDetailResponse]:
    """Search enrolled identities with full ApprovalLineage and gate permissions."""
    del principal
    return await identity_service.search_identities(
        session,
        search_text=search_text,
        display_pass_code=display_pass_code,
        service_or_emp_no=service_or_emp_no,
        full_name=full_name,
        unit_or_org=unit_or_org,
        residency_type=residency_type,
        category=category,
        status=status_filter,
        presence_state=presence_state,
        enrollment_module=enrollment_module,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )


@router.get("/{identity_id}", response_model=IdentityDetailResponse)
async def get_identity(
    identity_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
) -> IdentityDetailResponse:
    """Retrieve a single identity profile with permanent ApprovalLineage and gate permissions."""
    del principal
    try:
        return await identity_service.get_identity(session, identity_id)
    except IdentityNotFoundError as exc:
        raise _translate_identity_error(exc) from exc


@router.post("/{identity_id}/renew", response_model=IdentityDetailResponse)
async def renew_identity(
    identity_id: UUID,
    payload: IdentityRenewRequest,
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
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    policy_service: Annotated[PolicyGovernanceService | None, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> IdentityDetailResponse:
    """Extend pass validity under fresh biometric approval while keeping created lineage."""
    try:
        existing_identity = await identity_service.get_identity(session, identity_id)
    except IdentityNotFoundError as exc:
        raise _translate_identity_error(exc) from exc
    await _assert_capability_or_403(
        session,
        policy_service,
        principal=principal,
        capability_key=capability_for_enrollment_module(existing_identity.enrollment_module),
    )
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        result = await identity_service.renew_identity(
            session,
            identity_id=identity_id,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        IdentityNotFoundError,
        IdentityConflictError,
        IdentityValidationError,
    ) as exc:
        raise _translate_identity_error(exc) from exc
    if result.device_pin is not None:
        await adms_orchestrator.sync_identity_to_authorized_devices(session, result.id)
        await session.commit()
    return result


@router.put("/{identity_id}/gate-permissions", response_model=GatePermissionsSyncPlanResponse)
async def update_gate_permissions(
    identity_id: UUID,
    payload: GatePermissionsUpdateRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> GatePermissionsSyncPlanResponse:
    """Update per-identity Gate x Time-Window rules and return ADMS USERINFO sync plan."""
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        result = await identity_service.update_gate_permissions(
            session,
            identity_id=identity_id,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (IdentityNotFoundError, IdentityConflictError, IdentityValidationError) as exc:
        raise _translate_identity_error(exc) from exc
    if result.device_pin is not None:
        await adms_orchestrator.sync_identity_to_authorized_devices(
            session,
            identity_id,
            removed_gate_ids=result.gates_to_delete_userinfo,
        )
        await session.commit()
    return result


@router.post("/{servant_id}/sponsors", response_model=IdentityDetailResponse)
async def add_servant_sponsor(
    servant_id: UUID,
    payload: AddSponsorRequest,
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
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    policy_service: Annotated[PolicyGovernanceService | None, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> IdentityDetailResponse:
    """Attach an additional active quarter sponsor to an existing domestic servant."""
    await _assert_capability_or_403(
        session,
        policy_service,
        principal=principal,
        capability_key=RoleCapabilityKey.ENROLL_DEPENDENT_AND_DOMESTIC,
    )
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        return await identity_service.add_servant_sponsor(
            session,
            servant_id=servant_id,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        IdentityNotFoundError,
        IdentityConflictError,
        IdentityValidationError,
    ) as exc:
        raise _translate_identity_error(exc) from exc


@router.patch("/{identity_id}", response_model=IdentityDetailResponse)
async def update_identity_profile(
    identity_id: UUID,
    payload: IdentityUpdateRequest,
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
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> IdentityDetailResponse:
    """Update mutable identity profile fields under biometric approver verification."""
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        result = await identity_service.update_identity_profile(
            session,
            identity_id=identity_id,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        IdentityNotFoundError,
        IdentityConflictError,
        IdentityValidationError,
    ) as exc:
        raise _translate_identity_error(exc) from exc
    if result.device_pin is not None:
        await adms_orchestrator.sync_identity_to_authorized_devices(session, result.id)
        await session.commit()
    return result


@router.post("/{identity_id}/link-spouse", response_model=IdentityDetailResponse)
async def link_mutual_spouses(
    identity_id: UUID,
    payload: LinkSpouseRequest,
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
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    policy_service: Annotated[PolicyGovernanceService | None, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> IdentityDetailResponse:
    """Link two active identities as mutual spouses under biometric approval."""
    await _assert_capability_or_403(
        session,
        policy_service,
        principal=principal,
        capability_key=RoleCapabilityKey.ENROLL_DEPENDENT_AND_DOMESTIC,
    )
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        return await identity_service.link_mutual_spouses(
            session,
            primary_identity_id=identity_id,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        PermissionError,
        IdentityNotFoundError,
        IdentityConflictError,
        IdentityValidationError,
    ) as exc:
        raise _translate_identity_error(exc) from exc


@router.get("/{identity_id}/documents", response_model=list[IdentityDocumentSummaryResponse])
async def list_identity_documents(
    identity_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    document_service: Annotated[IdentityDocumentService, Depends(_get_document_service)],
) -> list[IdentityDocumentSummaryResponse]:
    """List encrypted supporting verification documents attached to a pass holder."""
    del principal
    try:
        return await document_service.list_documents(session, identity_id)
    except IdentityNotFoundError as exc:
        raise _translate_identity_error(exc) from exc


@router.post(
    "/{identity_id}/documents",
    response_model=IdentityDocumentSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_identity_document(
    identity_id: UUID,
    payload: IdentityDocumentUploadRequest,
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
    document_service: Annotated[IdentityDocumentService, Depends(_get_document_service)],
) -> IdentityDocumentSummaryResponse:
    """Encrypt and attach a scanned or uploaded supporting verification document."""
    try:
        return await document_service.upload_document(
            session,
            identity_id=identity_id,
            payload=payload,
            principal=principal,
        )
    except (IdentityNotFoundError, IdentityValidationError) as exc:
        raise _translate_identity_error(exc) from exc


@router.get("/{identity_id}/documents/{document_id}/content")
async def download_identity_document_content(
    identity_id: UUID,
    document_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    document_service: Annotated[IdentityDocumentService, Depends(_get_document_service)],
) -> Response:
    """Decrypt and stream a supporting verification document inline for offline preview."""
    del principal
    try:
        row, raw_bytes = await document_service.get_document_content(
            session,
            identity_id=identity_id,
            document_id=document_id,
        )
    except IdentityDocumentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IdentityValidationError as exc:
        raise _translate_identity_error(exc) from exc

    safe_filename = row.original_filename.replace('"', "").replace("\n", "").replace("\r", "")
    return Response(
        content=raw_bytes,
        media_type=row.mime_type,
        headers={
            "Content-Disposition": f'inline; filename="{safe_filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.delete("/{identity_id}/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_identity_document(
    identity_id: UUID,
    document_id: UUID,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    document_service: Annotated[IdentityDocumentService, Depends(_get_document_service)],
) -> Response:
    """Remove an uploaded supporting verification document with forensic audit."""
    try:
        await document_service.delete_document(
            session,
            identity_id=identity_id,
            document_id=document_id,
            principal=principal,
        )
    except IdentityDocumentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IdentityNotFoundError as exc:
        raise _translate_identity_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
