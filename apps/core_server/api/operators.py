"""Verifying Officer and system operator management + FRT biometric enrollment endpoints."""

from datetime import UTC, date, datetime
from typing import Annotated, Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.logging_guard import scrub_value
from core_server.models.device import DeviceRecord
from core_server.models.identity import IdentityProfile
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
    is_operator_device_super_admin_active,
)
from core_server.services.audit_service import AuditService
from core_server.services.biometric_vault_service import BiometricVaultService
from core_server.services.dual_id_allocator import DualIdAllocator
from core_server.services.form_template_service import (
    FormTemplateService,
    FormTemplateValidationError,
)
from core_server.services.identity_service import IdentityNotFoundError, IdentityValidationError
from shared_contracts.enums import (
    AdmsCommandVerb,
    BiometricCredentialKind,
    DeviceOperationalMode,
    FormTargetScope,
    IdentityStatus,
    SystemRole,
)
from shared_contracts.schemas import (
    BiometricClearResponse,
    CancelRemoteEnrollRequest,
    CancelRemoteEnrollResponse,
    OperatorBiometricCredentialSummary,
    OperatorCreateRequest,
    OperatorDeleteResponse,
    OperatorDetailResponse,
    OperatorTriggerEnrollRequest,
    OperatorUpdateRequest,
    TriggerRemoteEnrollResponse,
)

router = APIRouter(prefix="/api/v1/operators", tags=["operators"])

MAX_ACTIVE_DEVICE_SUPER_ADMINS = 7
_IST_TZ = ZoneInfo("Asia/Kolkata")


async def _validate_linked_identity(
    session: AsyncSession,
    identity_id: UUID | None,
) -> IdentityProfile | None:
    if identity_id is None:
        return None
    identity = (
        await session.execute(
            select(IdentityProfile).where(IdentityProfile.id == identity_id).limit(1)
        )
    ).scalar_one_or_none()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Linked identity {identity_id} not found",
        )
    if identity.status is not IdentityStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"Linked identity {identity.service_no} must be ACTIVE "
                f"(currently {identity.status.value})"
            ),
        )
    return identity


async def _assert_device_super_admin_capacity(
    session: AsyncSession,
    *,
    today_ist: date,
    exclude_operator_id: UUID | None = None,
) -> None:
    stmt = select(SystemOperator).where(
        SystemOperator.is_active.is_(True),
        SystemOperator.is_device_super_admin.is_(True),
    )
    if exclude_operator_id is not None:
        stmt = stmt.where(SystemOperator.id != exclude_operator_id)
    candidates = (await session.execute(stmt)).scalars().all()
    active_count = sum(
        1
        for row in candidates
        if row.device_admin_valid_until is None or row.device_admin_valid_until >= today_ist
    )
    if active_count >= MAX_ACTIVE_DEVICE_SUPER_ADMINS:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Maximum {MAX_ACTIVE_DEVICE_SUPER_ADMINS} active standby Device Super Admins "
                "can be provisioned across gate FRTs at one time"
            ),
        )


def _get_allocator(request: Request) -> DualIdAllocator:
    return cast(DualIdAllocator, request.app.state.dual_id_allocator)


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


def _get_orchestrator(request: Request) -> AdmsSyncOrchestrator:
    return cast(AdmsSyncOrchestrator, request.app.state.adms_sync_orchestrator)


def _get_biometric_vault_service(request: Request) -> BiometricVaultService:
    return cast(BiometricVaultService, request.app.state.biometric_vault_service)


def _get_form_service(request: Request) -> FormTemplateService | None:
    return cast(
        FormTemplateService | None,
        getattr(request.app.state, "form_template_service", None),
    )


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
        is_device_super_admin=operator.is_device_super_admin,
        linked_identity_id=operator.linked_identity_id,
        device_admin_valid_until=operator.device_admin_valid_until,
        face_enrolled=face_enrolled,
        fingerprint_enrolled=fingerprint_enrolled,
        biometric_count=len(summaries),
        credentials=summaries,
        form_template_key=operator.form_template_key,
        custom_metadata=dict(operator.custom_metadata or {}),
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


