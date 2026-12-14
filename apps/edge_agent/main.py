"""FastAPI autonomous workstation daemon (/iclock/*, /api/v1/edge/*, /ws/edge/*)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi import (
    Body,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from core_server.logging_guard import configure_logging, get_buffered_system_logs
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
from edge_agent.core_discovery import CoreServerResolver
from edge_agent.edge_store import EdgeStore
from edge_agent.hardware.adb_ba_adapter import (
    AdbBreathalyzerReading,
    AdbCommandError,
    AdbDeviceError,
    AdbRunnerProtocol,
    AdbValidationError,
    WorkstationAdbBreathalyzerAdapter,
    _parse_device_timestamp,
)
from edge_agent.hardware.anpr_edge_adapter import EdgeAnprAdapter
from edge_agent.hardware.qr_reader_adapter import (
    EdgeHardwareDisabledError,
    QrDecodeError,
    QrSerialListenerProtocol,
    WorkstationQrReaderAdapter,
)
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
from edge_agent.upstream_bridge import UpstreamBridge
from shared_contracts.enums import (
    BreathalyzerResult,
    EdgeHardwareDeviceState,
    EdgeHardwareEventKind,
    SystemRole,
    WallEventKind,
)
from shared_contracts.schemas import (
    AdbBreathalyzerCaptureRequest,
    AdbBreathalyzerStatusResponse,
    AnprGateDecisionResponse,
    AnprScanEventRequest,
    BreathalyzerCheckCreateRequest,
    BreathalyzerCheckResponse,
    EdgeAgentStatusResponse,
    EdgeAnprIngestResponse,
    EdgeHardwareCapabilitiesResponse,
    EdgeHardwareLiveEvent,
    EdgeWorkstationSetupProfileRequest,
    EdgeWorkstationSetupProfileResponse,
    GateWallLiveEvent,
    GateWallStateSnapshotResponse,
    LocalQrDecodeRequest,
    LocalQrDecodeResponse,
    ManualCheckoutRequest,
    ManualCheckoutResponse,
    RecentFrtPunchesResponse,
    RecentFrtPunchItem,
    SystemLogEntryItem,
    SystemLogsPageResponse,
    VisitorPassCheckoutRequest,
    VisitorPassEdgeCacheItem,
    WorkstationBaConfigResponse,
    WorkstationBaConfigUpdateRequest,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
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


_ALL_OPERATOR_ROLES = tuple(SystemRole)


class EdgeHardwareEventBus:
    """In-memory pub/sub bus streaming workstation hardware events over WebSocket."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[EdgeHardwareLiveEvent]] = set()

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[EdgeHardwareLiveEvent]]:
        queue: asyncio.Queue[EdgeHardwareLiveEvent] = asyncio.Queue(maxsize=128)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    def publish(self, event: EdgeHardwareLiveEvent) -> None:
        for queue in tuple(self._subscribers):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with suppress(asyncio.QueueFull):
                queue.put_nowait(event)


def _build_safe_cors_origins(settings: EdgeSettings) -> list[str]:
    candidates = [
        "http://127.0.0.1:8085",
        "http://localhost:8085",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ]
    parsed_core = urlsplit(settings.CORE_SERVER_URL)
    if parsed_core.scheme in {"http", "https"} and parsed_core.netloc:
        candidates.append(f"{parsed_core.scheme}://{parsed_core.netloc}")
    for raw in settings.ALLOWED_CORS_ORIGINS:
        cleaned = raw.strip().rstrip("/")
        if cleaned and cleaned != "*":
            candidates.append(cleaned)
    deduped: list[str] = []
    for origin in candidates:
        if origin not in deduped:
            deduped.append(origin)
    return deduped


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


def _get_qr_adapter(request: Request) -> WorkstationQrReaderAdapter:
    return cast(WorkstationQrReaderAdapter, request.app.state.qr_adapter)


def _get_adb_ba_adapter(request: Request) -> WorkstationAdbBreathalyzerAdapter:
    return cast(WorkstationAdbBreathalyzerAdapter, request.app.state.adb_ba_adapter)


def _get_anpr_adapter(request: Request) -> EdgeAnprAdapter:
    return cast(EdgeAnprAdapter, request.app.state.anpr_adapter)


def _get_upstream_bridge(request: Request) -> UpstreamBridge:
    return cast(UpstreamBridge, request.app.state.upstream_bridge)


def _get_sync_worker(request: Request) -> EdgeSyncWorker:
    return cast(EdgeSyncWorker, request.app.state.sync_worker)


def _get_ba_bridge_state(request: Request) -> dict[str, Any]:
    return cast(dict[str, Any], request.app.state.ba_bridge_state)


def _get_hw_bus(request: Request) -> EdgeHardwareEventBus:
    return cast(EdgeHardwareEventBus, request.app.state.hardware_event_bus)


def _get_core_resolver(request: Request) -> CoreServerResolver:
    return cast(CoreServerResolver, request.app.state.core_resolver)


def _require_local_adb_loopback(
    request: Request,
    cfg: Annotated[EdgeSettings, Depends(_get_settings)],
) -> None:
    if not cfg.ENABLE_LOCAL_ADB_BA:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Local ADB Breathalyzer bridge is disabled on this workstation",
        )
    client_host = request.client.host if request.client else ""
    if client_host not in {"127.0.0.1", "::1", "testclient"} or request.headers.get(
        "x-forwarded-for"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="ADB USB BA bridge accepts only local loopback connections",
        )


def _format_punch_for_apk(item: RecentFrtPunchItem) -> dict[str, Any]:
    label = (
        f"{item.rank_or_title} {item.full_name}".strip() if item.rank_or_title else item.full_name
    )
    return {
        "employee_id": item.employee_id,
        "employee_name": label,
        "display_pass_code": item.display_pass_code,
        "identity_id": str(item.identity_id) if item.identity_id else None,
        "gate_id": item.gate_id,
        "device_serial": item.device_serial,
        "device_display_name": item.device_display_name,
        "rank_or_title": item.rank_or_title,
        "decision": item.decision.value,
        "resulting_presence": item.resulting_presence.value if item.resulting_presence else None,
        "tx_id": int(item.tx_id.int % 2_000_000_000) or 1,
        "time_short": item.event_time.astimezone(_IST_TZ).strftime("%H:%M"),
        "event_time": item.event_time.isoformat(),
    }


def _resolve_ba_gate_id(
    armed_gate: str | None,
    default_gate: str,
    fallback_gate: str = "G2_MAIN",
) -> str:
    cleaned = (armed_gate or "").strip().upper()
    if cleaned and cleaned not in {"ALL", "QRT_HANDHELD"} and cleaned.startswith("G"):
        return cleaned
    cleaned_default = (default_gate or "").strip().upper()
    if cleaned_default and cleaned_default != "ALL":
        return cleaned_default
    return fallback_gate


async def _clear_armed_ba_session(
    *,
    cfg: EdgeSettings,
    adb_dep: WorkstationAdbBreathalyzerAdapter | None,
    sync_worker: EdgeSyncWorker,
    ba_state: dict[str, Any],
    device_serial: str | None = None,
    event_note: str | None = None,
    auto_open_popup: bool = False,
    mark_cleared: bool = True,
) -> None:
    """Clear armed BA subject from RAM, sync worker, and attached SC806 device."""
    prev_armed = cast(dict[str, Any] | None, ba_state.get("armed_session"))
    if prev_armed is not None:
        prev_uid = str(prev_armed.get("session_uid") or "").strip()
        if prev_uid:
            ba_state["last_resolved_session_uid"] = prev_uid
            if mark_cleared:
                cleared_uids = cast(set[str], ba_state.setdefault("cleared_session_uids", set()))
                if len(cleared_uids) > 500:
                    cleared_uids.clear()
                cleared_uids.add(prev_uid)
    ba_state["armed_session"] = None
    sync_worker.set_armed_ba_session(False, None)
    if adb_dep is None or not adb_dep.enabled:
        return
    active_gate, active_dir, _, active_grace = await sync_worker.get_ba_settings()
    target_serial = device_serial
    if target_serial is None:
        health = await adb_dep.probe_device_health()
        if health.state is EdgeHardwareDeviceState.CONNECTED_READY:
            target_serial = health.device_serial
    if target_serial is not None:
        await adb_dep.clear_stale_session_files(target_serial, force=True)
        adb_dep.invalidate_device_session_caches(target_serial)
        await adb_dep.trigger_device_popup(
            target_serial,
            gate_id=active_gate,
            workstation_code=cfg.WORKSTATION_CODE,
            auto_open=auto_open_popup,
            roster_count=0,
            armed_session=None,
            event_note=event_note,
            punch_direction=active_dir,
            disconnect_grace_sec=active_grace,
        )


def _prune_recent_live_captures(ba_state: dict[str, Any]) -> list[dict[str, Any]]:
    cutoff = datetime.now(UTC) - timedelta(minutes=20)
    entries = cast(list[dict[str, Any]], ba_state.setdefault("recent_live_captures", []))
    fresh = [item for item in entries if cast(datetime, item["recorded_at"]) >= cutoff]
    ba_state["recent_live_captures"] = fresh
    return fresh


def _append_live_capture_marker(
    ba_state: dict[str, Any],
    *,
    bac_val: float,
    captured_at: datetime,
    session_uid: str | None = None,
    employee_id: str | None = None,
    display_pass_code: str | None = None,
) -> None:
    recent_list = _prune_recent_live_captures(ba_state)
    now_utc = datetime.now(UTC)
    recent_list.append(
        {
            "bac": float(bac_val),
            "captured_at": captured_at,
            "recorded_at": now_utc,
        }
    )
    if session_uid:
        completed = cast(set[str], ba_state.setdefault("completed_session_uids", set()))
        if len(completed) > 500:
            completed.clear()
        completed.add(session_uid)
    ba_state["last_live_signal"] = {
        "bac": float(bac_val),
        "recorded_at": now_utc,
        "session_uid": session_uid,
        "employee_id": employee_id,
        "display_pass_code": display_pass_code,
    }


