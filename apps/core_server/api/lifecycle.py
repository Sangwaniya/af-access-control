"""Identity lifecycle, cascading revocation, expiry sweep, and QR sticky-slip API routes."""

from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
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
from core_server.security.qr_slip_signer import InvalidQrSlipError
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.identity_service import (
    IdentityConflictError,
    IdentityNotFoundError,
    IdentityValidationError,
)
from core_server.services.lifecycle_service import LifecycleService
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    ApproverStampRecord,
    BatchQrRenewRequest,
    BatchQrRenewResponse,
    CascadingStatusChangeResponse,
    ExpirySweepRequest,
    ExpirySweepResponse,
    IdentityDetailResponse,
    IdentityStatusChangeRequest,
    QrStickySlipResolveRequest,
    QrStickySlipResponse,
)

router = APIRouter(prefix="/api/v1/lifecycle", tags=["lifecycle"])


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _get_lifecycle_service(request: Request) -> LifecycleService:
    return cast(LifecycleService, request.app.state.lifecycle_service)


def _get_adms_orchestrator(request: Request) -> AdmsSyncOrchestrator:
    return cast(AdmsSyncOrchestrator, request.app.state.adms_sync_orchestrator)


async def _consume_pass_approver_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord:
    if not ticket_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing X-Approver-Biometric-Ticket header for privileged lifecycle operation",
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


def _translate_lifecycle_error(exc: Exception) -> HTTPException:
    if isinstance(exc, IdentityNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, IdentityConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, InvalidQrSlipError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if isinstance(exc, IdentityValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.post("/identities/{identity_id}/status", response_model=CascadingStatusChangeResponse)
async def change_identity_status(
    identity_id: UUID,
    payload: IdentityStatusChangeRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    lifecycle_service: Annotated[LifecycleService, Depends(_get_lifecycle_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> CascadingStatusChangeResponse:
    """Suspend, post-out, soft-delete, or reinstate an identity with cascading guards."""
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        result = await lifecycle_service.change_identity_status(
            session,
            identity_id=identity_id,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (IdentityNotFoundError, IdentityConflictError, IdentityValidationError) as exc:
        raise _translate_lifecycle_error(exc) from exc
    await adms_orchestrator.sync_identity_to_authorized_devices(session, result.target_identity_id)
    for child in result.cascaded_children:
        await adms_orchestrator.sync_identity_to_authorized_devices(session, child.identity_id)
    await session.commit()
    return result


@router.delete(
    "/identities/{servant_id}/sponsors/{sponsor_id}",
    response_model=CascadingStatusChangeResponse,
)
async def remove_servant_sponsor_link(
    servant_id: UUID,
    sponsor_id: UUID,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    lifecycle_service: Annotated[LifecycleService, Depends(_get_lifecycle_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> CascadingStatusChangeResponse:
    """Unlink one sponsor from a domestic servant while guarding multi-employer passes."""
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        result = await lifecycle_service.remove_servant_sponsor_link(
            session,
            servant_id=servant_id,
            sponsor_id=sponsor_id,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (IdentityNotFoundError, IdentityConflictError, IdentityValidationError) as exc:
        raise _translate_lifecycle_error(exc) from exc
    if result.new_status != result.previous_status or result.edge_directives:
        await adms_orchestrator.sync_identity_to_authorized_devices(session, servant_id)
        await session.commit()
    return result


@router.post("/sweep-expired", response_model=ExpirySweepResponse)
async def sweep_expired_passes(
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    lifecycle_service: Annotated[LifecycleService, Depends(_get_lifecycle_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    payload: ExpirySweepRequest | None = None,
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> ExpirySweepResponse:
    """Sweep expired passes to SOFT_DELETED and expired provisional PVs to SUSPENDED."""
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    resolved_payload = payload or ExpirySweepRequest()
    result = await lifecycle_service.run_expiry_and_pv_sweep(
        session,
        as_of_date=resolved_payload.as_of_date,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        approver_stamp=approver_stamp,
    )
    affected_codes = list(
        dict.fromkeys([*result.soft_deleted_pass_codes, *result.pv_expired_pass_codes])
    )
    if affected_codes:
        affected_ids = (
            (
                await session.execute(
                    select(IdentityProfile.id).where(
                        IdentityProfile.display_pass_code.in_(affected_codes)
                    )
                )
            )
            .scalars()
            .all()
        )
        for uid in affected_ids:
            await adms_orchestrator.sync_identity_to_authorized_devices(session, uid)
        await session.commit()
    return result


@router.get("/identities/{identity_id}/qr-slip", response_model=QrStickySlipResponse)
async def get_qr_sticky_slip(
    identity_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    lifecycle_service: Annotated[LifecycleService, Depends(_get_lifecycle_service)],
) -> QrStickySlipResponse:
    """Issue the signed offline QR sticky-slip token for card-back printing."""
    del principal
    try:
        return await lifecycle_service.issue_qr_slip(session, identity_id=identity_id)
    except (IdentityNotFoundError, IdentityValidationError) as exc:
        raise _translate_lifecycle_error(exc) from exc


@router.post("/identities/{identity_id}/qr-slip/rotate", response_model=QrStickySlipResponse)
async def rotate_qr_sticky_slip(
    identity_id: UUID,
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
    lifecycle_service: Annotated[LifecycleService, Depends(_get_lifecycle_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> QrStickySlipResponse:
    """Increment qr_slip_version to invalidate lost stickers and issue a replacement slip."""
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        return await lifecycle_service.rotate_qr_slip(
            session,
            identity_id=identity_id,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (IdentityNotFoundError, IdentityValidationError) as exc:
        raise _translate_lifecycle_error(exc) from exc


@router.post("/qr-slip/resolve", response_model=IdentityDetailResponse)
async def resolve_qr_sticky_slip(
    payload: QrStickySlipResolveRequest,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    lifecycle_service: Annotated[LifecycleService, Depends(_get_lifecycle_service)],
) -> IdentityDetailResponse:
    """Verify an offline QR sticky-slip token and return the live IdentityDetailResponse."""
    del principal
    try:
        return await lifecycle_service.resolve_qr_slip(session, qr_token=payload.qr_token)
    except (InvalidQrSlipError, IdentityNotFoundError) as exc:
        raise _translate_lifecycle_error(exc) from exc


@router.post("/batch-renew", response_model=BatchQrRenewResponse)
async def batch_renew_passes(
    payload: BatchQrRenewRequest,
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
    lifecycle_service: Annotated[LifecycleService, Depends(_get_lifecycle_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> BatchQrRenewResponse:
    """Atomically renew up to 100 passes under a single live biometric Approver Ticket."""
    approver_stamp = await _consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        result = await lifecycle_service.batch_renew_passes(
            session,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (
        InvalidQrSlipError,
        IdentityNotFoundError,
        IdentityConflictError,
        IdentityValidationError,
    ) as exc:
        raise _translate_lifecycle_error(exc) from exc
    if result.renewed_pass_codes:
        renewed_ids = (
            (
                await session.execute(
                    select(IdentityProfile.id).where(
                        IdentityProfile.display_pass_code.in_(result.renewed_pass_codes)
                    )
                )
            )
            .scalars()
            .all()
        )
        for uid in renewed_ids:
            await adms_orchestrator.sync_identity_to_authorized_devices(session, uid)
        await session.commit()
    return result