async def persist_new_operator(
    session: AsyncSession,
    *,
    payload: OperatorCreateRequest,
    principal: OperatorPrincipal,
    allocator: DualIdAllocator,
    audit_service: AuditService,
    orchestrator: AdmsSyncOrchestrator,
    form_service: FormTemplateService | None = None,
    skip_binary_custom_fields: bool = False,
) -> OperatorDetailResponse:
    """Validate, persist, provision FRT PIN, and audit a new SystemOperator."""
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

    form_template_key: str | None = payload.form_template_key
    validated_meta = dict(payload.custom_metadata or {})
    attachment_ids_to_bind: list[UUID] = []
    if form_service is not None:
        try:
            tpl, validated_meta, attachment_ids_to_bind = await form_service.validate_submission(
                session,
                base_target=FormTargetScope.OPERATOR_REGISTRATION,
                template_key=payload.form_template_key,
                builtin_values={
                    "service_no": payload.service_no,
                    "rank": payload.rank,
                    "full_name": payload.full_name,
                    "role": payload.role.value,
                    "password": payload.password,
                    "can_approve_passes": payload.can_approve_passes,
                    "enroll_on_frt": payload.enroll_on_frt,
                },
                custom_metadata=validated_meta,
                skip_binary_custom_fields=skip_binary_custom_fields,
            )
        except FormTemplateValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        form_template_key = tpl.template_key

    today_ist = datetime.now(UTC).astimezone(_IST_TZ).date()
    await _validate_linked_identity(session, payload.linked_identity_id)
    if payload.is_device_super_admin and (
        payload.device_admin_valid_until is None or payload.device_admin_valid_until >= today_ist
    ):
        await _assert_device_super_admin_capacity(session, today_ist=today_ist)

    device_pin: int | None = None
    if payload.enroll_on_frt or payload.can_approve_passes or payload.is_device_super_admin:
        device_pin = await allocator.allocate_next_operator_pin(session)

    operator = SystemOperator(
        service_no=payload.service_no,
        rank=payload.rank or "Staff",
        full_name=payload.full_name,
        role=payload.role,
        password_hash=hash_password(payload.password),
        can_approve_passes=payload.can_approve_passes,
        device_pin=device_pin,
        is_active=True,
        is_device_super_admin=payload.is_device_super_admin,
        linked_identity_id=payload.linked_identity_id,
        device_admin_valid_until=payload.device_admin_valid_until,
        form_template_key=form_template_key,
        custom_metadata=scrub_value(validated_meta),
    )
    session.add(operator)
    await session.flush()

    if form_service is not None and attachment_ids_to_bind:
        await form_service.bind_attachments_to_entity(
            session,
            attachment_ids=attachment_ids_to_bind,
            target_scope=FormTargetScope.OPERATOR_REGISTRATION,
            entity_id=operator.id,
        )

    if operator.device_pin is not None:
        await orchestrator.sync_operator_to_desk_devices(session, operator.id)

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
            "is_device_super_admin": operator.is_device_super_admin,
            "linked_identity_id": str(operator.linked_identity_id)
            if operator.linked_identity_id
            else None,
            "device_admin_valid_until": operator.device_admin_valid_until.isoformat()
            if operator.device_admin_valid_until
            else None,
            "device_pin": operator.device_pin,
        },
    )
    await session.commit()
    return _to_operator_detail(operator, [])