def _is_duplicate_live_signal(
    ba_state: dict[str, Any],
    bac_val: float,
    *,
    emp_hint: str | None = None,
    session_uid: str | None = None,
    window_sec: float = 12.0,
) -> bool:
    completed = cast(set[str], ba_state.get("completed_session_uids") or set())
    if session_uid and session_uid in completed:
        return True
    if ba_state.get("armed_session") is not None:
        return False
    last_sig = cast(dict[str, Any] | None, ba_state.get("last_live_signal"))
    if not last_sig:
        return False
    rec_at = cast(datetime, last_sig["recorded_at"])
    age_sec = (datetime.now(UTC) - rec_at).total_seconds()
    if age_sec >= window_sec:
        return False
    if abs(float(last_sig["bac"]) - float(bac_val)) < 0.01:
        return True
    if emp_hint:
        last_emp = str(last_sig.get("employee_id") or "").strip()
        last_code = str(last_sig.get("display_pass_code") or "").strip()
        if emp_hint in {x for x in (last_emp, last_code) if x}:
            return True
    return False


def _consume_matching_live_capture(
    ba_state: dict[str, Any],
    bac_val: float,
    xls_captured_at: datetime,
) -> bool:
    entries = _prune_recent_live_captures(ba_state)
    best_idx: int | None = None
    best_diff = 1e9
    for idx, item in enumerate(entries):
        if abs(float(item["bac"]) - float(bac_val)) >= 0.01:
            continue
        cap_dt = cast(datetime, item["captured_at"])
        diff = abs((cap_dt - xls_captured_at).total_seconds())
        if diff <= 180.0 and diff < best_diff:
            best_diff = diff
            best_idx = idx
    if best_idx is not None:
        entries.pop(best_idx)
        return True
    return False


