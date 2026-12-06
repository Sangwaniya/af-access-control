"""Authentication and single-use biometric approver ticket API endpoints."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.config import Settings
from core_server.db import get_db_session
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.security.approver_stamp import ApproverBiometricError, ApproverTicketManager
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    TokenService,
    get_token_service,
    require_roles,
    verify_password,
)
from core_server.services.audit_service import AuditService
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    ApproverTicketRequest,
    ApproverTicketResponse,
    OperatorLoginRequest,
    OperatorLoginResponse,
    OperatorPublicView,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _get_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


@router.post("/login", response_model=OperatorLoginResponse)
async def operator_login(
    payload: OperatorLoginRequest,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    token_service: Annotated[TokenService, Depends(get_token_service)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
) -> OperatorLoginResponse:
    """Authenticate an operator via Argon2id and issue a signed bearer session."""
    stmt = select(SystemOperator).where(SystemOperator.service_no == payload.service_no).limit(1)
    operator = (await session.execute(stmt)).scalar_one_or_none()
    if (
        operator is None
        or not operator.is_active
        or not verify_password(payload.password, operator.password_hash)
    ):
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
