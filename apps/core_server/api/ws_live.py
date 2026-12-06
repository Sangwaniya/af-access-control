"""Sub-30ms WebSocket streaming endpoints for 55-inch Gate TVs and Command Live Wall."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from core_server.security.auth_rbac import (
    AuthenticationError,
    KioskDisplayPrincipal,
    KioskGateMismatchError,
    OperatorPrincipal,
    TokenService,
)
from core_server.services.live_event_bus import LiveEventBus
from shared_contracts.enums import WallEventKind
from shared_contracts.schemas import GateWallLiveEvent

router = APIRouter(prefix="/ws", tags=["ws-live"])


def _extract_ws_bearer_token(websocket: WebSocket) -> str | None:
    query_token = websocket.query_params.get("token")
    if query_token and query_token.strip():
        return query_token.strip()
    auth_header = websocket.headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate:
            return candidate
    return None


def _authenticate_websocket(websocket: WebSocket) -> OperatorPrincipal | None:
    token = _extract_ws_bearer_token(websocket)
    if token is None:
        return None
    token_service = cast(TokenService, websocket.app.state.token_service)
    try:
        return token_service.verify_operator_token(token)
    except AuthenticationError:
        return None


def _authenticate_gate_wall_websocket(
    websocket: WebSocket,
    gate_id: str,
) -> tuple[OperatorPrincipal | KioskDisplayPrincipal | None, str]:
    token = _extract_ws_bearer_token(websocket)
    if token is None:
        return (None, "Missing or invalid bearer token")
    token_service = cast(TokenService, websocket.app.state.token_service)
    try:
        principal = token_service.verify_wall_viewer_token(token, gate_id=gate_id)
        return (principal, "")
    except KioskGateMismatchError:
        return (None, "Kiosk token gate_id mismatch")
    except AuthenticationError:
        return (None, "Missing or invalid bearer token")


async def _wait_for_client_disconnect(websocket: WebSocket) -> None:
    while True:
        message = await websocket.receive()
        if message.get("type") == "websocket.disconnect":
            return


async def _pump_websocket_queue(
    websocket: WebSocket,
    *,
    initial_event: GateWallLiveEvent,
    queue: asyncio.Queue[GateWallLiveEvent],
) -> None:
    await websocket.send_json(initial_event.model_dump(mode="json"))
    disconnect_task = asyncio.create_task(_wait_for_client_disconnect(websocket))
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


@router.websocket("/gates/{gate_id}/wall")
async def gate_wall_websocket(websocket: WebSocket, gate_id: str) -> None:
    """Stream real-time personnel, ANPR vehicle, and alert events for one gate's 55-inch TV."""
    principal, error_reason = _authenticate_gate_wall_websocket(websocket, gate_id)
    if principal is None:
        await websocket.close(code=1008, reason=error_reason)
        return

    await websocket.accept()
    live_bus = cast(LiveEventBus, websocket.app.state.live_event_bus)
    snapshot = live_bus.get_gate_wall_snapshot(gate_id)
    initial_event = GateWallLiveEvent(
        event_id=uuid4(),
        event_kind=WallEventKind.HEARTBEAT_STATE,
        gate_id=snapshot.gate_id,
        emitted_at=snapshot.updated_at,
        personnel_banner=snapshot.latest_personnel_banner,
        vehicle_banner=snapshot.latest_vehicle_banner,
    )
    async with live_bus.subscribe_gate(gate_id) as queue:
        await _pump_websocket_queue(websocket, initial_event=initial_event, queue=queue)


@router.websocket("/command/live")
async def command_live_websocket(websocket: WebSocket) -> None:
    """Stream real-time station-wide gate punches, ANPR scans, and watchdog alerts."""
    principal = _authenticate_websocket(websocket)
    if principal is None:
        await websocket.close(code=1008, reason="Missing or invalid bearer token")
        return

    await websocket.accept()
    live_bus = cast(LiveEventBus, websocket.app.state.live_event_bus)
    initial_event = GateWallLiveEvent(
        event_id=uuid4(),
        event_kind=WallEventKind.HEARTBEAT_STATE,
        gate_id="COMMAND_ALL",
        emitted_at=datetime.now(UTC),
    )
    async with live_bus.subscribe_command_live() as queue:
        await _pump_websocket_queue(websocket, initial_event=initial_event, queue=queue)