async def _record_and_publish_ba_result(
    *,
    cfg: EdgeSettings,
    store_dep: EdgeStore,
    evaluator: IslandEvaluator,
    bridge: UpstreamBridge,
    hw_bus: EdgeHardwareEventBus,
    sync_worker: EdgeSyncWorker,
    ba_state: dict[str, Any],
    bac_mg_per_100ml: float,
    captured_at: datetime,
    analyzer_serial_no: str,
    employee_hint: str | None,
    identity_id_hint: UUID | None = None,
    gate_hint: str | None = None,
    actor_service_no: str = "BA-USB-AUTO",
    notes: str | None = None,
    dedup_key: str | None = None,
    adb_dep: WorkstationAdbBreathalyzerAdapter | None = None,
    device_serial_hint: str | None = None,
    session_uid_hint: str | None = None,
) -> tuple[bool, str, BreathalyzerCheckResponse | None]:
    saved_keys = cast(set[str], ba_state["saved_capture_keys"])
    if dedup_key and dedup_key in saved_keys:
        return (False, "Already synced", None)

    target_identity_id = identity_id_hint
    matched_name = "No User Selected"
    matched_code = ""
    armed = cast(dict[str, Any] | None, ba_state.get("armed_session"))
    armed_uid = str(armed.get("session_uid") or "").strip() or None if armed else None
    used_uid = session_uid_hint or armed_uid
    cleared_uids = cast(set[str], ba_state.get("cleared_session_uids") or set())
    if used_uid and used_uid in cleared_uids:
        employee_hint = None

    if target_identity_id is None and employee_hint:
        cached = await store_dep.get_identity_by_code_or_pin(employee_hint)
        if cached is not None:
            target_identity_id = cached.id
            matched_name = (
                f"{cached.rank_or_title} {cached.full_name}".strip()
                if cached.rank_or_title
                else cached.full_name
            )
            matched_code = cached.display_pass_code
            gate_hint = gate_hint or cached.last_gate_id

    if target_identity_id is None and armed is not None:
        armed_id_raw = armed.get("identity_id")
        if armed_id_raw:
            with suppress(ValueError):
                target_identity_id = UUID(str(armed_id_raw))
        if target_identity_id is None and armed.get("employee_id"):
            cached_armed = await store_dep.get_identity_by_code_or_pin(str(armed["employee_id"]))
            if cached_armed is not None:
                target_identity_id = cached_armed.id
                matched_code = cached_armed.display_pass_code
        matched_name = str(armed.get("employee_name") or matched_name)
        matched_code = matched_code or str(
            armed.get("display_pass_code") or armed.get("employee_id") or ""
        )
        gate_hint = gate_hint or cast(str | None, armed.get("gate_id"))

    if target_identity_id is None:
        return (False, matched_name, None)

    if matched_name in {"No User Selected", "Unassigned Subject"} or not matched_code:
        cached = await store_dep.get_identity_by_id(target_identity_id)
        if cached is not None:
            if matched_name in {"No User Selected", "Unassigned Subject"}:
                matched_name = (
                    f"{cached.rank_or_title} {cached.full_name}".strip()
                    if cached.rank_or_title
                    else cached.full_name
                )
            matched_code = matched_code or cached.display_pass_code

    active_ba_gate = await sync_worker.get_active_ba_gate_id()
    clamped_bac = max(0.0, min(500.0, round(float(bac_mg_per_100ml), 3)))
    result = (
        BreathalyzerResult.PASS_ZERO_BAC
        if clamped_bac == 0.0
        else BreathalyzerResult.FAIL_POSITIVE_BAC
    )
    ba_req = BreathalyzerCheckCreateRequest(
        gate_id=_resolve_ba_gate_id(gate_hint, active_ba_gate, cfg.ASSIGNED_GATE_ID),
        device_serial=cfg.WORKSTATION_CODE,
        analyzer_serial_no=analyzer_serial_no.upper(),
        subject_identity_id=target_identity_id,
        subject_visitor_pass_id=None,
        bac_mg_per_100ml=clamped_bac,
        result=result,
        conducted_by_service_no=actor_service_no,
        notes=notes,
        checked_at=captured_at,
    )
    response, outbox_item = await evaluator.record_breathalyzer_check_with_outbox(
        payload=ba_req,
        actor_service_no=actor_service_no,
    )
    await bridge.dispatch_event(outbox_item, already_enqueued=True)
    if dedup_key:
        if len(saved_keys) > 500:
            saved_keys.clear()
        saved_keys.add(dedup_key)

    mode_label = (
        "Passive"
        if notes and "passive" in notes.lower()
        else ("Auto" if notes and "auto" in notes.lower() else actor_service_no)
    )
    local_record = {
        "id": str(response.id),
        "checked_at": response.checked_at.isoformat(),
        "time_short": response.checked_at.astimezone(_IST_TZ).strftime("%H:%M"),
        "gate_id": response.gate_id,
        "subject_name": matched_name,
        "subject_code": matched_code,
        "bac_mg_per_100ml": response.bac_mg_per_100ml,
        "result": response.result.value,
        "test_mode": mode_label,
        "notes": notes or "",
    }
    recent_records = await store_dep.append_recent_ba_record(local_record)
    if adb_dep is not None and adb_dep.enabled and device_serial_hint:
        await adb_dep.sync_records_to_device(device_serial_hint, records=recent_records)
        await adb_dep.notify_records_updated(device_serial_hint)

    if used_uid:
        completed = cast(set[str], ba_state.setdefault("completed_session_uids", set()))
        if len(completed) > 500:
            completed.clear()
        completed.add(used_uid)
        ba_state["last_resolved_session_uid"] = used_uid

    result_tag = "PASS" if result is BreathalyzerResult.PASS_ZERO_BAC else "FAIL"
    clear_note = (
        f"Recorded {clamped_bac:.2f} mg ({result_tag}) for {matched_name} · "
        "Selection cleared — select next user."
    )
    await _clear_armed_ba_session(
        cfg=cfg,
        adb_dep=adb_dep,
        sync_worker=sync_worker,
        ba_state=ba_state,
        device_serial=device_serial_hint,
        event_note=clear_note,
        auto_open_popup=False,
        mark_cleared=False,
    )
    hw_bus.publish(
        EdgeHardwareLiveEvent(
            event_id=uuid4(),
            event_kind=EdgeHardwareEventKind.ADB_BA_CHECK_CAPTURED,
            workstation_code=cfg.WORKSTATION_CODE,
            gate_id=ba_req.gate_id,
            emitted_at=response.checked_at,
            ba_check_result=response,
            ba_gate_id=active_ba_gate,
            ba_armed_active=False,
            ba_event_note=clear_note,
        )
    )
    return (True, matched_name, response)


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
    adb_runner: AdbRunnerProtocol | None = None,
    qr_serial_listener: QrSerialListenerProtocol | None = None,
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
    hardware_event_bus = EdgeHardwareEventBus()
    island_evaluator = IslandEvaluator(
        workstation_code=resolved_settings.WORKSTATION_CODE,
        store=edge_store,
        live_event_bus=live_event_bus,
    )
    adb_ba_adapter = WorkstationAdbBreathalyzerAdapter(
        enabled=resolved_settings.ENABLE_LOCAL_ADB_BA,
        adb_binary=resolved_settings.ADB_BINARY_PATH,
        target_serial=resolved_settings.resolved_adb_serial,
        command_timeout_sec=resolved_settings.ADB_COMMAND_TIMEOUT_SEC,
        runner=adb_runner,
    )
    core_resolver = CoreServerResolver(settings=resolved_settings, store=edge_store)
    sync_worker = EdgeSyncWorker(
        settings=resolved_settings,
        store=edge_store,
        http_client=sync_client,
        adb_ba_adapter=adb_ba_adapter,
        hardware_event_bus=hardware_event_bus,
        core_resolver=core_resolver,
    )
    upstream_bridge = UpstreamBridge(
        settings=resolved_settings,
        store=edge_store,
        sync_worker=sync_worker,
        core_resolver=core_resolver,
    )

    async def _publish_serial_qr(decoded: LocalQrDecodeResponse) -> None:
        hardware_event_bus.publish(
            EdgeHardwareLiveEvent(
                event_id=uuid4(),
                event_kind=EdgeHardwareEventKind.LOCAL_QR_DECODED,
                workstation_code=resolved_settings.WORKSTATION_CODE,
                gate_id=resolved_settings.ASSIGNED_GATE_ID,
                emitted_at=decoded.decoded_at,
                qr_decoded=decoded,
            )
        )

    qr_adapter = WorkstationQrReaderAdapter(
        enabled=resolved_settings.ENABLE_LOCAL_QR_READER,
        auth_token_secret=resolved_settings.AUTH_TOKEN_SECRET,
        serial_device_path=resolved_settings.QR_SERIAL_DEVICE_PATH,
        serial_listener=qr_serial_listener,
        on_decoded=_publish_serial_qr,
    )
    anpr_adapter = EdgeAnprAdapter(
        enabled=resolved_settings.ENABLE_LOCAL_ANPR,
        camera_ids=resolved_settings.resolved_anpr_cameras,
        dedup_window_sec=resolved_settings.ANPR_DEDUP_WINDOW_SEC,
        evaluator=island_evaluator,
        upstream_bridge=upstream_bridge,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        await edge_store.initialize()
        await core_resolver.load_persisted()
        if (
            resolved_settings.AUTO_DISCOVER_CORE_SERVER
            and resolved_settings.APP_ENV != "test"
            and sync_client is None
        ):
            with suppress(Exception):
                await core_resolver.discover_and_update()
        if resolved_settings.ENABLE_BACKGROUND_SYNC_LOOP or resolved_settings.START_BACKGROUND_SYNC:
            sync_worker.start_background_loop()
        qr_adapter.start_serial_listener()
        try:
            yield
        finally:
            await qr_adapter.stop_serial_listener()
            await sync_worker.stop_background_loop()

    application = FastAPI(
        title="AFS Sulur — Autonomous Workstation Edge Agent",
        version=resolved_settings.APP_VERSION,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.vault = vault
    application.state.token_service = token_service
    application.state.edge_store = edge_store
    application.state.live_event_bus = live_event_bus
    application.state.hardware_event_bus = hardware_event_bus
    application.state.island_evaluator = island_evaluator
    application.state.core_resolver = core_resolver
    application.state.sync_worker = sync_worker
    application.state.upstream_bridge = upstream_bridge
    application.state.qr_adapter = qr_adapter
    application.state.adb_ba_adapter = adb_ba_adapter
    application.state.anpr_adapter = anpr_adapter
    ba_bridge_state: dict[str, Any] = {
        "armed_session": None,
        "last_live_capture": None,
        "recent_live_captures": [],
        "saved_capture_keys": set(),
        "last_synced_xls_serial_no": None,
        "xls_last_stat": None,
        "ba_capture_lock": asyncio.Lock(),
    }
    application.state.ba_bridge_state = ba_bridge_state

    async def _on_sc806_xls_activity(serial: str, xls_stat: str) -> None:
        lock = cast(asyncio.Lock, ba_bridge_state["ba_capture_lock"])
        async with lock:
            if ba_bridge_state.get("xls_last_stat") == xls_stat:
                return
            try:
                records = await adb_ba_adapter.pull_xls_records(serial)
            except (AdbDeviceError, AdbCommandError):
                return
            ba_bridge_state["xls_last_stat"] = xls_stat
            if not records:
                return
            sorted_recs = sorted(records, key=lambda r: r.serial_no)
            latest_sn = sorted_recs[-1].serial_no
            last_sn = cast(int | None, ba_bridge_state.get("last_synced_xls_serial_no"))
            if last_sn is None:
                ba_bridge_state["last_synced_xls_serial_no"] = latest_sn
                return
            if latest_sn < last_sn:
                last_sn = 0
            new_recs = [r for r in sorted_recs if r.serial_no > last_sn]
            if not new_recs:
                return
            ba_bridge_state["last_synced_xls_serial_no"] = latest_sn
            health = await adb_ba_adapter.probe_device_health()
            clock_off = health.clock_offset_sec or 0.0
            for rec in new_recs:
                captured_at = _parse_device_timestamp(rec.date, rec.time, clock_off)
                if _consume_matching_live_capture(ba_bridge_state, rec.value, captured_at):
                    continue
                if ba_bridge_state.get("armed_session") is None:
                    # Ignore tests taken without a selected user to avoid popup noise.
                    continue
                dedup_key = f"XLS:{serial}:{rec.serial_no}"
                await _record_and_publish_ba_result(
                    cfg=resolved_settings,
                    store_dep=edge_store,
                    evaluator=island_evaluator,
                    bridge=upstream_bridge,
                    hw_bus=hardware_event_bus,
                    sync_worker=sync_worker,
                    ba_state=ba_bridge_state,
                    bac_mg_per_100ml=rec.value,
                    captured_at=captured_at,
                    analyzer_serial_no=(rec.device_no or f"SC806-{serial}").upper(),
                    employee_hint=None,
                    actor_service_no="BA-USB-SYNC",
                    notes=f"SC806 XLS #{rec.serial_no} ({rec.test_mode})",
                    dedup_key=dedup_key,
                    adb_dep=adb_ba_adapter,
                    device_serial_hint=serial,
                )

    async def _on_sc806_live_logcat_blow(serial: str, bac_val: float, test_mode: str) -> None:
        lock = cast(asyncio.Lock, ba_bridge_state["ba_capture_lock"])
        async with lock:
            armed_snap = cast(dict[str, Any] | None, ba_bridge_state.get("armed_session"))
            armed_uid = (
                str(armed_snap.get("session_uid") or "").strip() or None if armed_snap else None
            )
            if _is_duplicate_live_signal(
                ba_bridge_state,
                bac_val,
                session_uid=armed_uid,
                window_sec=12.0,
            ):
                return
            last_sig = cast(dict[str, Any] | None, ba_bridge_state.get("last_live_signal"))
            if armed_snap is None and last_sig is not None:
                sig_age = (
                    datetime.now(UTC) - cast(datetime, last_sig["recorded_at"])
                ).total_seconds()
                if sig_age < 8.0:
                    return
            now_utc = datetime.now(UTC)
            saved, matched_name, _ = await _record_and_publish_ba_result(
                cfg=resolved_settings,
                store_dep=edge_store,
                evaluator=island_evaluator,
                bridge=upstream_bridge,
                hw_bus=hardware_event_bus,
                sync_worker=sync_worker,
                ba_state=ba_bridge_state,
                bac_mg_per_100ml=bac_val,
                captured_at=now_utc,
                analyzer_serial_no=f"SC806-{serial}",
                employee_hint=None,
                actor_service_no="BA-USB-LOGCAT",
                notes=f"SC806 Live ({test_mode})",
                dedup_key=None,
                adb_dep=adb_ba_adapter,
                device_serial_hint=serial,
                session_uid_hint=armed_uid,
            )
            if saved:
                _append_live_capture_marker(
                    ba_bridge_state,
                    bac_val=bac_val,
                    captured_at=now_utc,
                    session_uid=armed_uid,
                    employee_id=(str(armed_snap.get("employee_id") or "") if armed_snap else None),
                    display_pass_code=(
                        str(armed_snap.get("display_pass_code") or "") if armed_snap else None
                    ),
                )
            elif matched_name == "No User Selected":
                # Ignore blows captured while no user is selected.
                return

    sync_worker.set_xls_activity_handler(_on_sc806_xls_activity)
    sync_worker.set_live_logcat_handler(_on_sc806_live_logcat_blow)

    application.add_middleware(
        CORSMiddleware,
        allow_origins=_build_safe_cors_origins(resolved_settings),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Approver-Biometric-Ticket"],
    )

    _ui_csp = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self'; connect-src 'self' ws: wss:; "
        "frame-src 'self' blob: data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
    )

    @application.middleware("http")
    async def enforce_edge_security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith(("/api/", "/iclock/")):
            response.headers["Content-Security-Policy"] = "default-src 'self'"
        else:
            response.headers["Content-Security-Policy"] = _ui_csp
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

    @application.get(
        "/api/v1/edge/hardware/capabilities",
        response_model=EdgeHardwareCapabilitiesResponse,
    )
    async def get_edge_hardware_capabilities(
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        qr_dep: Annotated[WorkstationQrReaderAdapter, Depends(_get_qr_adapter)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        anpr_dep: Annotated[EdgeAnprAdapter, Depends(_get_anpr_adapter)],
    ) -> EdgeHardwareCapabilitiesResponse:
        """Report local peripheral capabilities and live USB ADB / ANPR readiness."""
        del principal
        sync_state = await store_dep.get_sync_state()
        adb_health = await adb_dep.probe_device_health()
        ba_gate_id, ba_punch_dir, ba_dev_serials, ba_grace_sec = await sync_dep.get_ba_settings()
        first_time_setup = (
            await store_dep.is_ba_device_first_time(adb_health.device_serial)
            if adb_health.state is EdgeHardwareDeviceState.CONNECTED_READY
            and adb_health.device_serial
            else False
        )
        return EdgeHardwareCapabilitiesResponse(
            workstation_code=cfg.WORKSTATION_CODE,
            assigned_gate_id=cfg.ASSIGNED_GATE_ID,
            ba_gate_id=ba_gate_id,
            ba_punch_direction=ba_punch_dir,
            ba_device_serials=ba_dev_serials,
            ba_disconnect_grace_sec=ba_grace_sec,
            operating_mode=sync_state.operating_mode,
            qr_reader_enabled=qr_dep.enabled,
            qr_serial_device_path=cfg.QR_SERIAL_DEVICE_PATH,
            adb_ba_enabled=adb_dep.enabled,
            adb_ba_status=adb_health.state,
            adb_device_serial=adb_health.device_serial,
            adb_device_model=adb_health.device_model,
            ba_first_time_setup_required=first_time_setup,
            anpr_enabled=anpr_dep.enabled,
            anpr_cameras=anpr_dep.get_camera_health(),
        )

    @application.post(
        "/api/v1/edge/hardware/qr/decode",
        response_model=LocalQrDecodeResponse,
    )
    async def edge_hardware_decode_qr(
        payload: LocalQrDecodeRequest,
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        qr_dep: Annotated[WorkstationQrReaderAdapter, Depends(_get_qr_adapter)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
    ) -> LocalQrDecodeResponse:
        """Decode Aadhaar/PAN/Visitor QR or AFS1 sticky-slip strictly in workstation RAM."""
        del principal
        try:
            decoded = qr_dep.decode(
                payload.raw_qr_payload,
                strict_mode=payload.strict_mode,
                verify_sticky_slip=payload.verify_sticky_slip,
            )
        except EdgeHardwareDisabledError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except QrDecodeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        hw_bus.publish(
            EdgeHardwareLiveEvent(
                event_id=uuid4(),
                event_kind=EdgeHardwareEventKind.LOCAL_QR_DECODED,
                workstation_code=cfg.WORKSTATION_CODE,
                gate_id=cfg.ASSIGNED_GATE_ID,
                emitted_at=decoded.decoded_at,
                qr_decoded=decoded,
            )
        )
        return decoded

    @application.get(
        "/api/v1/edge/hardware/ba/status",
        response_model=AdbBreathalyzerStatusResponse,
    )
    async def get_edge_hardware_ba_status(
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
    ) -> AdbBreathalyzerStatusResponse:
        """Return live USB Android ADB Breathalyzer readiness and battery telemetry."""
        del principal
        return await adb_dep.probe_device_health()

    @application.post(
        "/api/v1/edge/hardware/ba/capture-and-submit",
        response_model=BreathalyzerCheckResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def edge_hardware_capture_and_submit_ba(
        payload: AdbBreathalyzerCaptureRequest,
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
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
        bridge: Annotated[UpstreamBridge, Depends(_get_upstream_bridge)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
    ) -> BreathalyzerCheckResponse:
        """Capture BAC from local ADB Breathalyzer, enforce locally, and push upstream."""
        if not adb_dep.enabled:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Local ADB Breathalyzer bridge is disabled on this workstation",
            )
        lock = cast(asyncio.Lock, ba_state["ba_capture_lock"])
        async with lock:
            reading: AdbBreathalyzerReading | None = None
            live_mem = cast(dict[str, Any] | None, ba_state.get("last_live_capture"))
            if not payload.refused_test and live_mem is not None:
                captured_at_mem = cast(datetime | None, live_mem.get("captured_at"))
                if captured_at_mem is not None and (
                    datetime.now(UTC) - captured_at_mem
                ) <= timedelta(seconds=90):
                    health = await adb_dep.probe_device_health()
                    if (
                        health.state is EdgeHardwareDeviceState.CONNECTED_READY
                        and health.device_serial
                    ):
                        bac_mem = round(float(live_mem["value"]), 3)
                        reading = AdbBreathalyzerReading(
                            bac_mg_per_100ml=bac_mem,
                            result=(
                                BreathalyzerResult.PASS_ZERO_BAC
                                if bac_mem == 0.0
                                else BreathalyzerResult.FAIL_POSITIVE_BAC
                            ),
                            analyzer_serial_no=(
                                payload.analyzer_serial_no or f"SC806-{health.device_serial}"
                            ).upper(),
                            device_serial=health.device_serial,
                            test_mode=str(live_mem.get("test_mode") or "Auto"),
                            captured_at=captured_at_mem,
                            source_kind="LIVE_CAPTURE_MEM",
                        )

            if reading is None:
                try:
                    reading = await adb_dep.capture_ba_reading(
                        analyzer_serial_override=payload.analyzer_serial_no,
                        refused_test=payload.refused_test,
                    )
                except EdgeHardwareDisabledError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT, detail=str(exc)
                    ) from exc
                except AdbValidationError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
                except (AdbDeviceError, AdbCommandError) as exc:
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail=str(exc),
                    ) from exc

            active_ba_gate = await sync_dep.get_active_ba_gate_id()
            ba_req = BreathalyzerCheckCreateRequest(
                gate_id=_resolve_ba_gate_id(payload.gate_id, active_ba_gate, cfg.ASSIGNED_GATE_ID),
                device_serial=cfg.WORKSTATION_CODE,
                analyzer_serial_no=reading.analyzer_serial_no,
                subject_identity_id=payload.subject_identity_id,
                subject_visitor_pass_id=payload.subject_visitor_pass_id,
                bac_mg_per_100ml=reading.bac_mg_per_100ml,
                result=reading.result,
                conducted_by_service_no=payload.conducted_by_service_no or principal.service_no,
                notes=payload.notes,
                checked_at=reading.captured_at,
            )
            try:
                response, outbox_item = await evaluator.record_breathalyzer_check_with_outbox(
                    payload=ba_req,
                    actor_service_no=principal.service_no,
                )
            except (EdgeNotFoundError, EdgeConflictError, EdgeValidationError) as exc:
                raise _translate_edge_error(exc) from exc

            await bridge.dispatch_event(outbox_item, already_enqueued=True)
            ba_state["last_live_capture"] = None
            if reading.source_kind == "BIFF8_XLS" and reading.device_serial:
                with suppress(AdbDeviceError, AdbCommandError):
                    xls_recs = await adb_dep.pull_xls_records(reading.device_serial)
                    if xls_recs:
                        ba_state["last_synced_xls_serial_no"] = max(r.serial_no for r in xls_recs)
            subject_label = "Selected Subject"
            prev_armed = cast(dict[str, Any] | None, ba_state.get("armed_session"))
            prev_uid = (
                str(prev_armed.get("session_uid") or "").strip() or None if prev_armed else None
            )
            subject_code: str | None = (
                str(prev_armed.get("display_pass_code") or "") if prev_armed else None
            )
            if payload.subject_identity_id is not None:
                cached = await store_dep.get_identity_by_id(payload.subject_identity_id)
                if cached is not None:
                    subject_label = (
                        f"{cached.rank_or_title} {cached.full_name}".strip()
                        if cached.rank_or_title
                        else cached.full_name
                    )
                    subject_code = cached.display_pass_code
            clear_note = (
                f"Recorded {ba_req.bac_mg_per_100ml:.2f} mg for {subject_label} · "
                "Selection cleared — select next user."
            )
            _append_live_capture_marker(
                ba_state,
                bac_val=ba_req.bac_mg_per_100ml,
                captured_at=response.checked_at,
                session_uid=prev_uid,
                employee_id=(str(prev_armed.get("employee_id") or "") if prev_armed else None),
                display_pass_code=subject_code,
            )
            await _clear_armed_ba_session(
                cfg=cfg,
                adb_dep=adb_dep,
                sync_worker=sync_dep,
                ba_state=ba_state,
                device_serial=reading.device_serial,
                event_note=clear_note,
                auto_open_popup=False,
                mark_cleared=False,
            )
            hw_bus.publish(
                EdgeHardwareLiveEvent(
                    event_id=uuid4(),
                    event_kind=EdgeHardwareEventKind.ADB_BA_CHECK_CAPTURED,
                    workstation_code=cfg.WORKSTATION_CODE,
                    gate_id=ba_req.gate_id,
                    emitted_at=response.checked_at,
                    ba_check_result=response,
                    ba_gate_id=active_ba_gate,
                    ba_armed_active=False,
                    ba_event_note=clear_note,
                )
            )
            return response

    @application.get("/api/v1/edge/hardware/ba/devices")
    async def list_edge_ba_devices(
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
    ) -> list[dict[str, Any]]:
        """Return locally cached ADMS FRT terminals for BA device filtering."""
        del principal
        return await store_dep.list_cached_devices()

    @application.get(
        "/api/v1/edge/hardware/ba/config",
        response_model=WorkstationBaConfigResponse,
    )
    async def get_edge_ba_config(
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
    ) -> WorkstationBaConfigResponse:
        """Return workstation BA test configuration and active armed subject."""
        del principal
        ba_gate_id, ba_dir, ba_serials, ba_grace = await sync_dep.get_ba_settings()
        armed = cast(dict[str, Any] | None, ba_state.get("armed_session"))
        health = await adb_dep.probe_device_health() if adb_dep.enabled else None
        dev_serial = (
            health.device_serial
            if health is not None and health.state is EdgeHardwareDeviceState.CONNECTED_READY
            else None
        )
        first_time_setup = (
            await store_dep.is_ba_device_first_time(dev_serial) if dev_serial else False
        )
        return WorkstationBaConfigResponse(
            workstation_code=cfg.WORKSTATION_CODE,
            assigned_gate_id=cfg.ASSIGNED_GATE_ID,
            ba_gate_id=ba_gate_id,
            punch_direction=ba_dir,
            device_serials=ba_serials,
            disconnect_grace_sec=ba_grace,
            ba_device_serial=dev_serial,
            ba_first_time_setup_required=first_time_setup,
            armed_active=armed is not None,
            armed_employee_name=str(armed.get("employee_name")) if armed else None,
            armed_pass_code=(
                str(armed.get("display_pass_code") or armed.get("employee_id")) if armed else None
            ),
            armed_identity_id=(
                str(armed.get("identity_id")) if armed and armed.get("identity_id") else None
            ),
        )

    @application.put(
        "/api/v1/edge/hardware/ba/config",
        response_model=WorkstationBaConfigResponse,
    )
    async def update_edge_ba_config(
        payload: WorkstationBaConfigUpdateRequest,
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
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
    ) -> WorkstationBaConfigResponse:
        """Configure gate, punch direction, FRT device filter, and disconnect hold for BA."""
        del principal
        next_gate, next_dir, next_serials, next_grace = await sync_dep.set_ba_settings(
            gate_id=payload.gate_id,
            punch_direction=payload.punch_direction,
            device_serials=payload.device_serials,
            disconnect_grace_sec=payload.disconnect_grace_sec,
        )
        page = await sync_dep.list_recent_punches_page(
            gate_id=next_gate,
            limit=10,
            offset=0,
            entry_only=next_dir == "IN",
            punch_direction=next_dir,
            device_serials=next_serials,
            refresh_from_core=True,
        )
        armed = cast(dict[str, Any] | None, ba_state.get("armed_session"))
        health = await adb_dep.probe_device_health() if adb_dep.enabled else None
        dev_serial: str | None = None
        if (
            health is not None
            and health.state is EdgeHardwareDeviceState.CONNECTED_READY
            and health.device_serial
        ):
            dev_serial = health.device_serial
            if payload.acknowledge_device:
                await store_dep.mark_ba_device_known(dev_serial)
            roster_items = [_format_punch_for_apk(item) for item in page.items]
            await adb_dep.sync_roster_to_device(
                dev_serial,
                roster_items=roster_items,
                has_armed_session=armed is not None,
                armed_session=armed,
                gate_id=next_gate,
                punch_direction=next_dir,
                device_serials=next_serials,
                disconnect_grace_sec=next_grace,
                workstation_code=cfg.WORKSTATION_CODE,
                has_more=page.has_more,
                total_count=page.total_count,
            )
            await adb_dep.sync_records_to_device(
                dev_serial,
                records=await store_dep.get_recent_ba_records(limit=30),
            )
            await adb_dep.notify_records_updated(dev_serial)
            await adb_dep.trigger_device_popup(
                dev_serial,
                gate_id=next_gate,
                workstation_code=cfg.WORKSTATION_CODE,
                auto_open=False,
                roster_count=len(roster_items),
                armed_session=armed,
                event_note=f"BA settings synced ({next_gate} · {next_dir})",
                punch_direction=next_dir,
                disconnect_grace_sec=next_grace,
            )
        first_time_setup = (
            await store_dep.is_ba_device_first_time(dev_serial) if dev_serial else False
        )
        hw_bus.publish(
            EdgeHardwareLiveEvent(
                event_id=uuid4(),
                event_kind=EdgeHardwareEventKind.ADB_BA_STATUS_CHANGED,
                workstation_code=cfg.WORKSTATION_CODE,
                gate_id=next_gate,
                emitted_at=datetime.now(UTC),
                adb_ba_status=health,
                ba_gate_id=next_gate,
                ba_punch_direction=next_dir,
                ba_device_serials=next_serials,
                ba_disconnect_grace_sec=next_grace,
                ba_first_time_setup_required=first_time_setup,
                ba_armed_active=armed is not None,
                ba_armed_name=str(armed.get("employee_name")) if armed else None,
                ba_event_note=f"BA settings synced ({next_gate} · {next_dir})",
            )
        )
        return WorkstationBaConfigResponse(
            workstation_code=cfg.WORKSTATION_CODE,
            assigned_gate_id=cfg.ASSIGNED_GATE_ID,
            ba_gate_id=next_gate,
            punch_direction=next_dir,
            device_serials=next_serials,
            disconnect_grace_sec=next_grace,
            ba_device_serial=dev_serial,
            ba_first_time_setup_required=first_time_setup,
            armed_active=armed is not None,
            armed_employee_name=str(armed.get("employee_name")) if armed else None,
            armed_pass_code=(
                str(armed.get("display_pass_code") or armed.get("employee_id")) if armed else None
            ),
            armed_identity_id=(
                str(armed.get("identity_id")) if armed and armed.get("identity_id") else None
            ),
        )

    @application.post("/api/v1/edge/hardware/ba/clear-armed")
    async def edge_operator_clear_armed_ba(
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
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
    ) -> dict[str, Any]:
        """Clear currently armed subject from workstation and SC806."""
        del principal
        ba_state["last_live_capture"] = None
        await _clear_armed_ba_session(
            cfg=cfg,
            adb_dep=adb_dep,
            sync_worker=sync_dep,
            ba_state=ba_state,
            event_note="Selection cleared — select a user before taking test.",
            auto_open_popup=False,
        )
        active_gate = await sync_dep.get_active_ba_gate_id()
        hw_bus.publish(
            EdgeHardwareLiveEvent(
                event_id=uuid4(),
                event_kind=EdgeHardwareEventKind.ADB_BA_STATUS_CHANGED,
                workstation_code=cfg.WORKSTATION_CODE,
                gate_id=active_gate,
                emitted_at=datetime.now(UTC),
                ba_gate_id=active_gate,
                ba_armed_active=False,
                ba_event_note="Selection cleared",
            )
        )
        return {"cleared": True, "gate_id": active_gate}

    @application.post("/api/v1/edge/hardware/ba/arm")
    async def edge_operator_arm_ba_subject(
        payload: dict[str, Any],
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
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
    ) -> dict[str, Any]:
        """Arm the attached SC806 BA screen with the selected recently punched user."""
        del principal
        active_gate = await sync_dep.get_active_ba_gate_id()
        emp_hint = str(payload.get("identity_id") or payload.get("employee_id") or "").strip()
        cached = await store_dep.get_identity_by_code_or_pin(emp_hint) if emp_hint else None
        fallback_id = (
            cached.display_pass_code if cached else str(payload.get("employee_id") or emp_hint)
        )
        emp_id = str(cached.device_pin) if cached and cached.device_pin is not None else fallback_id
        pass_code = (
            cached.display_pass_code
            if cached is not None
            else str(payload.get("display_pass_code") or fallback_id)
        )
        emp_name = (
            f"{cached.rank_or_title} {cached.full_name}".strip()
            if cached and cached.rank_or_title
            else (cached.full_name if cached else str(payload.get("employee_name") or emp_id))
        )
        gate_id = str(
            payload.get("gate_id") or (cached.last_gate_id if cached else "") or active_gate
        )
        session_uid = f"BS-{int(datetime.now(UTC).timestamp() * 1000)}-{emp_id}"
        session_obj = {
            "session_uid": session_uid,
            "employee_id": emp_id,
            "display_pass_code": pass_code,
            "employee_name": emp_name,
            "identity_id": str(cached.id) if cached else payload.get("identity_id"),
            "gate_id": gate_id,
            "armed_at": datetime.now(UTC).isoformat(),
        }
        ba_state["armed_session"] = session_obj
        ba_state["last_live_capture"] = None
        ba_state["last_live_signal"] = None
        sync_dep.set_armed_ba_session(True, session_obj)
        health = await adb_dep.probe_device_health() if adb_dep.enabled else None
        if (
            health is not None
            and health.state is EdgeHardwareDeviceState.CONNECTED_READY
            and health.device_serial
        ):
            await adb_dep.ensure_reverse_tunnel(health.device_serial)
            await adb_dep.write_json_file_on_device(
                health.device_serial,
                "/sdcard/user/afs_active_session.json",
                session_obj,
            )
            adb_dep.invalidate_device_session_caches(health.device_serial)
            await adb_dep.trigger_device_popup(
                health.device_serial,
                gate_id=active_gate,
                workstation_code=cfg.WORKSTATION_CODE,
                auto_open=False,
                roster_count=0,
                armed_session=session_obj,
                event_note=f"Selected: {emp_name} — Blow now",
            )
        hw_bus.publish(
            EdgeHardwareLiveEvent(
                event_id=uuid4(),
                event_kind=EdgeHardwareEventKind.ADB_BA_STATUS_CHANGED,
                workstation_code=cfg.WORKSTATION_CODE,
                gate_id=active_gate,
                emitted_at=datetime.now(UTC),
                adb_ba_status=health,
                ba_gate_id=active_gate,
                ba_armed_active=True,
                ba_armed_name=emp_name,
                ba_armed_pass_code=pass_code,
            )
        )
        return {
            "armed": True,
            "session_uid": session_uid,
            "employee_id": emp_id,
            "display_pass_code": pass_code,
            "employee_name": emp_name,
            "speech_text": f"Armed {emp_name}. Ready for blow.",
        }

    @application.get(
        "/api/v1/edge/hardware/ba/recent-punches",
        response_model=RecentFrtPunchesResponse,
    )
    async def edge_operator_ba_recent_punches(
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
        gate_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
        offset: Annotated[int, Query(ge=0, le=500)] = 0,
        entry_only: bool | None = None,
        punch_direction: Literal["IN", "OUT", "BOTH"] | None = None,
        device_serials: str | None = None,
        refresh: bool = False,
        push_to_device: bool = False,
    ) -> RecentFrtPunchesResponse:
        """Return paginated filtered recent punches for this BA workstation."""
        del principal
        active_gate, active_dir, active_serials, active_grace = await sync_dep.get_ba_settings()
        target_gate = gate_id.strip().upper() if gate_id and gate_id.strip() else active_gate
        target_dir: str = (
            punch_direction
            if punch_direction is not None
            else (active_dir if entry_only is None else ("IN" if entry_only else "BOTH"))
        )
        target_serials = (
            [
                s.strip()
                for s in device_serials.split(",")
                if s.strip() and s.strip().upper() != "ALL"
            ]
            if device_serials is not None
            else active_serials
        )
        page = await sync_dep.list_recent_punches_page(
            gate_id=target_gate,
            limit=limit,
            offset=offset,
            entry_only=target_dir == "IN",
            punch_direction=target_dir,
            device_serials=target_serials,
            refresh_from_core=refresh or offset > 0,
        )
        if push_to_device and adb_dep.enabled:
            health = await adb_dep.probe_device_health()
            if health.state is EdgeHardwareDeviceState.CONNECTED_READY and health.device_serial:
                armed = cast(dict[str, Any] | None, ba_state.get("armed_session"))
                roster_items = [_format_punch_for_apk(item) for item in page.items[:10]]
                await adb_dep.sync_roster_to_device(
                    health.device_serial,
                    roster_items=roster_items,
                    has_armed_session=armed is not None,
                    armed_session=armed,
                    gate_id=target_gate,
                    punch_direction=target_dir,
                    device_serials=target_serials,
                    disconnect_grace_sec=active_grace,
                    workstation_code=cfg.WORKSTATION_CODE,
                    has_more=page.has_more,
                    total_count=page.total_count,
                )
                await adb_dep.trigger_device_popup(
                    health.device_serial,
                    gate_id=target_gate,
                    workstation_code=cfg.WORKSTATION_CODE,
                    auto_open=True,
                    roster_count=len(roster_items),
                    armed_session=armed,
                    punch_direction=target_dir,
                    disconnect_grace_sec=active_grace,
                )
        return page

    @application.post("/api/v1/edge/hardware/ba/push-roster")
    async def edge_operator_push_ba_roster(
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
        payload: Annotated[dict[str, Any] | None, Body()] = None,
    ) -> dict[str, Any]:
        """Push configured filtered recent punches onto the connected SC806 BA machine."""
        del principal
        body = payload or {}
        active_gate, active_dir, active_serials, active_grace = await sync_dep.get_ba_settings()
        target_gate = str(body.get("gate_id") or active_gate).strip().upper()
        req_dir = str(body.get("punch_direction") or active_dir).strip().upper()
        if req_dir not in {"IN", "OUT", "BOTH"}:
            req_dir = "IN" if bool(body.get("entry_only", True)) else "BOTH"
        raw_serials = body.get("device_serials")
        req_serials = (
            [str(s).strip() for s in raw_serials if str(s).strip()]
            if isinstance(raw_serials, list)
            else active_serials
        )
        req_limit = max(1, min(int(body.get("limit", 10)), 50))
        req_offset = max(0, int(body.get("offset", 0)))
        open_popup = bool(body.get("open_popup", True))
        page = await sync_dep.list_recent_punches_page(
            gate_id=target_gate,
            limit=req_limit,
            offset=req_offset,
            entry_only=req_dir == "IN",
            punch_direction=req_dir,
            device_serials=req_serials,
            refresh_from_core=True,
        )
        health = await adb_dep.probe_device_health() if adb_dep.enabled else None
        pushed = False
        if (
            health is not None
            and health.state is EdgeHardwareDeviceState.CONNECTED_READY
            and health.device_serial
        ):
            armed = cast(dict[str, Any] | None, ba_state.get("armed_session"))
            roster_items = [_format_punch_for_apk(item) for item in page.items]
            await adb_dep.sync_roster_to_device(
                health.device_serial,
                roster_items=roster_items,
                has_armed_session=armed is not None,
                armed_session=armed,
                gate_id=target_gate,
                punch_direction=req_dir,
                device_serials=req_serials,
                disconnect_grace_sec=active_grace,
                workstation_code=cfg.WORKSTATION_CODE,
                has_more=page.has_more,
                total_count=page.total_count,
            )
            await adb_dep.trigger_device_popup(
                health.device_serial,
                gate_id=target_gate,
                workstation_code=cfg.WORKSTATION_CODE,
                auto_open=open_popup,
                roster_count=len(roster_items),
                armed_session=armed,
                punch_direction=req_dir,
                disconnect_grace_sec=active_grace,
            )
            pushed = True
        return {
            "pushed": pushed,
            "gate_id": target_gate,
            "punch_direction": req_dir,
            "device_serials": req_serials,
            "disconnect_grace_sec": active_grace,
            "workstation_code": cfg.WORKSTATION_CODE,
            "device_serial": health.device_serial if health else None,
            "device_state": health.state.value if health else "DISABLED_ON_THIS_WORKSTATION",
            "pushed_count": len(page.items),
            "total_count": page.total_count,
            "has_more": page.has_more,
        }

    @application.get(
        "/api/essl/recent_punches",
        dependencies=[Depends(_require_local_adb_loopback)],
    )
    async def ba_usb_recent_punches(
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
        offset: Annotated[int, Query(ge=0, le=500)] = 0,
        gate_id: str | None = None,
        entry_only: bool | None = None,
        punch_direction: str | None = None,
        device_serials: str | None = None,
        refresh: bool = True,
    ) -> dict[str, Any]:
        """Serve configured filtered FRT punches over USB adb-reverse for SC806."""
        active_gate, active_dir, active_serials, active_grace = await sync_dep.get_ba_settings()
        target_gate = gate_id.strip().upper() if gate_id and gate_id.strip() else active_gate
        target_dir = (
            punch_direction.strip().upper()
            if punch_direction and punch_direction.strip()
            else active_dir
        )
        if target_dir not in {"IN", "OUT", "BOTH"}:
            target_dir = active_dir
        target_serials = (
            [s.strip() for s in device_serials.split(",") if s.strip()]
            if device_serials is not None
            else active_serials
        )
        page = await sync_dep.list_recent_punches_page(
            gate_id=target_gate,
            limit=limit,
            offset=offset,
            entry_only=target_dir == "IN",
            punch_direction=target_dir,
            device_serials=target_serials,
            refresh_from_core=refresh or offset > 0,
        )
        return {
            "items": [_format_punch_for_apk(item) for item in page.items],
            "gate_id": page.gate_id or target_gate,
            "punch_direction": target_dir,
            "device_serials": target_serials,
            "disconnect_grace_sec": active_grace,
            "workstation_code": cfg.WORKSTATION_CODE,
            "limit": page.limit,
            "offset": page.offset,
            "total_count": page.total_count,
            "has_more": page.has_more,
            "armed_session": ba_state.get("armed_session"),
        }

    @application.post(
        "/api/breathalyzer/arm",
        dependencies=[Depends(_require_local_adb_loopback)],
    )
    async def ba_usb_arm_subject(
        payload: Annotated[dict[str, Any], Body(...)],
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
    ) -> dict[str, Any]:
        """Arm a selected recently punched user when tapped in com.afs.breathcapsule."""
        active_gate = await sync_dep.get_active_ba_gate_id()
        requested_uid = str(payload.get("session_uid") or "").strip()
        completed_uids = cast(set[str], ba_state.get("completed_session_uids") or set())
        cleared_uids = cast(set[str], ba_state.get("cleared_session_uids") or set())
        if requested_uid and (requested_uid in completed_uids or requested_uid in cleared_uids):
            return {
                "session_uid": requested_uid,
                "armed": False,
                "already_resolved": True,
                "armed_cleared": True,
                "speech_text": "",
            }
        identity_hint = str(payload.get("identity_id") or "").strip()
        emp_raw = str(payload.get("employee_id") or "").strip()
        pass_raw = str(payload.get("display_pass_code") or "").strip()
        lookup_key = identity_hint or emp_raw or pass_raw
        cached = await store_dep.get_identity_by_code_or_pin(lookup_key) if lookup_key else None
        if cached is None and emp_raw and emp_raw != lookup_key:
            cached = await store_dep.get_identity_by_code_or_pin(emp_raw)
        punches = await sync_dep.get_merged_recent_punches(
            limit=100,
            gate_id="ALL",
            entry_only=False,
            punch_direction="BOTH",
            device_serials=[],
        )
        punch_match = next(
            (
                p
                for p in punches
                if (identity_hint and str(p.identity_id) == identity_hint)
                or (emp_raw and (p.employee_id == emp_raw or p.display_pass_code == emp_raw))
                or (pass_raw and p.display_pass_code == pass_raw)
            ),
            None,
        )
        emp_name = (
            (
                f"{cached.rank_or_title} {cached.full_name}".strip()
                if cached.rank_or_title
                else cached.full_name
            )
            if cached is not None
            else (
                f"{punch_match.rank_or_title} {punch_match.full_name}".strip()
                if punch_match and punch_match.rank_or_title
                else (
                    punch_match.full_name
                    if punch_match
                    else (str(payload.get("employee_name") or "").strip() or emp_raw or "Unknown")
                )
            )
        )
        identity_id = (
            str(cached.id)
            if cached is not None
            else (
                str(punch_match.identity_id)
                if punch_match and punch_match.identity_id
                else (identity_hint or None)
            )
        )
        resolved_pass = (
            cached.display_pass_code
            if cached is not None
            else (
                punch_match.display_pass_code if punch_match is not None else (pass_raw or emp_raw)
            )
        )
        resolved_emp_id = (
            str(cached.device_pin)
            if cached is not None and cached.device_pin is not None
            else (emp_raw or resolved_pass)
        )
        session_uid = (
            requested_uid
            if requested_uid.startswith("BS-")
            else f"BS-{int(datetime.now(UTC).timestamp() * 1000)}-{resolved_emp_id or 'SEL'}"
        )
        session_obj = {
            "session_uid": session_uid,
            "employee_id": resolved_emp_id,
            "display_pass_code": resolved_pass,
            "employee_name": emp_name,
            "identity_id": identity_id,
            "gate_id": (
                punch_match.gate_id
                if punch_match
                else (payload.get("source_frt_id") or active_gate)
            ),
            "armed_at": datetime.now(UTC).isoformat(),
        }
        ba_state["armed_session"] = session_obj
        ba_state["last_live_capture"] = None
        ba_state["last_live_signal"] = None
        sync_dep.set_armed_ba_session(True, session_obj)
        health = await adb_dep.probe_device_health()
        if health.state is EdgeHardwareDeviceState.CONNECTED_READY and health.device_serial:
            await adb_dep.write_json_file_on_device(
                health.device_serial,
                "/sdcard/user/afs_active_session.json",
                session_obj,
            )
            adb_dep.invalidate_device_session_caches(health.device_serial)
        hw_bus.publish(
            EdgeHardwareLiveEvent(
                event_id=uuid4(),
                event_kind=EdgeHardwareEventKind.ADB_BA_STATUS_CHANGED,
                workstation_code=cfg.WORKSTATION_CODE,
                gate_id=active_gate,
                emitted_at=datetime.now(UTC),
                adb_ba_status=health,
                ba_gate_id=active_gate,
                ba_armed_active=True,
                ba_armed_name=emp_name,
                ba_armed_pass_code=resolved_pass,
            )
        )
        return {
            "session_uid": session_uid,
            "employee_id": resolved_emp_id,
            "display_pass_code": resolved_pass,
            "employee_name": emp_name,
            "speech_text": f"Armed {emp_name}. Ready for blow.",
        }

    @application.delete(
        "/api/breathalyzer/queue",
        dependencies=[Depends(_require_local_adb_loopback)],
    )
    @application.delete(
        "/api/breathalyzer/queue/",
        dependencies=[Depends(_require_local_adb_loopback)],
    )
    async def ba_usb_clear_queue(
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
    ) -> dict[str, Any]:
        """Clear active armed BA session from workstation RAM and device storage."""
        ba_state["last_live_capture"] = None
        await _clear_armed_ba_session(
            cfg=cfg,
            adb_dep=adb_dep,
            sync_worker=sync_dep,
            ba_state=ba_state,
            event_note="Selection cleared",
            auto_open_popup=False,
        )
        active_gate = await sync_dep.get_active_ba_gate_id()
        hw_bus.publish(
            EdgeHardwareLiveEvent(
                event_id=uuid4(),
                event_kind=EdgeHardwareEventKind.ADB_BA_STATUS_CHANGED,
                workstation_code=cfg.WORKSTATION_CODE,
                gate_id=active_gate,
                emitted_at=datetime.now(UTC),
                ba_gate_id=active_gate,
                ba_armed_active=False,
                ba_event_note="Selection cleared",
            )
        )
        return {"cleared": True}

    @application.get(
        "/api/breathalyzer/ping",
        dependencies=[Depends(_require_local_adb_loopback)],
    )
    async def ba_usb_ping(
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
    ) -> dict[str, Any]:
        """Lightweight heartbeat + bidirectional BA state sync over USB/bridge."""
        active_gate, active_dir, active_serials, active_grace = await sync_dep.get_ba_settings()
        armed = cast(dict[str, Any] | None, ba_state.get("armed_session"))
        return {
            "ok": True,
            "gate_id": active_gate,
            "punch_direction": active_dir,
            "device_serials": active_serials,
            "disconnect_grace_sec": active_grace,
            "armed_active": armed is not None,
            "armed_session": armed,
            "last_resolved_session_uid": ba_state.get("last_resolved_session_uid"),
        }

    @application.get(
        "/api/breathalyzer/recent_records",
        dependencies=[Depends(_require_local_adb_loopback)],
    )
    async def ba_usb_recent_records(
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
    ) -> dict[str, Any]:
        """Return recent BA test records enriched with user name and pass ID for SC806."""
        active_gate = await sync_dep.get_active_ba_gate_id()
        return {
            "items": await store_dep.get_recent_ba_records(limit=30),
            "gate_id": active_gate,
        }

    @application.get("/api/v1/edge/hardware/ba/recent-records")
    async def get_edge_ba_recent_records(
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
    ) -> dict[str, Any]:
        """Return locally cached recent BA test records for the workstation dashboard."""
        del principal
        active_gate = await sync_dep.get_active_ba_gate_id()
        return {
            "items": await store_dep.get_recent_ba_records(limit=30),
            "gate_id": active_gate,
        }

    @application.post(
        "/api/breathalyzer/live_capture",
        dependencies=[Depends(_require_local_adb_loopback)],
    )
    async def ba_usb_live_capture(
        payload: Annotated[dict[str, Any], Body(...)],
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
        bridge: Annotated[UpstreamBridge, Depends(_get_upstream_bridge)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
    ) -> dict[str, Any]:
        """Persist live BA result captured from SC806 UI/logcat to Core DB."""
        lock = cast(asyncio.Lock, ba_state["ba_capture_lock"])
        async with lock:
            bac_val = round(float(payload.get("value") or 0.0), 3)
            date_str = str(payload.get("date") or "").strip()
            time_str = str(payload.get("time") or "").strip()
            captured_at = _parse_device_timestamp(date_str, time_str, 0.0)
            emp_hint = str(payload.get("employee_id") or "").strip() or None
            session_uid = str(payload.get("session_uid") or "").strip() or None
            source_frt = str(payload.get("source_frt_id") or "").strip() or None
            test_mode = str(payload.get("test_mode") or "Auto").strip() or "Auto"

            cleared_uids = cast(set[str], ba_state.get("cleared_session_uids") or set())
            if session_uid and session_uid in cleared_uids:
                emp_hint = None

            if _is_duplicate_live_signal(
                ba_state,
                bac_val,
                emp_hint=emp_hint,
                session_uid=session_uid,
                window_sec=12.0,
            ):
                return {
                    "matched_employee_name": "Already synced",
                    "speak_text": "",
                    "saved_to_db": False,
                    "armed_cleared": True,
                    "needs_selection": False,
                    "deduplicated": True,
                    "bac_mg_per_100ml": bac_val,
                }

            device_serial_hint: str | None = None
            if adb_dep.enabled:
                health = await adb_dep.probe_device_health()
                if health.state is EdgeHardwareDeviceState.CONNECTED_READY and health.device_serial:
                    device_serial_hint = health.device_serial

            armed_snap = cast(dict[str, Any] | None, ba_state.get("armed_session"))
            active_uid = session_uid or (
                str(armed_snap.get("session_uid") or "").strip() or None if armed_snap else None
            )
            dedup_key = (
                f"LIVE:{active_uid or emp_hint or 'AUTO'}:{date_str}:{time_str}:{bac_val:.3f}"
                if (date_str or time_str or active_uid)
                else None
            )
            saved, matched_name, _ = await _record_and_publish_ba_result(
                cfg=cfg,
                store_dep=store_dep,
                evaluator=evaluator,
                bridge=bridge,
                hw_bus=hw_bus,
                sync_worker=sync_dep,
                ba_state=ba_state,
                bac_mg_per_100ml=bac_val,
                captured_at=captured_at,
                analyzer_serial_no=(
                    f"SC806-{device_serial_hint}"
                    if device_serial_hint
                    else f"SC806-{cfg.WORKSTATION_CODE}"
                ),
                employee_hint=emp_hint,
                gate_hint=source_frt,
                actor_service_no="BA-USB-LIVE",
                notes=f"SC806 Live Capture ({test_mode})",
                dedup_key=dedup_key,
                adb_dep=adb_dep,
                device_serial_hint=device_serial_hint,
                session_uid_hint=active_uid,
            )
            if saved:
                ba_state["last_live_capture"] = {
                    "value": bac_val,
                    "date": date_str,
                    "time": time_str,
                    "test_mode": test_mode,
                    "captured_at": captured_at,
                    "employee_id": emp_hint,
                }
                _append_live_capture_marker(
                    ba_state,
                    bac_val=bac_val,
                    captured_at=captured_at,
                    session_uid=active_uid,
                    employee_id=emp_hint
                    or (str(armed_snap.get("employee_id") or "") if armed_snap else None),
                    display_pass_code=(
                        (str(armed_snap.get("display_pass_code") or "") if armed_snap else None)
                        or emp_hint
                    ),
                )
                speech_prefix = (
                    f"Alcohol detected {bac_val:.1f} mg for {matched_name}"
                    if bac_val > 0.0
                    else f"Cleared {matched_name}"
                )
            elif matched_name == "No User Selected":
                return {
                    "matched_employee_name": "No User Selected",
                    "speak_text": "",
                    "saved_to_db": False,
                    "armed_cleared": False,
                    "needs_selection": False,
                    "ignored_unarmed": True,
                    "bac_mg_per_100ml": bac_val,
                }
            else:
                speech_prefix = (
                    f"Alcohol detected {bac_val:.1f} mg for {matched_name}"
                    if bac_val > 0.0
                    else f"Cleared {matched_name}"
                )
            return {
                "matched_employee_name": matched_name,
                "speak_text": speech_prefix,
                "saved_to_db": saved,
                "armed_cleared": saved,
                "needs_selection": False,
                "bac_mg_per_100ml": bac_val,
            }

    @application.post(
        "/api/breathalyzer/sync",
        dependencies=[Depends(_require_local_adb_loopback)],
    )
    async def ba_usb_xls_sync(
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        adb_dep: Annotated[WorkstationAdbBreathalyzerAdapter, Depends(_get_adb_ba_adapter)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        evaluator: Annotated[IslandEvaluator, Depends(_get_evaluator)],
        bridge: Annotated[UpstreamBridge, Depends(_get_upstream_bridge)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        ba_state: Annotated[dict[str, Any], Depends(_get_ba_bridge_state)],
        force_pull: bool = True,
        threshold: float = 0.0,
    ) -> dict[str, Any]:
        """Pull new SC806 test_record.xls blows and persist new records to Core DB."""
        del force_pull, threshold
        lock = cast(asyncio.Lock, ba_state["ba_capture_lock"])
        async with lock:
            health = await adb_dep.probe_device_health()
            if (
                health.state is not EdgeHardwareDeviceState.CONNECTED_READY
                or not health.device_serial
            ):
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=health.detail or "ADB Breathalyzer unavailable",
                )
            xls_stat = adb_dep.get_last_xls_stat(health.device_serial)
            if xls_stat is not None:
                ba_state["xls_last_stat"] = xls_stat
            try:
                records = await adb_dep.pull_xls_records(health.device_serial)
            except (AdbDeviceError, AdbCommandError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=str(exc),
                ) from exc
            if not records:
                return {
                    "newly_added": 0,
                    "latest_serial_no": 0,
                    "new_records": [],
                    "armed_cleared": False,
                    "needs_selection": False,
                }

            sorted_recs = sorted(records, key=lambda r: r.serial_no)
            latest_sn = sorted_recs[-1].serial_no
            last_sn = cast(int | None, ba_state.get("last_synced_xls_serial_no"))
            if last_sn is None:
                ba_state["last_synced_xls_serial_no"] = latest_sn
                target_recs = sorted_recs[-1:]
            elif latest_sn < last_sn:
                ba_state["last_synced_xls_serial_no"] = latest_sn
                target_recs = sorted_recs
            else:
                target_recs = [r for r in sorted_recs if r.serial_no > last_sn]
                ba_state["last_synced_xls_serial_no"] = latest_sn

            new_records: list[dict[str, Any]] = []
            clock_off = health.clock_offset_sec or 0.0
            any_saved = False
            last_note: str | None = None
            for rec in target_recs:
                captured_at = _parse_device_timestamp(rec.date, rec.time, clock_off)
                if _consume_matching_live_capture(ba_state, rec.value, captured_at):
                    continue
                dedup_key = f"XLS:{health.device_serial}:{rec.serial_no}"
                saved, matched_name, _ = await _record_and_publish_ba_result(
                    cfg=cfg,
                    store_dep=store_dep,
                    evaluator=evaluator,
                    bridge=bridge,
                    hw_bus=hw_bus,
                    sync_worker=sync_dep,
                    ba_state=ba_state,
                    bac_mg_per_100ml=rec.value,
                    captured_at=captured_at,
                    analyzer_serial_no=(rec.device_no or f"SC806-{health.device_serial}").upper(),
                    employee_hint=None,
                    actor_service_no="BA-USB-SYNC",
                    notes=f"SC806 XLS #{rec.serial_no} ({rec.test_mode})",
                    dedup_key=dedup_key,
                    adb_dep=adb_dep,
                    device_serial_hint=health.device_serial,
                )
                if saved:
                    any_saved = True
                    res_tag = "PASS" if rec.value == 0.0 else "FAIL"
                    last_note = (
                        f"Saved {rec.value:.2f} mg ({res_tag}) for {matched_name} · "
                        "Selection cleared."
                    )
                elif matched_name == "No User Selected":
                    continue
                if saved or last_sn is not None:
                    new_records.append(
                        {
                            "serial_no": rec.serial_no,
                            "value": rec.value,
                            "matched_employee_name": matched_name,
                            "saved_to_db": saved,
                        }
                    )
            return {
                "newly_added": len(new_records),
                "latest_serial_no": latest_sn,
                "new_records": new_records,
                "armed_cleared": any_saved,
                "needs_selection": False,
                "event_note": last_note,
            }

    @application.post(
        "/api/v1/edge/hardware/anpr/ingest",
        response_model=EdgeAnprIngestResponse,
    )
    async def edge_hardware_anpr_ingest(
        payload: AnprScanEventRequest,
        caller: Annotated[
            OperatorPrincipal | WorkstationNodePrincipal,
            Depends(_require_anpr_caller),
        ],
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        anpr_dep: Annotated[EdgeAnprAdapter, Depends(_get_anpr_adapter)],
        hw_bus: Annotated[EdgeHardwareEventBus, Depends(_get_hw_bus)],
    ) -> EdgeAnprIngestResponse:
        """Ingest local GPU/camera ANPR detection, update HDMI-2 TV, and push upstream."""
        del caller
        try:
            result = await anpr_dep.ingest_scan(payload)
        except EdgeHardwareDisabledError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except InvalidPlateFormatError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if not result.deduplicated:
            hw_bus.publish(
                EdgeHardwareLiveEvent(
                    event_id=uuid4(),
                    event_kind=EdgeHardwareEventKind.EDGE_ANPR_DETECTED,
                    workstation_code=cfg.WORKSTATION_CODE,
                    gate_id=result.decision.gate_id,
                    emitted_at=result.decision.scanned_at,
                    anpr_decision=result.decision,
                )
            )
        return result

    @application.websocket("/ws/edge/hardware/events")
    async def edge_hardware_events_websocket(websocket: WebSocket) -> None:
        """Stream live local QR scans, ADB BA readings, and Edge ANPR detections to UI."""
        tok = _extract_ws_token(websocket)
        if tok is None:
            await websocket.close(code=1008, reason="Missing or invalid bearer token")
            return
        tok_svc = cast(TokenService, websocket.app.state.token_service)
        try:
            tok_svc.verify_operator_token(tok)
        except AuthenticationError:
            await websocket.close(code=1008, reason="Missing or invalid bearer token")
            return

        await websocket.accept()
        cfg = cast(EdgeSettings, websocket.app.state.settings)
        hw_bus = cast(EdgeHardwareEventBus, websocket.app.state.hardware_event_bus)
        heartbeat = EdgeHardwareLiveEvent(
            event_id=uuid4(),
            event_kind=EdgeHardwareEventKind.HEARTBEAT,
            workstation_code=cfg.WORKSTATION_CODE,
            gate_id=cfg.ASSIGNED_GATE_ID,
            emitted_at=datetime.now(UTC),
        )
        async with hw_bus.subscribe() as queue:
            await websocket.send_json(heartbeat.model_dump(mode="json"))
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

    ui_dist_dir = Path(__file__).resolve().parents[1] / "core_server" / "ui_dist"
    for url_prefix, subdir, mount_name in (
        ("/icons", "icons", "edge-pwa-icons"),
        ("/images", "images", "edge-ui-images"),
        ("/tesseract", "tesseract", "edge-offline-ocr-assets"),
    ):
        static_subdir = ui_dist_dir / subdir
        if static_subdir.is_dir():
            application.mount(
                url_prefix,
                StaticFiles(directory=str(static_subdir)),
                name=mount_name,
            )

    manifest_file = ui_dist_dir / "manifest.webmanifest"
    if manifest_file.is_file():

        @application.get("/manifest.webmanifest", include_in_schema=False)
        async def serve_edge_pwa_manifest() -> FileResponse:
            return FileResponse(
                manifest_file,
                media_type="application/manifest+json; charset=utf-8",
            )

    sw_file = ui_dist_dir / "sw.js"
    if sw_file.is_file():

        @application.get("/sw.js", include_in_schema=False)
        async def serve_edge_pwa_service_worker() -> FileResponse:
            return FileResponse(
                sw_file,
                media_type="application/javascript; charset=utf-8",
                headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
            )

    index_html = ui_dist_dir / "index.html"
    if index_html.is_file():
        assets_dir = ui_dist_dir / "assets"
        if assets_dir.is_dir():
            application.mount(
                "/assets",
                StaticFiles(directory=str(assets_dir)),
                name="edge-ui-assets",
            )

        @application.get("/", include_in_schema=False)
        @application.get("/login", include_in_schema=False)
        @application.get("/app", include_in_schema=False)
        @application.get("/home", include_in_schema=False)
        @application.get("/setup", include_in_schema=False)
        @application.get("/docs", include_in_schema=False)
        @application.get("/help", include_in_schema=False)
        @application.get("/logs", include_in_schema=False)
        async def serve_edge_spa_root() -> FileResponse:
            return FileResponse(index_html, media_type="text/html; charset=utf-8")

        @application.get("/app/{full_path:path}", include_in_schema=False)
        async def serve_edge_spa_app(full_path: str) -> FileResponse:
            del full_path
            return FileResponse(index_html, media_type="text/html; charset=utf-8")

        @application.get("/wall/{gate_id}", include_in_schema=False)
        async def serve_edge_spa_wall(gate_id: str) -> FileResponse:
            del gate_id
            return FileResponse(index_html, media_type="text/html; charset=utf-8")

    @application.get("/api/v1/edge/system-logs", response_model=SystemLogsPageResponse)
    async def list_edge_system_logs(
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        level: str | None = None,
        search: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 150,
    ) -> SystemLogsPageResponse:
        """Return DPDP-scrubbed workstation edge_agent runtime logs (auth required)."""
        if principal.role is SystemRole.DATA_FEEDER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="System logs require Gate Sentry, Authorizer, Command, or Admin role",
            )
        raw_entries, total_buffered = get_buffered_system_logs(
            level=level,
            search=search,
            limit=limit,
        )
        entries = [SystemLogEntryItem(**item) for item in raw_entries]
        return SystemLogsPageResponse(
            source="edge_agent",
            entries=entries,
            total_buffered=total_buffered,
            journal_included=False,
        )

    @application.get(
        "/api/v1/edge/setup/profile",
        response_model=EdgeWorkstationSetupProfileResponse,
    )
    async def get_edge_setup_profile(
        principal: Annotated[
            OperatorPrincipal,
            Depends(_require_edge_operator(*_ALL_OPERATOR_ROLES)),
        ],
        cfg: Annotated[EdgeSettings, Depends(_get_settings)],
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        resolver: Annotated[CoreServerResolver, Depends(_get_core_resolver)],
    ) -> EdgeWorkstationSetupProfileResponse:
        """Return effective workstation identity, assigned gate, BA filter, and Core URL."""
        del principal
        wks_code = await store_dep.get_effective_workstation_code(cfg.WORKSTATION_CODE)
        gate_id = await store_dep.get_effective_assigned_gate(cfg.ASSIGNED_GATE_ID)
        ba_gate_id, _, ba_serials, _ = await sync_dep.get_ba_settings()
        return EdgeWorkstationSetupProfileResponse(
            workstation_code=wks_code,
            assigned_gate_id=gate_id,
            ba_gate_id=ba_gate_id,
            ba_device_serials=ba_serials,
            core_server_url=resolver.active_url,
            discovered_core_url=resolver.discovered_url,
        )

    @application.put(
        "/api/v1/edge/setup/profile",
        response_model=EdgeWorkstationSetupProfileResponse,
    )
    async def update_edge_setup_profile(
        payload: EdgeWorkstationSetupProfileRequest,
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
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
        sync_dep: Annotated[EdgeSyncWorker, Depends(_get_sync_worker)],
        resolver: Annotated[CoreServerResolver, Depends(_get_core_resolver)],
    ) -> EdgeWorkstationSetupProfileResponse:
        """Persist /home guided workstation setup locally (code, gate, FRTs, Core URL)."""
        del principal
        wks_code = await store_dep.set_effective_workstation_code(payload.workstation_code)
        gate_id = await store_dep.set_effective_assigned_gate(payload.assigned_gate_id)
        ba_gate = payload.ba_gate_id or gate_id
        next_ba_gate, _, next_serials, _ = await sync_dep.set_ba_settings(
            gate_id=ba_gate,
            device_serials=payload.ba_device_serials,
        )
        if payload.core_server_url is not None:
            await resolver.set_manual_url(payload.core_server_url)
        return EdgeWorkstationSetupProfileResponse(
            workstation_code=wks_code,
            assigned_gate_id=gate_id,
            ba_gate_id=next_ba_gate,
            ba_device_serials=next_serials,
            core_server_url=resolver.active_url,
            discovered_core_url=resolver.discovered_url,
        )

    @application.get("/{shortcut_slug}", include_in_schema=False)
    async def resolve_edge_navigation_shortcut(
        shortcut_slug: str,
        store_dep: Annotated[EdgeStore, Depends(_get_store)],
    ) -> RedirectResponse:
        target = await store_dep.resolve_cached_shortcut(shortcut_slug)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Shortcut '/{shortcut_slug}' not found",
            )
        return RedirectResponse(
            url=target,
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Cache-Control": "no-store"},
        )

    return application


app = create_edge_app()
