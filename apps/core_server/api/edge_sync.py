"""Workstation node registration, watermark delta-sync, heartbeat & reconciliation APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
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
from core_server.services.edge_sync_service import (
    EdgeSyncForbiddenError,
    EdgeSyncNotFoundError,
    EdgeSyncService,
    EdgeSyncValidationError,
)
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_DEVICE_MODE,
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    ApproverStampRecord,
    EdgeDeltaSnapshotResponse,
    EdgeHeartbeatRequest,
    EdgeHeartbeatResponse,
    EdgeReconcileBatchRequest,
    EdgeReconcileBatchResponse,
    WorkstationNodeRegisterRequest,
    WorkstationNodeResponse,
    WorkstationNodeTokenResponse,
)

router = APIRouter(prefix="/api/v1/edge-sync", tags=["edge-sync"])


def _get_edge_sync_service(request: Request) -> EdgeSyncService:
    return cast(EdgeSyncService, request.app.state.edge_sync_service)


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


async def _consume_node_registration_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord:
    if not ticket_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing X-Approver-Biometric-Ticket header for workstation node registration",
        )
    allowed_actions = (
        APPROVER_ACTION_POLICY_GOVERNANCE,
        APPROVER_ACTION_DEVICE_MODE,
        APPROVER_ACTION_PASS,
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


def _translate_edge_sync_error(exc: Exception) -> HTTPException:
    if isinstance(exc, EdgeSyncForbiddenError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, EdgeSyncNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, EdgeSyncValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.post("/nodes/register", response_model=WorkstationNodeTokenResponse)
async def register_workstation_node(
    payload: WorkstationNodeRegisterRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> WorkstationNodeTokenResponse:
    """Register/update a workstation node and mint its scoped EDGE_NODE credential."""
    approver_stamp = await _consume_node_registration_ticket(approver_manager, approver_ticket)
    try:
        return await edge_sync_service.register_node(
            session,
            payload=payload,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (EdgeSyncForbiddenError, EdgeSyncNotFoundError, EdgeSyncValidationError) as exc:
        raise _translate_edge_sync_error(exc) from exc


@router.get("/nodes", response_model=list[WorkstationNodeResponse])
async def list_workstation_nodes(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
) -> list[WorkstationNodeResponse]:
    """List registered station workstations and their live edge-sync telemetry."""
    del principal
    return await edge_sync_service.list_nodes(session)


@router.get("/delta", response_model=EdgeDeltaSnapshotResponse)
async def pull_edge_delta_snapshot(
    principal: Annotated[WorkstationNodePrincipal, Depends(require_edge_node)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
    since_utc: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=2000)] = 500,
    cursor: str | None = None,
) -> EdgeDeltaSnapshotResponse:
    """Return a paginated, zero-biometric-template watermark delta snapshot."""
    try:
        return await edge_sync_service.build_delta_snapshot(
            session,
            principal=principal,
            since_utc=since_utc,
            limit=limit,
            cursor=cursor,
        )
    except (EdgeSyncForbiddenError, EdgeSyncNotFoundError, EdgeSyncValidationError) as exc:
        raise _translate_edge_sync_error(exc) from exc


@router.post("/heartbeat", response_model=EdgeHeartbeatResponse)
async def post_edge_heartbeat(
    payload: EdgeHeartbeatRequest,
    principal: Annotated[WorkstationNodePrincipal, Depends(require_edge_node)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
) -> EdgeHeartbeatResponse:
    """Record workstation operating mode, watermark, outbox depth, and disk free telemetry."""
    try:
        return await edge_sync_service.record_heartbeat(
            session,
            principal=principal,
            payload=payload,
        )
    except (EdgeSyncForbiddenError, EdgeSyncNotFoundError, EdgeSyncValidationError) as exc:
        raise _translate_edge_sync_error(exc) from exc


@router.post("/reconcile-batch", response_model=EdgeReconcileBatchResponse)
async def reconcile_edge_outbox_batch(
    payload: EdgeReconcileBatchRequest,
    principal: Annotated[WorkstationNodePrincipal, Depends(require_edge_node)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
) -> EdgeReconcileBatchResponse:
    """Idempotently reconcile chronologically ordered offline outbox events to ML110."""
    try:
        return await edge_sync_service.reconcile_batch(
            session,
            principal=principal,
            payload=payload,
        )
    except (EdgeSyncForbiddenError, EdgeSyncNotFoundError, EdgeSyncValidationError) as exc:
        raise _translate_edge_sync_error(exc) from exc
