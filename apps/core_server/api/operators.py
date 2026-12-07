"""Verifying Officer and system operator management + FRT biometric enrollment endpoints."""

from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.models.operator_biometric import OperatorBiometricCredential
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    hash_password,
    require_roles,
)
from core_server.services.adms_sync_orchestrator import (
    AdmsConflictError,
    AdmsDeviceNotFoundError,
    AdmsIdentityNotFoundError,
    AdmsSyncOrchestrator,
    AdmsValidationError,
    _format_operator_userinfo_command,
)
from core_server.services.audit_service import AuditService
from core_server.services.biometric_vault_service import BiometricVaultService
from core_server.services.dual_id_allocator import DualIdAllocator
from core_server.services.identity_service import IdentityNotFoundError, IdentityValidationError
from shared_contracts.enums import (
    AdmsCommandVerb,
    BiometricCredentialKind,
    DeviceOperationalMode,
    SystemRole,
)
from shared_contracts.schemas import (
    BiometricClearResponse,
    CancelRemoteEnrollRequest,
    CancelRemoteEnrollResponse,
    OperatorBiometricCredentialSummary,
    OperatorCreateRequest,
    OperatorDetailResponse,
    OperatorTriggerEnrollRequest,
    TriggerRemoteEnrollResponse,
)

router = APIRouter(prefix="/api/v1/operators", tags=["operators"])


def _get_allocator(request: Request) -> DualIdAllocator:
    return cast(DualIdAllocator, request.app.state.dual_id_allocator)


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


def _get_orchestrator(request: Request) -> AdmsSyncOrchestrator:
    return cast(AdmsSyncOrchestrator, request.app.state.adms_sync_orchestrator)


def _get_biometric_vault_service(request: Request) -> BiometricVaultService:
    return cast(BiometricVaultService, request.app.state.biometric_vault_service)


def _to_operator_detail(
    operator: SystemOperator,
    creds: list[OperatorBiometricCredential],
) -> OperatorDetailResponse:
    summaries = [OperatorBiometricCredentialSummary.model_validate(c) for c in creds]
    kinds = {c.credential_kind for c in creds}
    face_enrolled = bool(
        kinds
        & {
            BiometricCredentialKind.VISIBLE_FACE_BIODATA,
            BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
        }
    )
    fingerprint_enrolled = BiometricCredentialKind.FINGERPRINT_TMP in kinds
    return OperatorDetailResponse(
        id=operator.id,
        service_no=operator.service_no,
        rank=operator.rank,
        full_name=operator.full_name,
        role=operator.role,
        can_approve_passes=operator.can_approve_passes,
        device_pin=operator.device_pin,
        is_active=operator.is_active,
        face_enrolled=face_enrolled,
        fingerprint_enrolled=fingerprint_enrolled,
        biometric_count=len(summaries),
        credentials=summaries,
        created_at=operator.created_at,
    )


async def _get_operator_or_404(session: AsyncSession, operator_id: UUID) -> SystemOperator:
    operator = (
        await session.execute(
            select(SystemOperator).where(SystemOperator.id == operator_id).limit(1)
        )
    ).scalar_one_or_none()
    if operator is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Operator {operator_id} not found",
        )
    return operator


