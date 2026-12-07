"""Outbox-first reconnect synchronizer, paginated delta puller, and Island-Mode detector."""

from __future__ import annotations

import asyncio
import shutil
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import structlog

from core_server.logging_guard import scrub_value
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from shared_contracts.enums import EdgeOperatingMode
from shared_contracts.schemas import (
    EdgeDeltaSnapshotResponse,
    EdgeHeartbeatRequest,
    EdgeReconcileBatchRequest,
    EdgeReconcileBatchResponse,
)

_logger = structlog.get_logger(__name__)
_BYTES_PER_GB = 1024**3


@dataclass(frozen=True, slots=True)
class EdgeSyncCycleReport:
    """Outcome summary emitted after a single edge synchronization cycle."""

    operating_mode: EdgeOperatingMode
    flushed_outbox_events: int
    delta_pages_pulled: int
    identities_synced: int
    vehicles_synced: int
    outbox_pending_count: int
    last_synced_watermark: datetime | None
    error_detail: str | None = None


def _measure_free_gb(path_str: str | None) -> float | None:
    if path_str is None or not path_str.strip():
        return None
    target = Path(path_str)
    probe = target if target.exists() else target.parent
    if not probe.exists():
        return None
    usage = shutil.disk_usage(probe)
    return round(usage.free / _BYTES_PER_GB, 2)


