"""AES-256-GCM biometric credential vault and ADMS sync batch endpoints."""

from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.models.visitor_rfid import VisitorPass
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
from core_server.services.biometric_vault_service import (
    BiometricVaultService,
    summarize_visitor_biometrics,
)
from core_server.services.identity_service import (
    IdentityConflictError,
    IdentityNotFoundError,
    IdentityValidationError,
)
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    AdmsBiometricSyncBatchesResponse,
    ApproverStampRecord,
    BiometricClearResponse,
    BiometricCredentialSummary,
    BiometricCredentialUpsertRequest,
)

router = APIRouter(prefix="/api/v1/biometrics", tags=["biometrics"])


def get_approver_manager(request: Request) -> ApproverTicketManager:
    """Resolve ApproverTicketManager from FastAPI application state."""
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _get_biometric_vault_service(request: Request) -> BiometricVaultService:
    return cast(BiometricVaultService, request.app.state.biometric_vault_service)


def _get_adms_orchestrator(request: Request) -> AdmsSyncOrchestrator:
    return cast(AdmsSyncOrchestrator, request.app.state.adms_sync_orchestrator)


async def consume_pass_approver_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord:
    """Validate and atomically consume a single-use Pass Gate Approver Ticket header."""
    if not ticket_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Missing X-Approver-Biometric-Ticket header for privileged biometric/pass action"
            ),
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


