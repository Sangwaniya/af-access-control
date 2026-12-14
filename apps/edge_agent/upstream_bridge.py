"""Live-First + Outbox-Fallback upstream bridge from workstation edge_agent to ML110."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx
import structlog

from core_server.logging_guard import scrub_value
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from shared_contracts.enums import EdgeOperatingMode
from shared_contracts.schemas import (
    EdgeOutboxEventItem,
    EdgeReconcileBatchRequest,
    EdgeReconcileBatchResponse,
)

if TYPE_CHECKING:
    from edge_agent.core_discovery import CoreServerResolver
    from edge_agent.sync_worker import EdgeSyncWorker

_logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class UpstreamDispatchResult:
    """Outcome of pushing a workstation hardware event upstream to ML110."""

    upstream_synced: bool
    outbox_queued: bool
    operating_mode: EdgeOperatingMode
    error_detail: str | None = None


class UpstreamBridge:
    """Live-first push to ML110 when ONLINE_SYNCED with seamless AES-256-GCM outbox fallback."""

    def __init__(
        self,
        *,
        settings: EdgeSettings,
        store: EdgeStore,
        sync_worker: EdgeSyncWorker | None = None,
        http_client: httpx.AsyncClient | None = None,
        core_resolver: CoreServerResolver | None = None,
        push_timeout_sec: float = 2.5,
    ) -> None:
        self._settings = settings
        self._store = store
        self._sync_worker = sync_worker
        self._http_client = http_client
        self._core_resolver = core_resolver
        self._push_timeout_sec = push_timeout_sec

    def set_http_client(self, client: httpx.AsyncClient | None) -> None:
        """Replace upstream HTTP transport (primarily for LAN-cut testing)."""
        self._http_client = client

    async def current_operating_mode(self) -> EdgeOperatingMode:
        """Read current workstation operating mode from local SQLite state."""
        state = await self._store.get_sync_state()
        return state.operating_mode

    def _resolve_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._http_client is not None:
            return (self._http_client, False)
        if self._sync_worker is not None and self._sync_worker.http_client is not None:
            return (self._sync_worker.http_client, False)
        base_url = (
            self._core_resolver.active_url
            if self._core_resolver is not None
            else self._settings.CORE_SERVER_URL
        )
        return (
            httpx.AsyncClient(
                base_url=base_url,
                timeout=self._push_timeout_sec,
            ),
            True,
        )

    async def dispatch_event(
        self,
        event: EdgeOutboxEventItem,
        *,
        already_enqueued: bool = True,
    ) -> UpstreamDispatchResult:
        """Push event to ML110 immediately if ONLINE_SYNCED; else preserve in encrypted outbox."""
        now_utc = datetime.now(UTC)
        state = await self._store.get_sync_state()
        token = self._settings.EDGE_NODE_TOKEN.strip()

        if state.operating_mode is not EdgeOperatingMode.ONLINE_SYNCED or not token:
            if not already_enqueued:
                await self._store.enqueue_outbox_event(event)
            return UpstreamDispatchResult(
                upstream_synced=False,
                outbox_queued=True,
                operating_mode=state.operating_mode,
            )

        client, owns_client = self._resolve_client()
        req = EdgeReconcileBatchRequest(events=[event])
        try:
            resp = await client.post(
                "/api/v1/edge-sync/reconcile-batch",
                headers={"Authorization": f"Bearer {token}"},
                json=req.model_dump(mode="json"),
                timeout=self._push_timeout_sec,
            )
            resp.raise_for_status()
            parsed = EdgeReconcileBatchResponse.model_validate(resp.json())
            if already_enqueued and parsed.acked_outbox_ids:
                await self._store.mark_outbox_acked(parsed.acked_outbox_ids)
            await self._store.update_sync_state(
                operating_mode=EdgeOperatingMode.ONLINE_SYNCED,
                update_watermark=False,
                last_sync_attempt_at=now_utc,
                last_sync_success_at=datetime.now(UTC),
                last_error=None,
            )
            return UpstreamDispatchResult(
                upstream_synced=True,
                outbox_queued=False,
                operating_mode=EdgeOperatingMode.ONLINE_SYNCED,
            )
        except (httpx.RequestError, httpx.HTTPStatusError) as exc:
            is_transport_or_5xx = isinstance(exc, httpx.RequestError) or (
                isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500
            )
            if not already_enqueued:
                await self._store.enqueue_outbox_event(event)
            else:
                await self._store.increment_outbox_attempts([event.outbox_event_id])

            next_mode = (
                EdgeOperatingMode.ISLAND_AUTONOMOUS if is_transport_or_5xx else state.operating_mode
            )
            err_msg = f"{type(exc).__name__}: {exc}"[:240]
            await self._store.update_sync_state(
                operating_mode=next_mode,
                update_watermark=False,
                last_sync_attempt_at=now_utc,
                last_error=err_msg,
            )
            _logger.warning(
                "upstream_bridge_outbox_fallback",
                **scrub_value(
                    {
                        "workstation_code": self._settings.WORKSTATION_CODE,
                        "event_kind": event.event_kind.value,
                        "operating_mode": next_mode.value,
                        "detail": err_msg,
                    }
                ),
            )
            return UpstreamDispatchResult(
                upstream_synced=False,
                outbox_queued=True,
                operating_mode=next_mode,
                error_detail=err_msg,
            )
        finally:
            if owns_client:
                await client.aclose()
