"""Authentication, /me bootstrap, kiosk display token, and biometric approver ticket APIs."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.config import Settings
from core_server.db import get_db_session
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.models.operator_biometric import OperatorBiometricCredential
from core_server.security.approver_stamp import (
    ApproverBiometricError,
    ApproverTicketManager,
    TicketReplayError,
    TicketValidationError,
)
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    TokenService,
    get_current_principal,
    get_token_service,
    require_roles,
    verify_password,
)
from core_server.services.adms_ingestion_service import extract_client_ip
from core_server.services.audit_service import AuditService
from core_server.services.policy_governance_service import PolicyGovernanceService
from shared_contracts.enums import BiometricCredentialKind, RoleCapabilityKey, SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_DEVICE_MODE,
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    ApproverBiometricStatusResponse,
    ApproverBootstrapPasswordRequest,
    ApproverStampRecord,
    ApproverTicketRequest,
    ApproverTicketResponse,
    KioskDisplayTokenRequest,
    KioskDisplayTokenResponse,
    OperatorLoginRequest,
    OperatorLoginResponse,
    OperatorMeResponse,
    OperatorPublicView,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _get_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


def _get_policy_service(request: Request) -> PolicyGovernanceService:
    return cast(PolicyGovernanceService, request.app.state.policy_governance_service)


async def _consume_kiosk_approver_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord:
    if not ticket_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing X-Approver-Biometric-Ticket header for kiosk token issuance",
        )
    allowed_actions = (
        APPROVER_ACTION_POLICY_GOVERNANCE,
        APPROVER_ACTION_PASS,
        APPROVER_ACTION_DEVICE_MODE,
    )
    last_exc: Exception | None = None
    for idx, expected_action in enumerate(allowed_actions):
        try:
            return await approver_manager.consume_ticket(
                ticket_header,
                expected_action=expected_action,
            )
        except TicketReplayError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except (TicketValidationError, ApproverBiometricError) as exc:
            last_exc = exc
            if "action mismatch" in str(exc).lower() and idx + 1 < len(allowed_actions):
                continue
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=str(last_exc or "Invalid X-Approver-Biometric-Ticket"),
    )


_ENROLLED_BIO_KINDS = (
    BiometricCredentialKind.VISIBLE_FACE_BIODATA,
    BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
    BiometricCredentialKind.FINGERPRINT_TMP,
)


async def _list_enrolled_approver_service_nos(session: AsyncSession) -> list[str]:
    stmt = (
        select(SystemOperator.service_no)
        .join(
            OperatorBiometricCredential,
            OperatorBiometricCredential.operator_id == SystemOperator.id,
        )
        .where(
            SystemOperator.is_active.is_(True),
            SystemOperator.can_approve_passes.is_(True),
            SystemOperator.role.in_([SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER]),
            OperatorBiometricCredential.credential_kind.in_(_ENROLLED_BIO_KINDS),
        )
        .distinct()
        .order_by(SystemOperator.service_no.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


@router.get("/approver-biometric-status", response_model=ApproverBiometricStatusResponse)
async def get_approver_biometric_status(
    _principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ApproverBiometricStatusResponse:
    """Report whether any approving Admin/Verifier has enrolled FRT Face or Fingerprint."""
    enrolled = await _list_enrolled_approver_service_nos(session)
    return ApproverBiometricStatusResponse(
        enrolled_officer_count=len(enrolled),
        enrolled_service_nos=enrolled,
        bootstrap_password_allowed=(len(enrolled) == 0),
    )


@router.post("/approver-tickets/bootstrap-password", response_model=ApproverTicketResponse)
async def mint_bootstrap_password_approver_ticket(
    request: Request,
    payload: ApproverBootstrapPasswordRequest,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    settings: Annotated[Settings, Depends(_get_settings)],
) -> ApproverTicketResponse:
    """Verify Admin/Verifier ID+password for pass approval only before FRT biometrics exist."""
    enrolled = await _list_enrolled_approver_service_nos(session)
    if enrolled:
        await audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="APPROVER_BOOTSTRAP_PASSWORD_BLOCKED",
            target_type="approver_tickets",
            target_id=payload.service_no,
            after_state={
                "reason": "APPROVER_BIOMETRIC_ALREADY_ENROLLED",
                "enrolled_service_nos": enrolled,
                "action": payload.action,
            },
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "An Admin or Verifying Officer already has FRT biometrics enrolled. "
                "Verify face or fingerprint on the FRT desk terminal instead of ID/password."
            ),
        )

    stmt = select(SystemOperator).where(SystemOperator.service_no == payload.service_no).limit(1)
    approver = (await session.execute(stmt)).scalar_one_or_none()
    if (
        approver is None
        or not approver.is_active
        or not verify_password(payload.password, approver.password_hash)
    ):
        await audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="APPROVER_BOOTSTRAP_PASSWORD_FAILED",
            target_type="system_operators",
            target_id=payload.service_no,
            after_state={
                "reason": (
                    "UNKNOWN_SERVICE_NO"
                    if approver is None
                    else ("INACTIVE_OPERATOR" if not approver.is_active else "INVALID_PASSWORD")
                ),
                "action": payload.action,
            },
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Admin or Verifying Officer service number or password",
        )

    try:
        ticket, stamp, expires_at = await approver_manager.mint_bootstrap_password_ticket(
            approver_id=approver.id,
            approver_service_no=approver.service_no,
            approver_rank=approver.rank,
            approver_full_name=approver.full_name,
            role=approver.role,
            can_approve_passes=approver.can_approve_passes,
            action=payload.action,
        )
    except ApproverBiometricError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    client_ip = extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="APPROVER_BOOTSTRAP_PASSWORD_TICKET_MINTED",
        target_type="approver_tickets",
        target_id=approver.service_no,
        approver_stamp=stamp,
        after_state={
            "action": payload.action,
            "client_ip": client_ip,
        },
    )
    await session.commit()
    return ApproverTicketResponse(
        ticket=ticket,
        expires_at=expires_at,
        ttl_sec=settings.APPROVER_TICKET_TTL_SEC,
        action=payload.action,
        approver_stamp=stamp,
    )


@router.post("/login", response_model=OperatorLoginResponse)
async def operator_login(
    request: Request,
    payload: OperatorLoginRequest,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    token_service: Annotated[TokenService, Depends(get_token_service)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
) -> OperatorLoginResponse:
    """Authenticate an operator via Argon2id and issue a signed bearer session."""
    client_ip = extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    stmt = select(SystemOperator).where(SystemOperator.service_no == payload.service_no).limit(1)
    operator = (await session.execute(stmt)).scalar_one_or_none()
    if (
        operator is None
        or not operator.is_active
        or not verify_password(payload.password, operator.password_hash)
    ):
        reason = (
            "UNKNOWN_SERVICE_NO"
            if operator is None
            else ("INACTIVE_OPERATOR" if not operator.is_active else "INVALID_PASSWORD")
        )
        await audit_service.record_event(
            session,
            actor_id=operator.id if operator is not None else None,
            actor_service_no=payload.service_no,
            actor_role=operator.role.value if operator is not None else "ANONYMOUS",
            action_type="OPERATOR_LOGIN_FAILED",
            target_type="system_operators",
            target_id=payload.service_no,
            after_state={
                "reason": reason,
                "client_ip": client_ip,
            },
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid service number or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token, expires_at = token_service.issue_operator_token(
        operator_id=operator.id,
        service_no=operator.service_no,
        rank=operator.rank,
        full_name=operator.full_name,
        role=operator.role,
        can_approve_passes=operator.can_approve_passes,
    )
    await audit_service.record_event(
        session,
        actor_id=operator.id,
        actor_service_no=operator.service_no,
        actor_role=operator.role.value,
        action_type="OPERATOR_LOGIN",
        target_type="system_operators",
        target_id=operator.service_no,
        after_state={
            "role": operator.role.value,
            "can_approve_passes": operator.can_approve_passes,
            "client_ip": client_ip,
        },
    )
    await session.commit()

    return OperatorLoginResponse(
        access_token=access_token,
        expires_at=expires_at,
        operator=OperatorPublicView.model_validate(operator),
    )


@router.post("/approver-tickets", response_model=ApproverTicketResponse)
async def mint_approver_ticket(
    payload: ApproverTicketRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(require_roles(SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER)),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(_get_settings)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
) -> ApproverTicketResponse:
    """Mint a 60-second single-use ticket after a live Pass Gate or Desk biometric scan."""
    target_service_no = payload.approver_service_no or principal.service_no
    op_stmt = select(SystemOperator).where(SystemOperator.service_no == target_service_no).limit(1)
    approver = (await session.execute(op_stmt)).scalar_one_or_none()
    if approver is None or not approver.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Approver account {target_service_no!r} is missing or inactive",
        )

    dev_stmt = (
        select(DeviceRecord).where(DeviceRecord.serial_number == payload.device_serial).limit(1)
    )
    device = (await session.execute(dev_stmt)).scalar_one_or_none()
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Terminal {payload.device_serial} is not registered",
        )
    if not device.is_enabled:
        raise HTTPException(
            status_code=422,
            detail=f"Terminal {payload.device_serial} is currently disabled",
        )

    try:
        ticket, stamp, expires_at = await approver_manager.mint_ticket(
            approver_id=approver.id,
            approver_service_no=approver.service_no,
            approver_rank=approver.rank,
            approver_full_name=approver.full_name,
            role=approver.role,
            can_approve_passes=approver.can_approve_passes,
            verify_method=payload.verify_method,
            device_serial=device.serial_number,
            device_display_name=device.display_name,
            device_mode=device.operational_mode,
            action=payload.action,
        )
    except ApproverBiometricError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="APPROVER_TICKET_MINTED",
        target_type="devices",
        target_id=device.serial_number,
        after_state={"action": payload.action, "verify_method": payload.verify_method.value},
        approver_stamp=stamp,
    )
    await session.commit()

    return ApproverTicketResponse(
        ticket=ticket,
        expires_at=expires_at,
        ttl_sec=settings.APPROVER_TICKET_TTL_SEC,
        action=payload.action,
        approver_stamp=stamp,
    )


@router.get("/me", response_model=OperatorMeResponse)
async def get_authenticated_operator_me(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
) -> OperatorMeResponse:
    """Return authenticated operator identity hydrated with live RoleCapabilityGrant keys."""
    effective_capabilities: list[RoleCapabilityKey] = []
    for cap_key in RoleCapabilityKey:
        grant = await policy_service.get_role_capability(
            session,
            role=principal.role,
            capability_key=cap_key,
        )
        if grant.is_allowed:
            effective_capabilities.append(cap_key)

    return OperatorMeResponse(
        operator_id=principal.id,
        service_no=principal.service_no,
        rank=principal.rank,
        full_name=principal.full_name,
        role=principal.role,
        can_approve_passes=principal.can_approve_passes,
        effective_capabilities=effective_capabilities,
    )


@router.post("/kiosk-display-token", response_model=KioskDisplayTokenResponse)
async def issue_kiosk_display_token(
    payload: KioskDisplayTokenRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    token_service: Annotated[TokenService, Depends(get_token_service)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> KioskDisplayTokenResponse:
    """Mint a gate-locked read-only WALL_KIOSK token for a 55-inch gate TV display."""
    approver_stamp = await _consume_kiosk_approver_ticket(approver_manager, approver_ticket)
    kiosk_token, expires_at = token_service.issue_kiosk_display_token(
        gate_id=payload.gate_id,
        workstation_label=payload.workstation_label,
        issued_by_operator_id=principal.id,
        issued_by_service_no=principal.service_no,
        ttl_days=payload.ttl_days,
    )
    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="KIOSK_DISPLAY_TOKEN_ISSUED",
        target_type="gate_kiosk_displays",
        target_id=payload.gate_id,
        after_state={
            "gate_id": payload.gate_id,
            "workstation_label": payload.workstation_label,
            "ttl_days": payload.ttl_days,
            "expires_at": expires_at.isoformat(),
        },
        approver_stamp=approver_stamp,
    )
    await session.commit()

    return KioskDisplayTokenResponse(
        kiosk_token=kiosk_token,
        gate_id=payload.gate_id,
        workstation_label=payload.workstation_label,
        expires_at=expires_at,
    )