def _translate_biometric_error(exc: Exception) -> HTTPException:
    if isinstance(exc, IdentityNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, IdentityConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, IdentityValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.post("/identities/{identity_id}/credentials", response_model=BiometricCredentialSummary)
async def upsert_biometric_credential(
    identity_id: UUID,
    payload: BiometricCredentialUpsertRequest,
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
    vault_service: Annotated[BiometricVaultService, Depends(_get_biometric_vault_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> BiometricCredentialSummary:
    """Encrypt and store a face/fingerprint/reference photo bound to IdentityProfile."""
    approver_stamp = await consume_pass_approver_ticket(approver_manager, approver_ticket)
    try:
        result = await vault_service.upsert_credential(
            session,
            identity_id=identity_id,
            payload=payload,
            principal=principal,
            approver_stamp=approver_stamp,
        )
    except (IdentityNotFoundError, IdentityConflictError, IdentityValidationError) as exc:
        raise _translate_biometric_error(exc) from exc
    await adms_orchestrator.sync_identity_to_authorized_devices(session, identity_id)
    await session.commit()
    return result


@router.get(
    "/identities/{identity_id}/credentials",
    response_model=list[BiometricCredentialSummary],
)
async def list_biometric_credentials(
    identity_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    vault_service: Annotated[BiometricVaultService, Depends(_get_biometric_vault_service)],
) -> list[BiometricCredentialSummary]:
    """Return safe biometric credential metadata without leaking raw template strings."""
    del principal
    try:
        return await vault_service.get_credential_summary(session, identity_id)
    except IdentityNotFoundError as exc:
        raise _translate_biometric_error(exc) from exc


@router.get(
    "/identities/{identity_id}/photo",
)
async def get_identity_profile_photo(
    identity_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    vault_service: Annotated[BiometricVaultService, Depends(_get_biometric_vault_service)],
) -> Response:
    """Return decrypted profile/FRT photo bytes for UI inspection and pass card printing."""
    del principal
    try:
        raw_bytes, mime_type = await vault_service.get_decrypted_profile_photo(
            session,
            identity_id=identity_id,
        )
    except (IdentityNotFoundError, IdentityValidationError) as exc:
        raise _translate_biometric_error(exc) from exc
    return Response(
        content=raw_bytes,
        media_type=mime_type,
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/identities/{identity_id}/adms-sync-batches",
    response_model=AdmsBiometricSyncBatchesResponse,
)
async def get_adms_sync_batches(
    identity_id: UUID,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    vault_service: Annotated[BiometricVaultService, Depends(_get_biometric_vault_service)],
    starting_cmd_id: Annotated[int, Query(ge=1, le=2_147_483_647)] = 1,
    max_batch_bytes: Annotated[int, Query(ge=256, le=3_900_000)] = 2_000_000,
) -> AdmsBiometricSyncBatchesResponse:
    """Build paginated <4MB ZAM70-NF70VA-3.4.13 ADMS biometric upload command batches."""
    del principal
    try:
        return await vault_service.build_adms_sync_response(
            session,
            identity_id,
            starting_cmd_id=starting_cmd_id,
            max_batch_bytes=max_batch_bytes,
        )
    except (IdentityNotFoundError, IdentityValidationError) as exc:
        raise _translate_biometric_error(exc) from exc


@router.delete(
    "/identities/{identity_id}/credentials",
    response_model=BiometricClearResponse,
)
async def delete_biometric_credentials(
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
    vault_service: Annotated[BiometricVaultService, Depends(_get_biometric_vault_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    factor: Annotated[Literal["face", "fingerprint", "photo", "all"], Query()] = "all",
) -> BiometricClearResponse:
    """Clear stored Face/Finger/Photo credentials so pass holders can cleanly re-register."""
    try:
        device_pin, cleared_pairs = await vault_service.delete_credentials(
            session,
            identity_id=identity_id,
            principal=principal,
            factor=factor,
        )
    except (IdentityNotFoundError, IdentityValidationError) as exc:
        raise _translate_biometric_error(exc) from exc

    queued_delete_commands = await adms_orchestrator.enqueue_clear_biometric_commands(
        session,
        identity_id=identity_id,
        device_pin=device_pin,
        cleared_pairs=cleared_pairs,
        desk_only=False,
    )
    await session.commit()
    return BiometricClearResponse(
        subject_id=identity_id,
        device_pin=device_pin,
        cleared_count=len(cleared_pairs),
        cleared_kinds=[k for k, _ in cleared_pairs],
        queued_delete_commands=queued_delete_commands,
    )


@router.get(
    "/visitors/{visitor_pass_id}/credentials",
    response_model=list[BiometricCredentialSummary],
)
async def list_visitor_biometric_credentials(
    visitor_pass_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    vault_service: Annotated[BiometricVaultService, Depends(_get_biometric_vault_service)],
) -> list[BiometricCredentialSummary]:
    """Return safe biometric credential summaries captured on a VisitorPass."""
    del principal
    from sqlalchemy import select

    visitor_pass = (
        await session.execute(select(VisitorPass).where(VisitorPass.id == visitor_pass_id).limit(1))
    ).scalar_one_or_none()
    if visitor_pass is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Visitor pass {visitor_pass_id} not found",
        )
    _, _, summaries = summarize_visitor_biometrics(vault_service._vault, visitor_pass)
    return summaries


@router.delete(
    "/visitors/{visitor_pass_id}/credentials",
    response_model=BiometricClearResponse,
)
async def delete_visitor_biometric_credentials(
    visitor_pass_id: UUID,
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
    vault_service: Annotated[BiometricVaultService, Depends(_get_biometric_vault_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    factor: Annotated[Literal["face", "fingerprint", "photo", "all"], Query()] = "all",
) -> BiometricClearResponse:
    """Clear stored Face/Finger templates on a VisitorPass so they can be re-captured."""
    try:
        device_pin, cleared_pairs = await vault_service.delete_visitor_credentials(
            session,
            visitor_pass_id=visitor_pass_id,
            principal=principal,
            factor=factor,
        )
    except (IdentityNotFoundError, IdentityValidationError) as exc:
        raise _translate_biometric_error(exc) from exc

    queued_delete_commands = await adms_orchestrator.enqueue_clear_biometric_commands(
        session,
        identity_id=None,
        device_pin=device_pin,
        cleared_pairs=cleared_pairs,
        desk_only=False,
    )
    await session.commit()
    return BiometricClearResponse(
        subject_id=visitor_pass_id,
        device_pin=device_pin,
        cleared_count=len(cleared_pairs),
        cleared_kinds=[k for k, _ in cleared_pairs],
        queued_delete_commands=queued_delete_commands,
    )
