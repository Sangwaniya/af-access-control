"""FastAPI autonomous workstation daemon (/iclock/*, /api/v1/edge/*, /ws/edge/*)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Annotated, cast
from uuid import UUID, uuid4

import httpx
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from core_server.logging_guard import configure_logging
from core_server.security.auth_rbac import (
    AuthenticationError,
    KioskDisplayPrincipal,
    KioskGateMismatchError,
    OperatorPrincipal,
    TokenService,
    WorkstationNodePrincipal,
)
from core_server.security.crypto_vault import CryptoVault
from core_server.services.live_event_bus import LiveEventBus
from core_server.services.vehicle_service import InvalidPlateFormatError
from edge_agent.config import EdgeSettings, get_edge_settings
from edge_agent.edge_store import EdgeStore
from edge_agent.island_evaluator import (
    AdmsDeviceRejectedError,
    EdgeConflictError,
    EdgeNotFoundError,
    EdgeValidationError,
    IslandEvaluator,
    extract_client_ip,
    extract_reported_mac,
)
from edge_agent.sync_worker import EdgeSyncWorker
from shared_contracts.enums import SystemRole, WallEventKind
from shared_contracts.schemas import (
    AnprGateDecisionResponse,
    AnprScanEventRequest,
    BreathalyzerCheckCreateRequest,
    BreathalyzerCheckResponse,
    EdgeAgentStatusResponse,
    GateWallLiveEvent,
    GateWallStateSnapshotResponse,
    ManualCheckoutRequest,
    ManualCheckoutResponse,
    VisitorPassCheckoutRequest,
    VisitorPassEdgeCacheItem,
)

_BEARER_SCHEME = HTTPBearer(auto_error=False)
_ANPR_OPERATOR_ROLES = frozenset(
    {SystemRole.MASTER_ADMIN, SystemRole.PASS_AUTHORIZER, SystemRole.GATE_SENTRY}
)
_CHECKOUT_ROLES = frozenset(
    {
        SystemRole.MASTER_ADMIN,
        SystemRole.PASS_AUTHORIZER,
        SystemRole.DATA_FEEDER,
        SystemRole.GATE_SENTRY,
    }
)


def _get_settings(request: Request) -> EdgeSettings:
    return cast(EdgeSettings, request.app.state.settings)


def _get_store(request: Request) -> EdgeStore:
    return cast(EdgeStore, request.app.state.edge_store)


def _get_evaluator(request: Request) -> IslandEvaluator:
    return cast(IslandEvaluator, request.app.state.island_evaluator)


def _get_live_bus(request: Request) -> LiveEventBus:
    return cast(LiveEventBus, request.app.state.live_event_bus)


def _get_token_service(request: Request) -> TokenService:
    return cast(TokenService, request.app.state.token_service)


def _require_edge_operator(
    *allowed_roles: SystemRole,
) -> Callable[
    [HTTPAuthorizationCredentials | None, TokenService],
    OperatorPrincipal,
]:
    allowed = frozenset(allowed_roles)

    def _dep(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
        token_service: Annotated[TokenService, Depends(_get_token_service)],
    ) -> OperatorPrincipal:
        if credentials is None or not credentials.credentials:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing operator bearer credential",
                headers={"WWW-Authenticate": "Bearer"},
            )
        try:
            principal = token_service.verify_operator_token(credentials.credentials)
        except AuthenticationError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        if principal.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role {principal.role.value} is not authorized for edge operation",
            )
        return principal

    return _dep


def _require_anpr_caller(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
    token_service: Annotated[TokenService, Depends(_get_token_service)],
) -> OperatorPrincipal | WorkstationNodePrincipal:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer credential for edge ANPR ingestion",
            headers={"WWW-Authenticate": "Bearer"},
        )
    raw = credentials.credentials
    if raw.startswith("afse1."):
        try:
            return token_service.verify_edge_node_token(raw)
        except AuthenticationError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
    try:
        op = token_service.verify_operator_token(raw)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    if op.role not in _ANPR_OPERATOR_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Role {op.role.value} is not authorized for edge ANPR ingestion",
        )
    return op


def _require_edge_wall_viewer(
    gate_id: str,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
    token_service: Annotated[TokenService, Depends(_get_token_service)],
) -> OperatorPrincipal | KioskDisplayPrincipal:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer credential for edge gate wall access",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return token_service.verify_wall_viewer_token(credentials.credentials, gate_id=gate_id)
    except KioskGateMismatchError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def _translate_edge_error(exc: Exception) -> HTTPException:
    if isinstance(exc, EdgeNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, EdgeConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, EdgeValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


def _extract_ws_token(websocket: WebSocket) -> str | None:
    query_token = websocket.query_params.get("token")
    if query_token and query_token.strip():
        return query_token.strip()
    auth_header = websocket.headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate:
            return candidate
    return None


async def _wait_for_disconnect(websocket: WebSocket) -> None:
    while True:
        msg = await websocket.receive()
        if msg.get("type") == "websocket.disconnect":
            return


def create_edge_app(
    settings: EdgeSettings | None = None,
    store: EdgeStore | None = None,
    sync_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    """Create and configure the autonomous workstation afs-edge-agent FastAPI app."""
    resolved_settings = settings or get_edge_settings()
    configure_logging(resolved_settings)

    vault = CryptoVault(
        active_key_id=resolved_settings.ACTIVE_KEY_ID,
        active_key_b64=resolved_settings.MASTER_ENCRYPTION_KEY_B64,
        retired_keys_b64=resolved_settings.RETIRED_ENCRYPTION_KEYS,
    )
    token_service = TokenService(
        secret_key=resolved_settings.AUTH_TOKEN_SECRET,
        default_ttl_min=resolved_settings.OPERATOR_TOKEN_TTL_MIN,
    )
    edge_store = store or EdgeStore(
        db_path=resolved_settings.LOCAL_DB_PATH,
        workstation_code=resolved_settings.WORKSTATION_CODE,
        vault=vault,
    )
    live_event_bus = LiveEventBus()
    island_evaluator = IslandEvaluator(
        workstation_code=resolved_settings.WORKSTATION_CODE,
        store=edge_store,
        live_event_bus=live_event_bus,
    )
    sync_worker = EdgeSyncWorker(
        settings=resolved_settings,
        store=edge_store,
        http_client=sync_client,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        await edge_store.initialize()
        if resolved_settings.ENABLE_BACKGROUND_SYNC_LOOP or resolved_settings.START_BACKGROUND_SYNC:
            sync_worker.start_background_loop()
        try:
            yield
        finally:
            await sync_worker.stop_background_loop()

    application = FastAPI(
        title="AFS Sulur — Autonomous Workstation Edge Agent",
        version=resolved_settings.APP_VERSION,
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.vault = vault
    application.state.token_service = token_service
    application.state.edge_store = edge_store
    application.state.live_event_bus = live_event_bus
    application.state.island_evaluator = island_evaluator
    application.state.sync_worker = sync_worker

    @application.middleware("http")
    async def enforce_edge_security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'self'"
        return response

    @application.get("/iclock/cdata", response_class=PlainTextResponse)
    @application.get("/iclock/cdata.aspx", response_class=PlainTextResponse)
    async def edge_adms_handshake(
        request: Request,
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
    ) -> PlainTextResponse:
        client_ip = extract_client_ip(
            request.headers,
            request.client.host if request.client else None,
        )
        reported_mac = extract_reported_mac(request.headers, request.query_params)
        try:
            body = await evaluator.handle_adms_handshake(
                raw_sn=request.query_params.get("SN"),
                client_ip=client_ip,
                reported_mac=reported_mac,
            )
        except AdmsDeviceRejectedError as exc:
            return PlainTextResponse(str(exc), status_code=status.HTTP_403_FORBIDDEN)
        return PlainTextResponse(body)

    @application.post("/iclock/cdata", response_class=PlainTextResponse)
    @application.post("/iclock/cdata.aspx", response_class=PlainTextResponse)
    async def edge_adms_push_cdata(
        request: Request,
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
    ) -> PlainTextResponse:
        raw_bytes = await request.body()
        raw_body = raw_bytes.decode("utf-8", errors="replace")
        client_ip = extract_client_ip(
            request.headers,
            request.client.host if request.client else None,
        )
        reported_mac = extract_reported_mac(
            request.headers,
            request.query_params,
            raw_body=raw_body,
        )
        try:
            reply = await evaluator.handle_adms_cdata_post(
                raw_sn=request.query_params.get("SN"),
                table=request.query_params.get("table"),
                stamp=request.query_params.get("Stamp"),
                client_ip=client_ip,
                reported_mac=reported_mac,
                raw_body=raw_body,
            )
        except AdmsDeviceRejectedError as exc:
            return PlainTextResponse(str(exc), status_code=status.HTTP_403_FORBIDDEN)
        return PlainTextResponse(reply)

    @application.get("/iclock/getrequest", response_class=PlainTextResponse)
    @application.get("/iclock/getrequest.aspx", response_class=PlainTextResponse)
    async def edge_adms_getrequest(
        request: Request,
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
    ) -> PlainTextResponse:
        client_ip = extract_client_ip(
            request.headers,
            request.client.host if request.client else None,
        )
        reported_mac = extract_reported_mac(request.headers, request.query_params)
        try:
            reply = await evaluator.handle_adms_getrequest(
                raw_sn=request.query_params.get("SN"),
                client_ip=client_ip,
                reported_mac=reported_mac,
            )
        except AdmsDeviceRejectedError as exc:
            return PlainTextResponse(str(exc), status_code=status.HTTP_403_FORBIDDEN)
        return PlainTextResponse(reply)

    @application.post("/iclock/devicecmd", response_class=PlainTextResponse)
    @application.post("/iclock/devicecmd.aspx", response_class=PlainTextResponse)
    async def edge_adms_devicecmd(
        request: Request,
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
    ) -> PlainTextResponse:
        raw_bytes = await request.body()
        raw_body = raw_bytes.decode("utf-8", errors="replace")
        client_ip = extract_client_ip(
            request.headers,
            request.client.host if request.client else None,
        )
        reported_mac = extract_reported_mac(request.headers, request.query_params)
        try:
            reply = await evaluator.handle_adms_devicecmd(
                raw_sn=request.query_params.get("SN"),
                client_ip=client_ip,
                reported_mac=reported_mac,
                raw_body=raw_body,
            )
        except AdmsDeviceRejectedError as exc:
            return PlainTextResponse(str(exc), status_code=status.HTTP_403_FORBIDDEN)
        return PlainTextResponse(reply)

    @application.get("/iclock/ping", response_class=PlainTextResponse)
    @application.get("/iclock/ping.aspx", response_class=PlainTextResponse)
    @application.post("/iclock/fdata", response_class=PlainTextResponse)
    @application.post("/iclock/fdata.aspx", response_class=PlainTextResponse)
    async def edge_adms_keepalive(
        request: Request,
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
    ) -> PlainTextResponse:
        client_ip = extract_client_ip(
            request.headers,
            request.client.host if request.client else None,
        )
        reported_mac = extract_reported_mac(request.headers, request.query_params)
        await evaluator.touch_device_if_registered(
            raw_sn=request.query_params.get("SN"),
            client_ip=client_ip,
            reported_mac=reported_mac,
        )
        return PlainTextResponse("OK")

    @application.get("/api/v1/edge/status", response_model=EdgeAgentStatusResponse)
    async def get_edge_status(
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
    ) -> EdgeAgentStatusResponse:
        """Return zero-PII workstation connectivity, cache depth, and outbox telemetry."""
        sync_state = await store_dep.get_sync_state()
        counts = await store_dep.get_cache_counts()
        return EdgeAgentStatusResponse(
            workstation_code=cfg.WORKSTATION_CODE,
            assigned_gate_id=cfg.ASSIGNED_GATE_ID,
            operating_mode=sync_state.operating_mode,
            is_hot_standby=cfg.IS_HOT_STANDBY,
            last_synced_watermark=sync_state.last_synced_watermark,
            last_sync_attempt_at=sync_state.last_sync_attempt_at,
            last_sync_success_at=sync_state.last_sync_success_at,
            last_error=sync_state.last_error,
            outbox_pending_count=counts["outbox_pending_count"],
            cached_identities_count=counts["cached_identities_count"],
            cached_vehicles_count=counts["cached_vehicles_count"],
            cached_visitors_count=counts["cached_visitors_count"],
            cached_devices_count=counts["cached_devices_count"],
            last_mirrored_backup_id=sync_state.last_mirrored_backup_id,
            last_mirrored_at=sync_state.last_mirrored_at,
        )

    @application.post("/api/v1/edge/anpr-event", response_model=AnprGateDecisionResponse)
    async def edge_ingest_anpr_event(
        payload: AnprScanEventRequest,
        caller: Annotated[
            OperatorPrincipal | WorkstationNodePrincipal,
            Depends(_require_anpr_caller),
        ],
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
    ) -> AnprGateDecisionResponse:
        """Evaluate RTX 3050 ANPR / sentry plate scan locally on NVMe replica."""
        del caller
        try:
            return await evaluator.process_anpr_scan(payload=payload)
        except InvalidPlateFormatError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @application.post(
        "/api/v1/edge/ba-checks",
        response_model=BreathalyzerCheckResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def edge_record_ba_check(
        payload: BreathalyzerCheckCreateRequest,
        principal: Annotated[
            OperatorPrincipal,
            Depends(
                _require_edge_operator(
                    SystemRole.MASTER_ADMIN,
                    SystemRole.PASS_AUTHORIZER,
                    SystemRole.GATE_SENTRY,
                )
            ),
        ],
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
    ) -> BreathalyzerCheckResponse:
        """Record offline BA check, immediately suspending failed subjects locally."""
        try:
            return await evaluator.record_breathalyzer_check(
                payload=payload,
                actor_service_no=principal.service_no,
            )
        except (EdgeNotFoundError, EdgeConflictError, EdgeValidationError) as exc:
            raise _translate_edge_error(exc) from exc

    @application.post(
        "/api/v1/edge/visitors/{pass_id}/checkout",
        response_model=VisitorPassEdgeCacheItem,
    )
    async def edge_checkout_visitor(
        pass_id: UUID,
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_CHECKOUT_ROLES)),
        ],
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
        payload: VisitorPassCheckoutRequest | None = None,
    ) -> VisitorPassEdgeCacheItem:
        """Close an active visitor pass locally in Island Mode and release RFID card."""
        resolved_payload = payload or VisitorPassCheckoutRequest()
        try:
            return await evaluator.checkout_visitor_pass(
                pass_id=pass_id,
                payload=resolved_payload,
                actor_service_no=principal.service_no,
            )
        except (EdgeNotFoundError, EdgeConflictError, EdgeValidationError) as exc:
            raise _translate_edge_error(exc) from exc

    @application.post("/api/v1/edge/manual-checkout", response_model=ManualCheckoutResponse)
    async def edge_manual_checkout(
        payload: ManualCheckoutRequest,
        principal: Annotated[
            OperatorPrincipal,
            Depends(
                _require_edge_operator(
                    SystemRole.MASTER_ADMIN,
                    SystemRole.PASS_AUTHORIZER,
                    SystemRole.GATE_SENTRY,
                )
            ),
        ],
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
    ) -> ManualCheckoutResponse:
        """Perform offline manual sentry checkout locally and queue outbox event."""
        try:
            return await evaluator.manual_workstation_checkout(
                payload=payload,
                actor_service_no=principal.service_no,
            )
        except (EdgeNotFoundError, EdgeConflictError, EdgeValidationError) as exc:
            raise _translate_edge_error(exc) from exc

    @application.get(
        "/api/v1/edge/gates/{gate_id}/wall-state",
        response_model=GateWallStateSnapshotResponse,
    )
    async def get_edge_gate_wall_state(
        gate_id: str,
        viewer: Annotated[
            OperatorPrincipal | KioskDisplayPrincipal,
            Depends(_require_edge_wall_viewer),
        ],
        bus: Annotated[LiveEventBus, Depends(_get_live_bus)],
    ) -> GateWallStateSnapshotResponse:
        """Serve instant sticky 55-inch HDMI-2 TV snapshot locally in <10ms."""
        del viewer
        return bus.get_gate_wall_snapshot(gate_id)

    @application.websocket("/ws/edge/gates/{gate_id}/wall")
    async def edge_gate_wall_websocket(websocket: WebSocket, gate_id: str) -> None:
        """Stream local gate punches and ANPR events to HDMI-2 55-inch Smart TV."""
        tok = _extract_ws_token(websocket)
        if tok is None:
            await websocket.close(code=1008, reason="Missing or invalid bearer token")
            return
        tok_svc = cast(TokenService, websocket.app.state.token_service)
        try:
            tok_svc.verify_wall_viewer_token(tok, gate_id=gate_id)
        except KioskGateMismatchError:
            await websocket.close(code=1008, reason="Kiosk token gate_id mismatch")
            return
        except AuthenticationError:
            await websocket.close(code=1008, reason="Missing or invalid bearer token")
            return

        await websocket.accept()
        bus = cast(LiveEventBus, websocket.app.state.live_event_bus)
        snapshot = bus.get_gate_wall_snapshot(gate_id)
        initial_event = GateWallLiveEvent(
            event_id=uuid4(),
            event_kind=WallEventKind.HEARTBEAT_STATE,
            gate_id=snapshot.gate_id,
            emitted_at=snapshot.updated_at,
            personnel_banner=snapshot.latest_personnel_banner,
            vehicle_banner=snapshot.latest_vehicle_banner,
        )
        async with bus.subscribe_gate(gate_id) as queue:
            await websocket.send_json(initial_event.model_dump(mode="json"))
            disconnect_task = asyncio.create_task(_wait_for_disconnect(websocket))
            try:
                while True:
                    get_task = asyncio.create_task(queue.get())
                    done, _ = await asyncio.wait(
                        {disconnect_task, get_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if disconnect_task in done:
                        get_task.cancel()
                        with suppress(asyncio.CancelledError):
                            await get_task
                        break
                    event = get_task.result()
                    await websocket.send_json(event.model_dump(mode="json"))
            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                disconnect_task.cancel()
                with suppress(asyncio.CancelledError):
                    await disconnect_task

    return application


app = create_edge_app()