@router.post("", response_model=OperatorDetailResponse, status_code=status.HTTP_201_CREATED)
async def create_operator(
    payload: OperatorCreateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    allocator: Annotated[DualIdAllocator, Depends(_get_allocator)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
    form_service: Annotated[FormTemplateService | None, Depends(_get_form_service)],
) -> OperatorDetailResponse:
    """Create a Verifying Officer or operator account and provision Pass Desk FRT PIN."""
    return await persist_new_operator(
        session,
        payload=payload,
        principal=principal,
        allocator=allocator,
        audit_service=audit_service,
        orchestrator=orchestrator,
        form_service=form_service,
    )


@router.patch("/{operator_id}", response_model=OperatorDetailResponse)
async def update_operator(
    operator_id: UUID,
    payload: OperatorUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    allocator: Annotated[DualIdAllocator, Depends(_get_allocator)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
) -> OperatorDetailResponse:
    """Update an operator's rank, name, role, approval authority, active status, or password."""
    operator = await _get_operator_or_404(session, operator_id)

    next_role = payload.role if payload.role is not None else operator.role
    next_active = payload.is_active if payload.is_active is not None else operator.is_active
    if (
        operator.role is SystemRole.MASTER_ADMIN
        and operator.is_active
        and (next_role is not SystemRole.MASTER_ADMIN or not next_active)
    ):
        other_admin = (
            await session.execute(
                select(SystemOperator.id)
                .where(
                    SystemOperator.id != operator.id,
                    SystemOperator.role == SystemRole.MASTER_ADMIN,
                    SystemOperator.is_active.is_(True),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if other_admin is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot demote or deactivate the last active MASTER_ADMIN operator",
            )

    today_ist = datetime.now(UTC).astimezone(_IST_TZ).date()
    was_standby_active = is_operator_device_super_admin_active(operator, today_ist=today_ist)
    was_approver_active = bool(
        operator.is_active and operator.can_approve_passes and operator.device_pin is not None
    )

    next_standby = (
        payload.is_device_super_admin
        if payload.is_device_super_admin is not None
        else operator.is_device_super_admin
    )
    next_valid_until = (
        payload.device_admin_valid_until
        if "device_admin_valid_until" in payload.model_fields_set
        else operator.device_admin_valid_until
    )
    if next_active and next_standby and (next_valid_until is None or next_valid_until >= today_ist):
        await _assert_device_super_admin_capacity(
            session,
            today_ist=today_ist,
            exclude_operator_id=operator.id,
        )
    if "linked_identity_id" in payload.model_fields_set:
        await _validate_linked_identity(session, payload.linked_identity_id)

    before_state = {
        "rank": operator.rank,
        "full_name": operator.full_name,
        "role": operator.role.value,
        "can_approve_passes": operator.can_approve_passes,
        "is_active": operator.is_active,
        "is_device_super_admin": operator.is_device_super_admin,
        "linked_identity_id": str(operator.linked_identity_id)
        if operator.linked_identity_id
        else None,
        "device_admin_valid_until": operator.device_admin_valid_until.isoformat()
        if operator.device_admin_valid_until
        else None,
        "device_pin": operator.device_pin,
    }

    sync_needed = False
    if payload.rank is not None and payload.rank != operator.rank:
        operator.rank = payload.rank
        sync_needed = True
    if payload.full_name is not None and payload.full_name != operator.full_name:
        operator.full_name = payload.full_name
        sync_needed = True
    if payload.role is not None:
        operator.role = payload.role
    if payload.can_approve_passes is not None:
        operator.can_approve_passes = payload.can_approve_passes
    if payload.is_active is not None:
        operator.is_active = payload.is_active
    if payload.is_device_super_admin is not None:
        operator.is_device_super_admin = payload.is_device_super_admin
    if "linked_identity_id" in payload.model_fields_set:
        operator.linked_identity_id = payload.linked_identity_id
    if "device_admin_valid_until" in payload.model_fields_set:
        operator.device_admin_valid_until = payload.device_admin_valid_until
    if payload.new_password is not None:
        operator.password_hash = hash_password(payload.new_password)
    if (
        payload.enroll_on_frt is True
        or operator.is_device_super_admin
        or operator.can_approve_passes
    ) and operator.device_pin is None:
        operator.device_pin = await allocator.allocate_next_operator_pin(session)
        sync_needed = True
    if payload.custom_metadata is not None:
        operator.custom_metadata = scrub_value(dict(payload.custom_metadata))

    await session.flush()

    now_standby_active = is_operator_device_super_admin_active(operator, today_ist=today_ist)
    now_approver_active = bool(
        operator.is_active and operator.can_approve_passes and operator.device_pin is not None
    )
    if now_standby_active and (
        not was_standby_active
        or sync_needed
        or "device_admin_valid_until" in payload.model_fields_set
    ):
        await orchestrator.sync_operator_to_desk_devices(session, operator.id)
    elif was_standby_active and not now_standby_active:
        await orchestrator.revoke_operator_from_devices(
            session,
            operator=operator,
            keep_on_desks=now_approver_active,
        )
    elif now_approver_active and (not was_approver_active or sync_needed):
        await orchestrator.sync_operator_to_desk_devices(session, operator.id)
    elif was_approver_active and not now_approver_active:
        await orchestrator.revoke_operator_from_devices(
            session,
            operator=operator,
            keep_on_desks=False,
        )

    creds = (
        (
            await session.execute(
                select(OperatorBiometricCredential)
                .where(OperatorBiometricCredential.operator_id == operator.id)
                .order_by(
                    OperatorBiometricCredential.credential_kind.asc(),
                    OperatorBiometricCredential.slot_no.asc(),
                )
            )
        )
        .scalars()
        .all()
    )

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="OPERATOR_UPDATED",
        target_type="system_operators",
        target_id=operator.service_no,
        before_state=before_state,
        after_state={
            "rank": operator.rank,
            "full_name": operator.full_name,
            "role": operator.role.value,
            "can_approve_passes": operator.can_approve_passes,
            "is_active": operator.is_active,
            "is_device_super_admin": operator.is_device_super_admin,
            "linked_identity_id": str(operator.linked_identity_id)
            if operator.linked_identity_id
            else None,
            "device_admin_valid_until": operator.device_admin_valid_until.isoformat()
            if operator.device_admin_valid_until
            else None,
            "device_pin": operator.device_pin,
            "password_rotated": payload.new_password is not None,
        },
    )
    await session.commit()
    return _to_operator_detail(operator, list(creds))


@router.delete("/{operator_id}", response_model=OperatorDeleteResponse)
async def remove_operator(
    operator_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_orchestrator)],
) -> OperatorDeleteResponse:
    """Deactivate/mark an operator Removed, revoke FRT biometrics/PIN & preserve audit trail."""
    operator = await _get_operator_or_404(session, operator_id)
    if operator.id == principal.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot remove your own currently signed-in account",
        )
    if operator.role is SystemRole.MASTER_ADMIN and operator.is_active:
        other_admin = (
            await session.execute(
                select(SystemOperator.id)
                .where(
                    SystemOperator.id != operator.id,
                    SystemOperator.role == SystemRole.MASTER_ADMIN,
                    SystemOperator.is_active.is_(True),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if other_admin is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot remove the last active MASTER_ADMIN operator",
            )

    before_state = {
        "service_no": operator.service_no,
        "rank": operator.rank,
        "full_name": operator.full_name,
        "role": operator.role.value,
        "can_approve_passes": operator.can_approve_passes,
        "is_active": operator.is_active,
        "device_pin": operator.device_pin,
    }

    existing_creds = (
        (
            await session.execute(
                select(OperatorBiometricCredential).where(
                    OperatorBiometricCredential.operator_id == operator.id
                )
            )
        )
        .scalars()
        .all()
    )
    cleared_count = len(existing_creds)
    if cleared_count > 0:
        await session.execute(
            delete(OperatorBiometricCredential).where(
                OperatorBiometricCredential.operator_id == operator.id
            )
        )

    queued_deletes = 0
    old_pin = operator.device_pin
    if old_pin is not None:
        enabled_devices = (
            (await session.execute(select(DeviceRecord).where(DeviceRecord.is_enabled.is_(True))))
            .scalars()
            .all()
        )
        delete_body = f"DATA DELETE USERINFO\tPIN={old_pin}"
        for dev in enabled_devices:
            await orchestrator.enqueue_command(
                session,
                device_serial=dev.serial_number,
                identity_id=None,
                command_verb=AdmsCommandVerb.USERINFO_DELETE,
                raw_body=delete_body,
            )
            queued_deletes += 1

    operator.is_active = False
    operator.can_approve_passes = False
    operator.is_device_super_admin = False
    operator.device_pin = None
    await session.flush()

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="OPERATOR_REMOVED",
        target_type="system_operators",
        target_id=operator.service_no,
        before_state=before_state,
        after_state={
            "is_active": False,
            "can_approve_passes": False,
            "device_pin": None,
            "cleared_biometrics_count": cleared_count,
            "queued_device_deletes": queued_deletes,
        },
    )
    await session.commit()
    return OperatorDeleteResponse(
        id=operator.id,
        service_no=operator.service_no,
        removed=True,
        cleared_biometrics_count=cleared_count,
        queued_device_deletes=queued_deletes,
        detail=(
            f"Operator {operator.service_no} marked Removed (audit trail retained; "
            f"{cleared_count} biometric template(s) purged, "
            f"{queued_deletes} FRT deletion(s) queued)."
        ),
    )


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
