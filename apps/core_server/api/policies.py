"""T-10 Policy governance, per-gate capability matrix, no-code rules & Tarang Shakti APIs."""

from __future__ import annotations

from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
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
from core_server.services.policy_governance_service import (
    CapabilityDeniedError,
    PolicyConflictError,
    PolicyGovernanceService,
    PolicyNotFoundError,
    PolicyValidationError,
)
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_DEVICE_MODE,
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    ActiveGovernanceBootstrapResponse,
    ApproverStampRecord,
    CustomAccessRuleCreateRequest,
    CustomAccessRuleDeleteResponse,
    CustomAccessRuleResponse,
    CustomAccessRuleUpdateRequest,
    GateCapabilityProfileResponse,
    GateCapabilityUpdateRequest,
    PolicyRollbackRequest,
    RoleCapabilitiesResponse,
    RoleCapabilitiesUpdateRequest,
    StationPolicyUpdateRequest,
    StationPolicyVersionResponse,
    TarangShaktiToggleRequest,
    TarangShaktiToggleResponse,
)

router = APIRouter(prefix="/api/v1/policies", tags=["policies"])


def _get_policy_service(request: Request) -> PolicyGovernanceService:
    return cast(PolicyGovernanceService, request.app.state.policy_governance_service)


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


async def _consume_governance_approver_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord:
    if not ticket_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing X-Approver-Biometric-Ticket header for policy governance change",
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


def _translate_policy_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CapabilityDeniedError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, PolicyNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, PolicyConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, PolicyValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.get("/active", response_model=ActiveGovernanceBootstrapResponse)
async def get_active_governance_bootstrap(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
) -> ActiveGovernanceBootstrapResponse:
    """Return active versioned policy, gate posture matrix, custom rules, and role grants."""
    del principal
    result = await policy_service.get_bootstrap_payload(session)
    await session.commit()
    return result


@router.get("/versions", response_model=list[StationPolicyVersionResponse])
async def list_policy_versions(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
) -> list[StationPolicyVersionResponse]:
    """List append-only station policy version history newest-first."""
    del principal
    versions = await policy_service.list_policy_versions(session)
    await session.commit()
    return versions


