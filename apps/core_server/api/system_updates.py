"""API routes for Ed25519 .afspkg station upgrades, rollbacks, edge rollout & CycloneDX SBOM."""

from __future__ import annotations

from typing import Annotated, cast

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
    WorkstationNodePrincipal,
    get_current_principal,
    require_edge_node,
    require_roles,
)
from core_server.services.edge_sync_service import EdgeSyncForbiddenError, EdgeSyncService
from core_server.services.sbom_compliance_service import SbomComplianceService
from core_server.services.usb_update_service import (
    UpdateConflictError,
    UpdateNotFoundError,
    UpdateVerificationError,
    UsbUpdateService,
)
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_POLICY_GOVERNANCE,
    APPROVER_ACTION_SYSTEM_UPGRADE,
    ActiveReleaseInfoResponse,
    AfspkgInspectionResponse,
    AfspkgInspectRequest,
    ApproverStampRecord,
    CycloneDxSbomResponse,
    EdgeTargetReleaseResponse,
    ReleaseApplyRequest,
    ReleaseApplyResponse,
    ReleaseRollbackRequest,
    SoftwareReleaseRecordResponse,
)

router = APIRouter(prefix="/api/v1/system-updates", tags=["system-updates"])


def _get_usb_update_service(request: Request) -> UsbUpdateService:
    return cast(UsbUpdateService, request.app.state.usb_update_service)


def _get_sbom_service(request: Request) -> SbomComplianceService:
    return cast(SbomComplianceService, request.app.state.sbom_compliance_service)


def _get_edge_sync_service(request: Request) -> EdgeSyncService:
    return cast(EdgeSyncService, request.app.state.edge_sync_service)


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