class EdgeSyncWorker:
    """Outbox-first cold-boot and fiber-recovery synchronizer for afs-edge-agent."""

    def __init__(
        self,
        *,
        settings: EdgeSettings,
        store: EdgeStore,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._http_client = http_client
        self._cycle_lock = asyncio.Lock()
        self._bg_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def set_http_client(self, client: httpx.AsyncClient | None) -> None:
        """Replace the HTTP transport client (used to simulate LAN cuts/restorations)."""
        self._http_client = client

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._settings.EDGE_NODE_TOKEN}"}

    async def _flush_outbox_first(self, client: httpx.AsyncClient) -> int:
        total_flushed = 0
        while True:
            pending = await self._store.read_pending_outbox(limit=100)
            if not pending:
                break
            req = EdgeReconcileBatchRequest(events=pending)
            resp = await client.post(
                "/api/v1/edge-sync/reconcile-batch",
                headers=self._auth_headers(),
                json=req.model_dump(mode="json"),
            )
            resp.raise_for_status()
            parsed = EdgeReconcileBatchResponse.model_validate(resp.json())
            if not parsed.acked_outbox_ids:  # pragma: no cover - defensive loop guard
                break
            await self._store.mark_outbox_acked(parsed.acked_outbox_ids)
            total_flushed += len(parsed.acked_outbox_ids)
        return total_flushed

    async def _pull_paginated_delta(
        self,
        client: httpx.AsyncClient,
        *,
        initial_watermark: datetime | None,
    ) -> tuple[int, int, int, datetime | None]:
        pages = 0
        identities_count = 0
        vehicles_count = 0
        cursor: str | None = None
        since_param: datetime | None = initial_watermark
        cycle_watermark: datetime | None = initial_watermark

        while True:
            params: dict[str, str | int] = {"limit": self._settings.DELTA_PAGE_LIMIT}
            if since_param is not None:
                params["since_utc"] = since_param.isoformat()
            if cursor is not None:
                params["cursor"] = cursor

            resp = await client.get(
                "/api/v1/edge-sync/delta",
                headers=self._auth_headers(),
                params=params,
            )
            resp.raise_for_status()
            delta = EdgeDeltaSnapshotResponse.model_validate(resp.json())
            await self._store.apply_delta_snapshot(delta)

            pages += 1
            identities_count += len(delta.identities)
            vehicles_count += len(delta.vehicles)
            if pages == 1:
                cycle_watermark = delta.server_watermark_utc

            if not delta.has_more:
                break
            if delta.next_cursor is not None:
                cursor = delta.next_cursor
            elif delta.next_since_utc is not None:
                since_param = delta.next_since_utc
            else:  # pragma: no cover - defensive pagination termination
                break

        return (pages, identities_count, vehicles_count, cycle_watermark)

    async def _post_heartbeat(
        self,
        client: httpx.AsyncClient,
        *,
        watermark: datetime | None,
        pending_count: int,
    ) -> None:
        ssd_path = self._settings.STORAGE_SSD_PATH or str(Path(self._settings.LOCAL_DB_PATH).parent)
        hb = EdgeHeartbeatRequest(
            operating_mode=EdgeOperatingMode.ONLINE_SYNCED,
            last_synced_watermark=watermark,
            outbox_pending_count=pending_count,
            ssd_free_gb=_measure_free_gb(ssd_path),
            hdd_free_gb=_measure_free_gb(self._settings.STORAGE_HDD_PATH),
            software_version=self._settings.APP_VERSION,
        )
        resp = await client.post(
            "/api/v1/edge-sync/heartbeat",
            headers=self._auth_headers(),
            json=hb.model_dump(mode="json"),
        )
        resp.raise_for_status()

    async def run_sync_cycle(
        self,
        client: httpx.AsyncClient | None = None,
    ) -> EdgeSyncCycleReport:
        """Execute Outbox Flush -> Delta Pull -> Heartbeat; failover gracefully on error."""
        async with self._cycle_lock:
            now_utc = datetime.now(UTC)
            prev_state = await self._store.get_sync_state()

            owns_client = client is None and self._http_client is None
            active_client = client or self._http_client
            if active_client is None:
                active_client = httpx.AsyncClient(
                    base_url=self._settings.CORE_SERVER_URL,
                    timeout=self._settings.HTTP_TIMEOUT_SEC,
                )

            try:
                flushed = await self._flush_outbox_first(active_client)
                pages, id_count, veh_count, next_watermark = await self._pull_paginated_delta(
                    active_client,
                    initial_watermark=prev_state.last_synced_watermark,
                )
                pending_after = await self._store.count_pending_outbox()
                await self._post_heartbeat(
                    active_client,
                    watermark=next_watermark,
                    pending_count=pending_after,
                )
                await self._store.update_sync_state(
                    operating_mode=EdgeOperatingMode.ONLINE_SYNCED,
                    last_synced_watermark=next_watermark,
                    update_watermark=True,
                    last_sync_attempt_at=now_utc,
                    last_sync_success_at=datetime.now(UTC),
                    last_error=None,
                )
                return EdgeSyncCycleReport(
                    operating_mode=EdgeOperatingMode.ONLINE_SYNCED,
                    flushed_outbox_events=flushed,
                    delta_pages_pulled=pages,
                    identities_synced=id_count,
                    vehicles_synced=veh_count,
                    outbox_pending_count=pending_after,
                    last_synced_watermark=next_watermark,
                    error_detail=None,
                )
            except (httpx.RequestError, httpx.HTTPStatusError) as exc:
                is_server_or_transport = isinstance(exc, httpx.RequestError) or (
                    isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500
                )
                pending_items = await self._store.read_pending_outbox(limit=100)
                if pending_items:
                    await self._store.increment_outbox_attempts(
                        [item.outbox_event_id for item in pending_items]
                    )
                pending_count = await self._store.count_pending_outbox()
                err_msg = f"{type(exc).__name__}: {exc}"[:240]
                next_mode = (
                    EdgeOperatingMode.ISLAND_AUTONOMOUS
                    if is_server_or_transport
                    else prev_state.operating_mode
                )
                await self._store.update_sync_state(
                    operating_mode=next_mode,
                    update_watermark=False,
                    last_sync_attempt_at=now_utc,
                    last_error=err_msg,
                )
                _logger.warning(
                    "edge_sync_island_failover",
                    **scrub_value(
                        {
                            "workstation_code": self._settings.WORKSTATION_CODE,
                            "operating_mode": next_mode.value,
                            "outbox_pending_count": pending_count,
                            "detail": err_msg,
                        }
                    ),
                )
                return EdgeSyncCycleReport(
                    operating_mode=next_mode,
                    flushed_outbox_events=0,
                    delta_pages_pulled=0,
                    identities_synced=0,
                    vehicles_synced=0,
                    outbox_pending_count=pending_count,
                    last_synced_watermark=prev_state.last_synced_watermark,
                    error_detail=err_msg,
                )
            finally:
                if owns_client:
                    await active_client.aclose()

    async def _background_loop(self) -> None:  # pragma: no cover - runtime daemon loop
        while not self._stop_event.is_set():
            await self.run_sync_cycle()
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._settings.SYNC_INTERVAL_SEC,
                )
            except TimeoutError:
                continue

    def start_background_loop(self) -> None:  # pragma: no cover - runtime daemon loop
        """Start periodic background sync loop when START_BACKGROUND_SYNC=True."""
        if self._bg_task is None or self._bg_task.done():
            self._stop_event.clear()
            self._bg_task = asyncio.create_task(self._background_loop())

    async def stop_background_loop(self) -> None:  # pragma: no cover - runtime daemon loop
        """Gracefully stop periodic background sync loop."""
        self._stop_event.set()
        if self._bg_task is not None:
            self._bg_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._bg_task
            self._bg_task = None