@router.get("", response_model=list[OperatorDetailResponse])
async def list_operators(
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
    approvers_only: bool = False,
) -> list[OperatorDetailResponse]:
    """List operators and Verifying Officers with their FRT Face/Finger status."""
    del principal
    stmt = select(SystemOperator).order_by(
        SystemOperator.can_approve_passes.desc(),
        SystemOperator.service_no.asc(),
    )
    if approvers_only:
        stmt = stmt.where(
            SystemOperator.can_approve_passes.is_(True),
            SystemOperator.is_active.is_(True),
        )
    operators = (await session.execute(stmt)).scalars().all()
    if not operators:
        return []
    op_ids = [op.id for op in operators]
    cred_rows = (
        (
            await session.execute(
                select(OperatorBiometricCredential)
                .where(OperatorBiometricCredential.operator_id.in_(op_ids))
                .order_by(
                    OperatorBiometricCredential.credential_kind.asc(),
                    OperatorBiometricCredential.slot_no.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    by_op: dict[UUID, list[OperatorBiometricCredential]] = {}
    for row in cred_rows:
        by_op.setdefault(row.operator_id, []).append(row)
    return [_to_operator_detail(op, by_op.get(op.id, [])) for op in operators]


@router.post("", response_model=OperatorDetailResponse, status_code=status.HTTP_201_CREATED)
async def create_operator(
    payload: OperatorCreateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    allocator: Annotated[DualIdAllocator, Depends(_get_allocator)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
) -> OperatorDetailResponse:
    """Create a Verifying Officer or operator account and provision Pass Desk FRT PIN."""
    existing = (
        await session.execute(
            select(SystemOperator).where(SystemOperator.service_no == payload.service_no).limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Operator {payload.service_no} already exists",
        )

    device_pin: int | None = None
    if payload.enroll_on_frt or payload.can_approve_passes:
        device_pin = await allocator.allocate_next_operator_pin(session)

    operator = SystemOperator(
        service_no=payload.service_no,
        rank=payload.rank,
        full_name=payload.full_name,
        role=payload.role,
        password_hash=hash_password(payload.password),
        can_approve_passes=payload.can_approve_passes,
        device_pin=device_pin,
        is_active=True,
    )
    session.add(operator)
    await session.flush()

    if operator.device_pin is not None:
        desk_devices = (
            (
                await session.execute(
                    select(DeviceRecord).where(
                        DeviceRecord.is_enabled.is_(True),
                        DeviceRecord.operational_mode.in_(
                            [
                                DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                                DeviceOperationalMode.ENROLLMENT_DESK,
                            ]
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        raw_userinfo = _format_operator_userinfo_command(operator)
        for dev in desk_devices:
            await orchestrator.enqueue_command(
                session,
                device_serial=dev.serial_number,
                identity_id=None,
                command_verb=AdmsCommandVerb.USERINFO_UPSERT,
                raw_body=raw_userinfo,
            )

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="OPERATOR_CREATED",
        target_type="system_operators",
        target_id=operator.service_no,
        after_state={
            "rank": operator.rank,
            "full_name": operator.full_name,
            "role": operator.role.value,
            "can_approve_passes": operator.can_approve_passes,
            "device_pin": operator.device_pin,
        },
    )
    await session.commit()
    return _to_operator_detail(operator, [])


@router.post("/{operator_id}/trigger-enroll", response_model=TriggerRemoteEnrollResponse)
async def trigger_operator_biometric_enroll(
    operator_id: UUID,
    payload: OperatorTriggerEnrollRequest,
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
    allocator: Annotated[DualIdAllocator, Depends(_get_allocator)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
) -> TriggerRemoteEnrollResponse:
    """Queue USERINFO (Pri=14) + ENROLL_BIO Face/Finger capture for a Verifying Officer."""
    operator = await _get_operator_or_404(session, operator_id)
    if operator.device_pin is None:
        operator.device_pin = await allocator.allocate_next_operator_pin(session)
        await session.flush()
    try:
        response = await orchestrator.trigger_operator_remote_enroll(
            session,
            payload.device_serial,
            operator,
            bio_type=payload.bio_type,
            slot_no=payload.slot_no,
            overwrite=payload.overwrite,
            actor=principal,
        )
        await session.commit()
        return response
    except (AdmsDeviceNotFoundError, AdmsIdentityNotFoundError, AdmsConflictError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AdmsValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{operator_id}/cancel-enroll", response_model=CancelRemoteEnrollResponse)
async def cancel_operator_biometric_enroll(
    operator_id: UUID,
    device_serial: str,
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
    reason: str = "OPERATOR_CANCELLED",
) -> CancelRemoteEnrollResponse:
    """Stop active remote biometric capture for a Verifying Officer on the Pass Desk FRT."""
    await _get_operator_or_404(session, operator_id)
    try:
        response = await orchestrator.cancel_remote_enroll(
            session,
            device_serial,
            CancelRemoteEnrollRequest(operator_id=operator_id, reason=reason),
            principal,
        )
        await session.commit()
        return response
    except (AdmsDeviceNotFoundError, AdmsIdentityNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{operator_id}/biometrics", response_model=list[OperatorBiometricCredentialSummary])
async def list_operator_biometrics(
    operator_id: UUID,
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
) -> list[OperatorBiometricCredentialSummary]:
    """Return encrypted biometric credential metadata for a Verifying Officer."""
    del principal
    try:
        return await vault_service.list_operator_credentials(session, operator_id)
    except IdentityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/{operator_id}/biometrics", response_model=BiometricClearResponse)
async def clear_operator_biometrics(
    operator_id: UUID,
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
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
    factor: Annotated[Literal["face", "fingerprint", "photo", "all"], Query()] = "all",
) -> BiometricClearResponse:
    """Clear stored Face/Finger templates for a Verifying Officer and sync terminal delete."""
    try:
        device_pin, cleared_pairs = await vault_service.delete_operator_credentials(
            session,
            operator_id=operator_id,
            principal=principal,
            factor=factor,
        )
    except IdentityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IdentityValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    queued_delete_commands = await orchestrator.enqueue_clear_biometric_commands(
        session,
        identity_id=None,
        device_pin=device_pin,
        cleared_pairs=cleared_pairs,
        desk_only=True,
    )
    await session.commit()
    return BiometricClearResponse(
        subject_id=operator_id,
        device_pin=device_pin,
        cleared_count=len(cleared_pairs),
        cleared_kinds=[k for k, _ in cleared_pairs],
        queued_delete_commands=queued_delete_commands,
    )