@router.put("/active", response_model=StationPolicyVersionResponse)
async def update_active_policy(
    payload: StationPolicyUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> StationPolicyVersionResponse:
    """Publish a new active station policy version with mandatory biometric approval."""
    approver_stamp = await _consume_governance_approver_ticket(approver_manager, approver_ticket)
    try:
        updated = await policy_service.update_active_policy(
            session,
            payload=payload,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        CapabilityDeniedError,
        PolicyNotFoundError,
        PolicyConflictError,
        PolicyValidationError,
    ) as exc:
        raise _translate_policy_error(exc) from exc
    await session.commit()
    return updated


@router.post("/rollback/{target_version_no}", response_model=StationPolicyVersionResponse)
async def rollback_policy_version(
    target_version_no: int,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
    payload: PolicyRollbackRequest | None = None,
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> StationPolicyVersionResponse:
    """Perform 1-click append-only rollback to target_version_no."""
    approver_stamp = await _consume_governance_approver_ticket(approver_manager, approver_ticket)
    resolved = payload or PolicyRollbackRequest()
    try:
        rolled = await policy_service.rollback_to_version(
            session,
            target_version_no=target_version_no,
            request=resolved,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        CapabilityDeniedError,
        PolicyNotFoundError,
        PolicyConflictError,
        PolicyValidationError,
    ) as exc:
        raise _translate_policy_error(exc) from exc
    await session.commit()
    return rolled


@router.get("/gates/{gate_id}/capabilities", response_model=GateCapabilityProfileResponse)
async def get_gate_capabilities(
    gate_id: str,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
) -> GateCapabilityProfileResponse:
    """Fetch effective live posture for a single station gate (applying auto-restore)."""
    del principal
    return await policy_service.get_effective_gate_capability(session, gate_id)


@router.put("/gates/{gate_id}/capabilities", response_model=GateCapabilityProfileResponse)
async def update_gate_capabilities(
    gate_id: str,
    payload: GateCapabilityUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> GateCapabilityProfileResponse:
    """Self-upgrade or self-degrade a gate posture with compulsory degrade auto-restore."""
    approver_stamp = await _consume_governance_approver_ticket(approver_manager, approver_ticket)
    try:
        updated = await policy_service.update_gate_capabilities(
            session,
            gate_id=gate_id,
            payload=payload,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        CapabilityDeniedError,
        PolicyNotFoundError,
        PolicyConflictError,
        PolicyValidationError,
    ) as exc:
        raise _translate_policy_error(exc) from exc
    await session.commit()
    return updated


@router.get("/rules", response_model=list[CustomAccessRuleResponse])
async def list_custom_rules(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
    enabled_only: bool = False,
) -> list[CustomAccessRuleResponse]:
    """List no-code declarative access/compliance rules ordered by priority."""
    del principal
    return await policy_service.list_custom_rules(session, enabled_only=enabled_only)


@router.post("/rules", response_model=CustomAccessRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_custom_rule(
    payload: CustomAccessRuleCreateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> CustomAccessRuleResponse:
    """Create a zero-eval declarative access or BA compliance rule."""
    approver_stamp = await _consume_governance_approver_ticket(approver_manager, approver_ticket)
    try:
        created = await policy_service.create_custom_rule(
            session,
            payload=payload,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        CapabilityDeniedError,
        PolicyNotFoundError,
        PolicyConflictError,
        PolicyValidationError,
    ) as exc:
        raise _translate_policy_error(exc) from exc
    await session.commit()
    return created


@router.patch("/rules/{rule_id}", response_model=CustomAccessRuleResponse)
async def update_custom_rule(
    rule_id: UUID,
    payload: CustomAccessRuleUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> CustomAccessRuleResponse:
    """Update a no-code declarative rule (enable/disable, conditions, validity)."""
    approver_stamp = await _consume_governance_approver_ticket(approver_manager, approver_ticket)
    try:
        updated = await policy_service.update_custom_rule(
            session,
            rule_id=rule_id,
            payload=payload,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        CapabilityDeniedError,
        PolicyNotFoundError,
        PolicyConflictError,
        PolicyValidationError,
    ) as exc:
        raise _translate_policy_error(exc) from exc
    await session.commit()
    return updated


@router.delete("/rules/{rule_id}", response_model=CustomAccessRuleDeleteResponse)
async def delete_custom_rule(
    rule_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> CustomAccessRuleDeleteResponse:
    """Delete a custom access rule and preserve full audit trail."""
    approver_stamp = await _consume_governance_approver_ticket(approver_manager, approver_ticket)
    try:
        deleted = await policy_service.delete_custom_rule(
            session,
            rule_id=rule_id,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        CapabilityDeniedError,
        PolicyNotFoundError,
        PolicyConflictError,
        PolicyValidationError,
    ) as exc:
        raise _translate_policy_error(exc) from exc
    await session.commit()
    return deleted


@router.put("/roles/{role}/capabilities", response_model=RoleCapabilitiesResponse)
async def update_role_capabilities(
    role: SystemRole,
    payload: RoleCapabilitiesUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> RoleCapabilitiesResponse:
    """Toggle granular role-based sub-capabilities for non-MASTER_ADMIN roles."""
    approver_stamp = await _consume_governance_approver_ticket(approver_manager, approver_ticket)
    try:
        updated = await policy_service.update_role_capabilities(
            session,
            role=role,
            payload=payload,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        CapabilityDeniedError,
        PolicyNotFoundError,
        PolicyConflictError,
        PolicyValidationError,
    ) as exc:
        raise _translate_policy_error(exc) from exc
    await session.commit()
    return updated


@router.post("/tarang-shakti/toggle", response_model=TarangShaktiToggleResponse)
async def toggle_tarang_shakti(
    payload: TarangShaktiToggleRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    policy_service: Annotated[PolicyGovernanceService, Depends(_get_policy_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> TarangShaktiToggleResponse:
    """1-click activate/standby G7_TARANG (Tarang Shakti / Emergency Scramble)."""
    approver_stamp = await _consume_governance_approver_ticket(approver_manager, approver_ticket)
    try:
        toggled = await policy_service.toggle_tarang_shakti(
            session,
            request=payload,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        CapabilityDeniedError,
        PolicyNotFoundError,
        PolicyConflictError,
        PolicyValidationError,
    ) as exc:
        raise _translate_policy_error(exc) from exc
    await session.commit()
    return toggled
