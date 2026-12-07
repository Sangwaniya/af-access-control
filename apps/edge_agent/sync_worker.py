"""Outbox-first reconnect synchronizer, delta puller, HDD backup mirror & Island-Mode loop."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import shutil
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx
import structlog

from core_server.logging_guard import scrub_value
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from shared_contracts.enums import EdgeOperatingMode
from shared_contracts.schemas import (
    BackupLatestMetaResponse,
    EdgeDeltaSnapshotResponse,
    EdgeHeartbeatRequest,
    EdgeReconcileBatchRequest,
    EdgeReconcileBatchResponse,
)

_logger = structlog.get_logger(__name__)
_BYTES_PER_GB = 1024**3
_MIN_LOCAL_MIRROR_FILES = 2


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
    mirrored_backup_id: UUID | None = None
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


def _prune_old_local_mirrors(
    mirror_dir: Path,
    *,
    retention_days: int,
    now_utc: datetime,
) -> None:
    """Prune local .afsbkp mirror files older than retention_days, keeping >= 2 newest."""
    files = sorted(
        (p for p in mirror_dir.glob("*.afsbkp") if p.is_file()),
        key=lambda p: (p.stat().st_mtime, p.name),
        reverse=True,
    )
    if len(files) <= _MIN_LOCAL_MIRROR_FILES:
        return
    cutoff = now_utc - timedelta(days=retention_days)
    for old_file in files[_MIN_LOCAL_MIRROR_FILES:]:
        mtime_utc = datetime.fromtimestamp(old_file.stat().st_mtime, tz=UTC)
        if mtime_utc < cutoff:
            old_file.unlink(missing_ok=True)


def _prepare_mirror_staging(
    mirror_dir: Path,
    filename: str,
    prev_mirrored_id: UUID | None,
    snapshot_id: UUID,
) -> tuple[bool, Path, Path]:
    target_path = mirror_dir / filename
    tmp_path = mirror_dir / f"{filename}.tmp"
    if prev_mirrored_id == snapshot_id and target_path.is_file():
        return (False, target_path, tmp_path)
    mirror_dir.mkdir(parents=True, exist_ok=True)
    return (True, target_path, tmp_path)


def _discard_tmp_file(tmp_path: Path) -> None:
    tmp_path.unlink(missing_ok=True)


def _finalize_mirror_write(
    tmp_path: Path,
    target_path: Path,
    mirror_dir: Path,
    *,
    retention_days: int,
    now_utc: datetime,
) -> None:
    os.replace(tmp_path, target_path)
    _prune_old_local_mirrors(
        mirror_dir,
        retention_days=retention_days,
        now_utc=now_utc,
    )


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

    @property
    def http_client(self) -> httpx.AsyncClient | None:
        """Return currently configured upstream HTTP transport client."""
        return self._http_client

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

    async def _sync_hdd_backup_mirror(
        self,
        client: httpx.AsyncClient,
        *,
        prev_mirrored_id: UUID | None,
        prev_mirrored_at: datetime | None,
    ) -> tuple[UUID | None, datetime | None, bool]:
        meta_resp = await client.get(
            "/api/v1/ha/backups/latest-meta",
            headers=self._auth_headers(),
        )
        meta_resp.raise_for_status()
        meta = BackupLatestMetaResponse.model_validate(meta_resp.json())

        mirror_dir_str = self._settings.HDD_BACKUP_MIRROR_DIR
        if (
            not meta.available
            or meta.snapshot is None
            or mirror_dir_str is None
            or not mirror_dir_str.strip()
        ):
            return (prev_mirrored_id, prev_mirrored_at, False)

        snapshot = meta.snapshot
        mirror_dir = Path(mirror_dir_str)
        needs_download, target_path, tmp_path = await asyncio.to_thread(
            _prepare_mirror_staging,
            mirror_dir,
            snapshot.archive_filename,
            prev_mirrored_id,
            snapshot.id,
        )
        if not needs_download:
            return (prev_mirrored_id, prev_mirrored_at, False)

        hasher = hashlib.sha256()
        async with client.stream(
            "GET",
            f"/api/v1/ha/backups/{snapshot.id}/download-mirror",
            headers=self._auth_headers(),
        ) as dl_resp:
            dl_resp.raise_for_status()
            handle = await asyncio.to_thread(tmp_path.open, "wb")
            try:
                async for chunk in dl_resp.aiter_bytes():
                    hasher.update(chunk)
                    await asyncio.to_thread(handle.write, chunk)
            finally:
                await asyncio.to_thread(handle.close)

        if not hmac.compare_digest(hasher.hexdigest(), snapshot.ciphertext_sha256):
            await asyncio.to_thread(_discard_tmp_file, tmp_path)
            _logger.error(
                "edge_backup_mirror_checksum_mismatch",
                **scrub_value(
                    {
                        "workstation_code": self._settings.WORKSTATION_CODE,
                        "snapshot_id": str(snapshot.id),
                        "snapshot_code": snapshot.snapshot_code,
                    }
                ),
            )
            return (prev_mirrored_id, prev_mirrored_at, False)

        mirrored_now = datetime.now(UTC)
        await asyncio.to_thread(
            _finalize_mirror_write,
            tmp_path,
            target_path,
            mirror_dir,
            retention_days=self._settings.BACKUP_RETENTION_DAYS,
            now_utc=mirrored_now,
        )
        return (snapshot.id, mirrored_now, True)

    async def _post_heartbeat(
        self,
        client: httpx.AsyncClient,
        *,
        watermark: datetime | None,
        pending_count: int,
        last_mirrored_backup_id: UUID | None,
        last_mirrored_at: datetime | None,
    ) -> None:
        ssd_path = self._settings.STORAGE_SSD_PATH or str(Path(self._settings.LOCAL_DB_PATH).parent)
        hdd_path = self._settings.STORAGE_HDD_PATH or self._settings.HDD_BACKUP_MIRROR_DIR
        hb = EdgeHeartbeatRequest(
            operating_mode=EdgeOperatingMode.ONLINE_SYNCED,
            last_synced_watermark=watermark,
            outbox_pending_count=pending_count,
            ssd_free_gb=_measure_free_gb(ssd_path),
            hdd_free_gb=_measure_free_gb(hdd_path),
            last_mirrored_backup_id=last_mirrored_backup_id,
            last_mirrored_at=last_mirrored_at,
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
        """Execute Outbox Flush -> Delta Pull -> HDD Mirror -> Heartbeat."""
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
                mirrored_id, mirrored_at, mirror_updated = await self._sync_hdd_backup_mirror(
                    active_client,
                    prev_mirrored_id=prev_state.last_mirrored_backup_id,
                    prev_mirrored_at=prev_state.last_mirrored_at,
                )
                pending_after = await self._store.count_pending_outbox()
                await self._post_heartbeat(
                    active_client,
                    watermark=next_watermark,
                    pending_count=pending_after,
                    last_mirrored_backup_id=mirrored_id,
                    last_mirrored_at=mirrored_at,
                )
                await self._store.update_sync_state(
                    operating_mode=EdgeOperatingMode.ONLINE_SYNCED,
                    last_synced_watermark=next_watermark,
                    update_watermark=True,
                    last_sync_attempt_at=now_utc,
                    last_sync_success_at=datetime.now(UTC),
                    last_error=None,
                    last_mirrored_backup_id=mirrored_id,
                    last_mirrored_at=mirrored_at,
                    update_mirror=mirror_updated,
                )
                return EdgeSyncCycleReport(
                    operating_mode=EdgeOperatingMode.ONLINE_SYNCED,
                    flushed_outbox_events=flushed,
                    delta_pages_pulled=pages,
                    identities_synced=id_count,
                    vehicles_synced=veh_count,
                    outbox_pending_count=pending_after,
                    last_synced_watermark=next_watermark,
                    mirrored_backup_id=mirrored_id,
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
                    mirrored_backup_id=prev_state.last_mirrored_backup_id,
                    error_detail=err_msg,
                )
            finally:
                if owns_client:
                    await active_client.aclose()

    async def _background_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.run_sync_cycle()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive daemon guard
                _logger.error(
                    "edge_sync_background_cycle_error",
                    **scrub_value(
                        {
                            "workstation_code": self._settings.WORKSTATION_CODE,
                            "detail": str(exc)[:240],
                        }
                    ),
                )
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._settings.SYNC_INTERVAL_SEC,
                )
            except TimeoutError:
                continue

    def start_background_loop(self) -> None:
        """Start periodic background sync loop for unattended cold-boot catch-up."""
        if self._bg_task is None or self._bg_task.done():
            self._stop_event.clear()
            self._bg_task = asyncio.create_task(self._background_loop())

    async def stop_background_loop(self) -> None:
        """Gracefully stop periodic background sync loop without orphan tasks."""
        self._stop_event.set()
        if self._bg_task is not None:
            self._bg_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._bg_task
            self._bg_task = None
