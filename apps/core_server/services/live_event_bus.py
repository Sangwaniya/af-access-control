"""Sub-30ms async pub/sub event bus and sticky per-gate 55-inch TV state cache."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from shared_contracts.schemas import (
    GateLedVehicleBannerPayload,
    GateWallLiveEvent,
    GateWallPersonnelBanner,
    GateWallStateSnapshotResponse,
)


def _normalize_gate_id(gate_id: str) -> str:
    return gate_id.strip().upper()


@dataclass(slots=True)
class _GateStickyState:
    updated_at: datetime
    latest_vehicle_banner: GateLedVehicleBannerPayload | None = None
    latest_personnel_banner: GateWallPersonnelBanner | None = None
    recent_events: deque[GateWallLiveEvent] = field(default_factory=lambda: deque(maxlen=25))


class LiveEventBus:
    """In-memory async pub/sub hub and sticky gate state cache with zero disk I/O."""

    def __init__(
        self,
        *,
        max_recent_events: int = 25,
        max_command_recent_events: int = 50,
        subscriber_queue_size: int = 128,
    ) -> None:
        if max_recent_events < 1:
            raise ValueError("max_recent_events must be positive")
        if max_command_recent_events < 1:
            raise ValueError("max_command_recent_events must be positive")
        if subscriber_queue_size < 1:
            raise ValueError("subscriber_queue_size must be positive")

        self._max_recent_events = max_recent_events
        self._subscriber_queue_size = subscriber_queue_size
        self._gate_states: dict[str, _GateStickyState] = {}
        self._gate_subscribers: dict[str, dict[int, asyncio.Queue[GateWallLiveEvent]]] = {}
        self._command_subscribers: dict[int, asyncio.Queue[GateWallLiveEvent]] = {}
        self._command_recent_events: deque[GateWallLiveEvent] = deque(
            maxlen=max_command_recent_events
        )

    def _push_nonblocking(
        self,
        queue: asyncio.Queue[GateWallLiveEvent],
        event: GateWallLiveEvent,
    ) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:  # pragma: no cover - defensive under race
                pass
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:  # pragma: no cover - defensive under race
            pass

    def publish_gate_event(self, event: GateWallLiveEvent) -> None:
        """Update sticky gate TV snapshot and broadcast non-blockingly to subscribers."""
        norm_gate = _normalize_gate_id(event.gate_id)
        normalized_event = (
            event if event.gate_id == norm_gate else event.model_copy(update={"gate_id": norm_gate})
        )

        state = self._gate_states.get(norm_gate)
        if state is None:
            state = _GateStickyState(
                updated_at=normalized_event.emitted_at,
                recent_events=deque(maxlen=self._max_recent_events),
            )
            self._gate_states[norm_gate] = state

        if normalized_event.personnel_banner is not None:
            state.latest_personnel_banner = normalized_event.personnel_banner
        if normalized_event.vehicle_banner is not None:
            state.latest_vehicle_banner = normalized_event.vehicle_banner
        state.recent_events.append(normalized_event)
        state.updated_at = normalized_event.emitted_at

        self._command_recent_events.append(normalized_event)

        gate_subs = self._gate_subscribers.get(norm_gate)
        if gate_subs:
            for queue in list(gate_subs.values()):
                self._push_nonblocking(queue, normalized_event)

        for queue in list(self._command_subscribers.values()):
            self._push_nonblocking(queue, normalized_event)

    @asynccontextmanager
    async def subscribe_gate(self, gate_id: str) -> AsyncIterator[asyncio.Queue[GateWallLiveEvent]]:
        """Subscribe to live gate events for one gate_id with automatic cleanup."""
        norm_gate = _normalize_gate_id(gate_id)
        queue: asyncio.Queue[GateWallLiveEvent] = asyncio.Queue(maxsize=self._subscriber_queue_size)
        subs = self._gate_subscribers.setdefault(norm_gate, {})
        key = id(queue)
        subs[key] = queue
        try:
            yield queue
        finally:
            current_subs = self._gate_subscribers.get(norm_gate)
            if current_subs is not None:
                current_subs.pop(key, None)
                if not current_subs:
                    self._gate_subscribers.pop(norm_gate, None)

    @asynccontextmanager
    async def subscribe_command_live(self) -> AsyncIterator[asyncio.Queue[GateWallLiveEvent]]:
        """Subscribe to the global command event stream across all station gates."""
        queue: asyncio.Queue[GateWallLiveEvent] = asyncio.Queue(maxsize=self._subscriber_queue_size)
        key = id(queue)
        self._command_subscribers[key] = queue
        try:
            yield queue
        finally:
            self._command_subscribers.pop(key, None)

    def get_gate_wall_snapshot(self, gate_id: str) -> GateWallStateSnapshotResponse:
        """Return instant in-memory sticky snapshot for a 55-inch HDMI-2 TV kiosk."""
        norm_gate = _normalize_gate_id(gate_id)
        state = self._gate_states.get(norm_gate)
        if state is None:
            return GateWallStateSnapshotResponse(
                gate_id=norm_gate,
                updated_at=datetime.now(UTC),
                latest_vehicle_banner=None,
                latest_personnel_banner=None,
                recent_events=[],
            )
        return GateWallStateSnapshotResponse(
            gate_id=norm_gate,
            updated_at=state.updated_at,
            latest_vehicle_banner=state.latest_vehicle_banner,
            latest_personnel_banner=state.latest_personnel_banner,
            recent_events=list(state.recent_events),
        )

    def get_command_recent_events(self) -> list[GateWallLiveEvent]:
        """Return recent station-wide live events held in memory."""
        return list(self._command_recent_events)