async def _consume_required_upgrade_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord:
    if not ticket_header or not ticket_header.strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="X-Approver-Biometric-Ticket header is required for software upgrade/rollback",
        )
    try:
        return await approver_manager.consume_ticket_any(
            ticket_header,
            (
                APPROVER_ACTION_SYSTEM_UPGRADE,
                APPROVER_ACTION_POLICY_GOVERNANCE,
            ),
        )
    except TicketReplayError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (TicketValidationError, ApproverBiometricError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


def _translate_update_error(exc: Exception) -> HTTPException:
    if isinstance(exc, EdgeSyncForbiddenError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, UpdateNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, UpdateConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, UpdateVerificationError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.get("/active", response_model=ActiveReleaseInfoResponse)
async def get_active_release(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    usb_update_service: Annotated[UsbUpdateService, Depends(_get_usb_update_service)],
) -> ActiveReleaseInfoResponse:
    """Return currently active ML110 software release and pinned Ed25519 key fingerprint."""
    del principal
    return await usb_update_service.get_active_release_info(session)


@router.get("/history", response_model=list[SoftwareReleaseRecordResponse])
async def list_release_history(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    usb_update_service: Annotated[UsbUpdateService, Depends(_get_usb_update_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> list[SoftwareReleaseRecordResponse]:
    """List verified, activated, failed, or rolled-back .afspkg deployments."""
    del principal
    return await usb_update_service.list_releases(session, limit=limit)


@router.post("/inspect", response_model=AfspkgInspectionResponse)
async def inspect_signed_afspkg(
    payload: AfspkgInspectRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    usb_update_service: Annotated[UsbUpdateService, Depends(_get_usb_update_service)],
) -> AfspkgInspectionResponse:
    """Verify Ed25519 signature, SHA-256 digest, tar safety, and version compatibility."""
    del principal
    try:
        pkg_bytes = usb_update_service.decode_package_b64(payload.package_b64)
        return await usb_update_service.inspect_afspkg_bytes(
            session,
            filename=payload.filename,
            package_bytes=pkg_bytes,
        )
    except UpdateVerificationError as exc:
        raise _translate_update_error(exc) from exc


@router.post("/apply", response_model=ReleaseApplyResponse)
async def apply_signed_afspkg(
    payload: ReleaseApplyRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    usb_update_service: Annotated[UsbUpdateService, Depends(_get_usb_update_service)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> ReleaseApplyResponse:
    """Apply an Ed25519-signed .afspkg release after snapshot & live atomic smoke checks."""
    approver_stamp = await _consume_required_upgrade_ticket(approver_manager, approver_ticket)
    try:
        pkg_bytes = usb_update_service.decode_package_b64(payload.package_b64)
        return await usb_update_service.apply_signed_afspkg(
            session,
            filename=payload.filename,
            package_bytes=pkg_bytes,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            actor_id=principal.id,
            approver_stamp=approver_stamp,
            simulate_smoke_probe_fail=payload.simulate_smoke_probe_fail,
        )
    except (UpdateVerificationError, UpdateConflictError) as exc:
        raise _translate_update_error(exc) from exc


@router.post("/rollback", response_model=ActiveReleaseInfoResponse)
async def rollback_active_release(
    payload: ReleaseRollbackRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    usb_update_service: Annotated[UsbUpdateService, Depends(_get_usb_update_service)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> ActiveReleaseInfoResponse:
    """Explicitly roll back active station release to the previous verified version."""
    approver_stamp = await _consume_required_upgrade_ticket(approver_manager, approver_ticket)
    try:
        return await usb_update_service.rollback_to_previous_release(
            session,
            reason=payload.reason,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            actor_id=principal.id,
            approver_stamp=approver_stamp,
        )
    except UpdateConflictError as exc:
        raise _translate_update_error(exc) from exc


@router.get("/edge/target-release", response_model=EdgeTargetReleaseResponse)
async def get_edge_target_release(
    principal: Annotated[WorkstationNodePrincipal, Depends(require_edge_node)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
    usb_update_service: Annotated[UsbUpdateService, Depends(_get_usb_update_service)],
    current_version: Annotated[str | None, Query(max_length=64)] = None,
) -> EdgeTargetReleaseResponse:
    """Report target LAN release version and download URL to an enabled edge workstation."""
    try:
        await edge_sync_service.verify_enabled_node(session, principal)
    except EdgeSyncForbiddenError as exc:
        raise _translate_update_error(exc) from exc
    return await usb_update_service.get_edge_target_release(
        session,
        workstation_current_version=current_version,
    )


@router.get("/edge/download-afspkg/{version}")
async def download_staged_afspkg_for_edge(
    version: str,
    principal: Annotated[WorkstationNodePrincipal, Depends(require_edge_node)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
    usb_update_service: Annotated[UsbUpdateService, Depends(_get_usb_update_service)],
) -> Response:
    """Stream staged Ed25519-signed .afspkg bytes to an authenticated edge workstation."""
    try:
        await edge_sync_service.verify_enabled_node(session, principal)
        record, raw_bytes = await usb_update_service.read_staged_afspkg_bytes(
            session,
            version=version,
        )
    except (EdgeSyncForbiddenError, UpdateNotFoundError) as exc:
        raise _translate_update_error(exc) from exc

    return Response(
        content=raw_bytes,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="afs-sulur-{record.version}.afspkg"',
            "X-Release-Sha256": record.package_sha256,
        },
    )


@router.get("/compliance/sbom.json", response_model=CycloneDxSbomResponse)
async def export_cyclonedx_sbom(
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.COMMAND_VIEWER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    usb_update_service: Annotated[UsbUpdateService, Depends(_get_usb_update_service)],
    sbom_service: Annotated[SbomComplianceService, Depends(_get_sbom_service)],
) -> CycloneDxSbomResponse:
    """Generate offline CycloneDX 1.5 Software Bill of Materials & compliance report."""
    del principal
    active_version = await usb_update_service.resolve_active_version(session)
    return await sbom_service.generate_sbom(
        session,
        active_software_version=active_version,
    )
