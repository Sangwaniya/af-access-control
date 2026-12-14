"""Workstation node registration, watermark delta-sync, heartbeat & reconciliation APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.security.approver_stamp import (
    ApproverBiometricError,
    ApproverTicketManager,
    TicketReplayError,
    TicketValidationError,
)
from core_server.security.auth_rbac import (
    AuthenticationError,
    OperatorPrincipal,
    TokenService,
    WorkstationNodePrincipal,
    get_current_principal,
    get_token_service,
    require_edge_node,
    require_roles,
)
from core_server.services.adms_ingestion_service import extract_client_ip
from core_server.services.edge_sync_service import (
    EdgeSyncConflictError,
    EdgeSyncForbiddenError,
    EdgeSyncNotFoundError,
    EdgeSyncService,
    EdgeSyncValidationError,
)
from core_server.services.network_probe import probe_lan_ip_mac
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_DEVICE_MODE,
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    ApproverStampRecord,
    DeviceIpProbeRequest,
    DeviceIpProbeResponse,
    EdgeDeltaSnapshotResponse,
    EdgeHeartbeatRequest,
    EdgeHeartbeatResponse,
    EdgeReconcileBatchRequest,
    EdgeReconcileBatchResponse,
    RecentFrtPunchesResponse,
    WorkstationNodeDeleteResponse,
    WorkstationNodeRegisterRequest,
    WorkstationNodeResponse,
    WorkstationNodeTokenResponse,
    WorkstationNodeUpdateRequest,
)

router = APIRouter(prefix="/api/v1/edge-sync", tags=["edge-sync"])
_BEARER_SCHEME = HTTPBearer(auto_error=False)


def _require_edge_or_operator(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
    token_service: Annotated[TokenService, Depends(get_token_service)],
) -> OperatorPrincipal | WorkstationNodePrincipal:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer credential",
            headers={"WWW-Authenticate": "Bearer"},
        )
    raw = credentials.credentials
    try:
        if raw.startswith("afse1."):
            return token_service.verify_edge_node_token(raw)
        return token_service.verify_operator_token(raw)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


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
    if isinstance(exc, EdgeSyncConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, EdgeSyncValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.post("/nodes/probe-mac", response_model=DeviceIpProbeResponse)
async def probe_workstation_mac(
    payload: DeviceIpProbeRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
) -> DeviceIpProbeResponse:
    """Probe a workstation LAN IPv4 address from ML110 to fetch its hardware MAC."""
    del principal
    return await probe_lan_ip_mac(payload.ip_address)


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
    except (
        EdgeSyncConflictError,
        EdgeSyncForbiddenError,
        EdgeSyncNotFoundError,
        EdgeSyncValidationError,
    ) as exc:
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


@router.patch("/nodes/{workstation_code}", response_model=WorkstationNodeResponse)
async def update_workstation_node(
    workstation_code: str,
    payload: WorkstationNodeUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> WorkstationNodeResponse:
    """Update workstation display name, gate location, IP/MAC binding, or role."""
    try:
        existing = await edge_sync_service.get_active_node(session, workstation_code)
    except EdgeSyncNotFoundError as exc:
        raise _translate_edge_sync_error(exc) from exc

    requires_biometric = (
        (
            payload.workstation_role is not None
            and payload.workstation_role != existing.workstation_role
        )
        or (
            payload.is_hot_standby is not None and payload.is_hot_standby != existing.is_hot_standby
        )
        or (payload.is_enabled is False and existing.is_enabled is True)
    )
    approver_stamp: ApproverStampRecord | None = None
    if requires_biometric:
        approver_stamp = await _consume_node_registration_ticket(approver_manager, approver_ticket)

    try:
        return await edge_sync_service.update_node(
            session,
            workstation_code=workstation_code,
            payload=payload,
            actor=principal,
            approver_stamp=approver_stamp,
        )
    except (
        EdgeSyncConflictError,
        EdgeSyncForbiddenError,
        EdgeSyncNotFoundError,
        EdgeSyncValidationError,
    ) as exc:
        raise _translate_edge_sync_error(exc) from exc


@router.delete("/nodes/{workstation_code}", response_model=WorkstationNodeDeleteResponse)
async def delete_workstation_node(
    workstation_code: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
) -> WorkstationNodeDeleteResponse:
    """Remove (or archive if historical outbox records exist) a workstation node."""
    try:
        return await edge_sync_service.delete_node(
            session,
            workstation_code=workstation_code,
            actor=principal,
        )
    except (
        EdgeSyncConflictError,
        EdgeSyncForbiddenError,
        EdgeSyncNotFoundError,
        EdgeSyncValidationError,
    ) as exc:
        raise _translate_edge_sync_error(exc) from exc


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
    request: Request,
    payload: EdgeHeartbeatRequest,
    principal: Annotated[WorkstationNodePrincipal, Depends(require_edge_node)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
    x_workstation_mac: Annotated[str | None, Header(alias="X-Workstation-MAC")] = None,
) -> EdgeHeartbeatResponse:
    """Record workstation operating mode, watermark, outbox depth, and disk free telemetry."""
    client_ip = extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    try:
        return await edge_sync_service.record_heartbeat(
            session,
            principal=principal,
            payload=payload,
            reported_mac=x_workstation_mac,
            client_ip=client_ip,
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


@router.get("/recent-punches", response_model=RecentFrtPunchesResponse)
async def list_recent_frt_punches(
    principal: Annotated[
        OperatorPrincipal | WorkstationNodePrincipal,
        Depends(_require_edge_or_operator),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
    limit: Annotated[int, Query(ge=1, le=500)] = 10,
    offset: Annotated[int, Query(ge=0, le=1000)] = 0,
    gate_id: str | None = None,
    entry_only: bool = False,
    punch_direction: Literal["IN", "OUT", "BOTH"] | None = None,
    device_serials: str | None = None,
) -> RecentFrtPunchesResponse:
    """Return latest real FRT punches for workstation BA screens & sentry selection."""
    del principal
    parsed_serials = (
        [s.strip() for s in device_serials.split(",") if s.strip() and s.strip().upper() != "ALL"]
        if device_serials
        else None
    )
    resolved_direction: Literal["IN", "OUT", "BOTH"] = (
        punch_direction if punch_direction is not None else ("IN" if entry_only else "BOTH")
    )
    return await edge_sync_service.list_recent_frt_punches(
        session,
        limit=limit,
        offset=offset,
        gate_id=gate_id,
        entry_only=resolved_direction == "IN",
        punch_direction=resolved_direction,
        device_serials=parsed_serials,
    )
