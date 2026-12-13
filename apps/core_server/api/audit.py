"""Forensic hash-chain integrity and partitioned gate transaction query endpoints."""

from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.security.auth_rbac import OperatorPrincipal, require_roles
from core_server.services.audit_service import AuditService
from core_server.services.transaction_logger import TransactionLogger
from shared_contracts.enums import PunchDecision, SystemRole
from shared_contracts.schemas import (
    AuditChainVerifyResponse,
    AuditLedgerPageResponse,
    GateTransactionResponse,
)

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


def _get_tx_logger(request: Request) -> TransactionLogger:
    return cast(TransactionLogger, request.app.state.tx_logger)


@router.get("/verify-chain", response_model=AuditChainVerifyResponse)
async def verify_audit_chain(
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
) -> AuditChainVerifyResponse:
    """Verify the entire SHA-256 hash chain and AES-GCM tags of forensic_audit_ledger."""
    del principal
    result = await audit_service.verify_chain(session)
    return AuditChainVerifyResponse(
        valid=result.valid,
        checked_count=result.checked_count,
        corrupted_seq_no=result.corrupted_seq_no,
        latest_entry_hash=result.latest_entry_hash,
    )


@router.get("/transactions", response_model=list[GateTransactionResponse])
async def list_gate_transactions(
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.GATE_SENTRY,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tx_logger: Annotated[TransactionLogger, Depends(_get_tx_logger)],
    gate_id: str | None = None,
    device_serial: str | None = None,
    identity_id: UUID | None = None,
    decision: PunchDecision | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[GateTransactionResponse]:
    """Query partitioned gate transactions with gate, terminal, identity, and time filters."""
    del principal
    rows = await tx_logger.query_transactions(
        session,
        gate_id=gate_id,
        device_serial=device_serial,
        identity_id=identity_id,
        decision=decision,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
    return [GateTransactionResponse.model_validate(row) for row in rows]


@router.get("/ledger", response_model=AuditLedgerPageResponse)
async def list_audit_ledger(
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    category: str | None = None,
    action_type: str | None = None,
    actor_service_no: str | None = None,
    target_type: str | None = None,
    search: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditLedgerPageResponse:
    """Query decrypted meaningful security/admin audit logs (MASTER_ADMIN only)."""
    del principal
    return await audit_service.query_ledger(
        session,
        category=category,
        action_type=action_type,
        actor_service_no=actor_service_no,
        target_type=target_type,
        search=search,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
