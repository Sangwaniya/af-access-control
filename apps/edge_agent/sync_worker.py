"""Outbox-first reconnect synchronizer, delta puller, HDD backup mirror & Island-Mode loop."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import shutil
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import structlog

from core_server.logging_guard import scrub_value
from core_server.security.release_signer import (
    Ed25519ReleaseVerifier,
    ReleaseCryptoError,
    compare_semver,
    safe_extract_payload_tar,
)
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from edge_agent.hardware.adb_ba_adapter import _COMPANION_APK_VERSION_CODE
from shared_contracts.enums import (
    EdgeHardwareDeviceState,
    EdgeHardwareEventKind,
    EdgeOperatingMode,
    PresenceState,
    PunchDecision,
)
from shared_contracts.schemas import (
    AdbBreathalyzerStatusResponse,
    BackupLatestMetaResponse,
    EdgeDeltaSnapshotResponse,
    EdgeHardwareLiveEvent,
    EdgeHeartbeatRequest,
    EdgeReconcileBatchRequest,
    EdgeReconcileBatchResponse,
    EdgeTargetReleaseResponse,
    RecentFrtPunchesResponse,
    RecentFrtPunchItem,
)

if TYPE_CHECKING:
    from edge_agent.core_discovery import CoreServerResolver
    from edge_agent.hardware.adb_ba_adapter import WorkstationAdbBreathalyzerAdapter
    from edge_agent.main import EdgeHardwareEventBus

_logger = structlog.get_logger(__name__)
_IST_TZ = ZoneInfo("Asia/Kolkata")
_BYTES_PER_GB = 1024**3
_MIN_LOCAL_MIRROR_FILES = 2
_LOGCAT_D_KV_RE = re.compile(
    r"^[A-Z]/([A-Za-z0-9_]+)\(\s*\d+\):\s*key\s*=\s*([A-Z0-9_]+)\s*,value\s*=\s*(.*?)\s*$"
)
_LOGCAT_UPLOAD_RE = re.compile(r"^[A-Z]/([A-Za-z0-9_]+)\(\s*\d+\):\s*uploadWebService:")


def _scale_sc806_unit_to_bac(raw_val: float, unit: str) -> float:
    lower_u = (unit or "").strip().lower()
    if "ug/l" in lower_u:
        return round(raw_val / 10.0, 3)
    if "mg/l" in lower_u and "100ml" not in lower_u:
        return round(raw_val * 200.0, 3)
    return round(raw_val, 3)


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
    upgraded_to_version: str | None = None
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


def _detect_local_mac_address() -> str | None:
    """Read primary active Ethernet NIC MAC from Linux sysfs without raising."""
    sys_net = Path("/sys/class/net")
    if not sys_net.is_dir():
        return None
    candidates: list[tuple[int, str]] = []
    for iface_dir in sorted(sys_net.iterdir(), key=lambda p: p.name):
        name = iface_dir.name
        if name == "lo" or name.startswith(("docker", "veth", "br-", "virbr")):
            continue
        addr_file = iface_dir / "address"
        if not addr_file.is_file():
            continue
        with suppress(OSError):
            raw = addr_file.read_text(encoding="utf-8", errors="ignore").strip().upper()
            if len(raw) != 17 or raw == "00:00:00:00:00:00":
                continue
            state_file = iface_dir / "operstate"
            is_up = False
            if state_file.is_file():
                operstate = state_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
                is_up = operstate == "up"
            priority = 0 if (is_up and name.startswith(("en", "eth"))) else (1 if is_up else 2)
            candidates.append((priority, raw))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


class EdgeSyncWorker:
    """Outbox-first cold-boot and fiber-recovery synchronizer for afs-edge-agent."""

    def __init__(
        self,
        *,
        settings: EdgeSettings,
        store: EdgeStore,
        http_client: httpx.AsyncClient | None = None,
        adb_ba_adapter: WorkstationAdbBreathalyzerAdapter | None = None,
        hardware_event_bus: EdgeHardwareEventBus | None = None,
        core_resolver: CoreServerResolver | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._http_client = http_client
        self._adb_ba_adapter = adb_ba_adapter
        self._hw_bus = hardware_event_bus
        self._core_resolver = core_resolver
        self._armed_ba_active = False
        self._armed_session: dict[str, Any] | None = None
        self._active_ba_gate_id: str | None = None
        self._active_ba_punch_direction: Literal["IN", "OUT", "BOTH"] | None = None
        self._active_ba_device_serials: list[str] | None = None
        self._active_ba_disconnect_grace_sec: int | None = None
        self._core_recent_punches: list[RecentFrtPunchItem] = []
        self._core_recent_punches_total: int = 0
        self._core_recent_punches_has_more: bool = False
        self._core_recent_punches_gate: str | None = None
        self._core_recent_punches_direction: str | None = None
        self._core_recent_punches_serials: tuple[str, ...] = ()
        self._last_adb_state_key: tuple[EdgeHardwareDeviceState, str | None] | None = None
        self._last_popup_key: tuple[str, str | None] | None = None
        self._last_synced_gate_on_device: str | None = None
        self._last_synced_ba_sig_on_device: tuple[str, str, tuple[str, ...], int] | None = None
        self._xls_activity_handler: Callable[[str, str], Awaitable[None]] | None = None
        self._live_logcat_handler: Callable[[str, float, str], Awaitable[None]] | None = None
        self._logcat_task: asyncio.Task[None] | None = None
        self._logcat_serial: str | None = None
        self._companion_apk_path = (
            Path(__file__).resolve().parent / "assets" / "afs_breathcapsule.apk"
        )
        self._cycle_lock = asyncio.Lock()
        self._adb_sync_lock = asyncio.Lock()
        self._bg_task: asyncio.Task[None] | None = None
        self._adb_watch_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._local_mac = self._settings.WORKSTATION_MAC_ADDRESS or (
            _detect_local_mac_address() if http_client is None else None
        )
        self._active_software_version = self._load_persisted_software_version()

    def set_armed_ba_session(
        self,
        active: bool,
        armed_session: dict[str, Any] | None = None,
    ) -> None:
        """Track whether SC806 currently holds an active user-armed BA session."""
        self._armed_ba_active = active
        self._armed_session = armed_session if active else None

    def set_xls_activity_handler(
        self,
        handler: Callable[[str, str], Awaitable[None]] | None,
    ) -> None:
        """Register callback invoked when SC806 test_record.xls stat is observed."""
        self._xls_activity_handler = handler

    def set_live_logcat_handler(
        self,
        handler: Callable[[str, float, str], Awaitable[None]] | None,
    ) -> None:
        """Register callback invoked when real-time BR logcat emits a completed blow."""
        self._live_logcat_handler = handler

    async def get_active_ba_gate_id(self) -> str:
        """Return persisted workstation BA gate ID, defaulting to ASSIGNED_GATE_ID."""
        if self._active_ba_gate_id is None:
            self._active_ba_gate_id = await self._store.get_ba_gate_id(
                self._settings.ASSIGNED_GATE_ID
            )
        return self._active_ba_gate_id

    async def get_ba_settings(
        self,
    ) -> tuple[str, Literal["IN", "OUT", "BOTH"], list[str], int]:
        """Return (gate_id, punch_direction, device_serials, disconnect_grace_sec)."""
        gate = await self.get_active_ba_gate_id()
        if self._active_ba_punch_direction is None:
            self._active_ba_punch_direction = await self._store.get_ba_punch_direction()
        if self._active_ba_device_serials is None:
            self._active_ba_device_serials = await self._store.get_ba_device_serials()
        if self._active_ba_disconnect_grace_sec is None:
            self._active_ba_disconnect_grace_sec = await self._store.get_ba_disconnect_grace_sec()
        return (
            gate,
            self._active_ba_punch_direction,
            list(self._active_ba_device_serials),
            self._active_ba_disconnect_grace_sec,
        )

    async def set_ba_settings(
        self,
        *,
        gate_id: str | None = None,
        punch_direction: str | None = None,
        device_serials: list[str] | None = None,
        disconnect_grace_sec: int | None = None,
    ) -> tuple[str, Literal["IN", "OUT", "BOTH"], list[str], int]:
        """Persist BA test settings and invalidate cached punch lists if filters changed."""
        cur_gate, cur_dir, cur_serials, cur_grace = await self.get_ba_settings()
        filters_changed = False
        if gate_id is not None:
            next_gate = await self._store.set_ba_gate_id(gate_id)
            if next_gate != cur_gate:
                filters_changed = True
            self._active_ba_gate_id = next_gate
        if punch_direction is not None:
            next_dir = await self._store.set_ba_punch_direction(punch_direction)
            if next_dir != cur_dir:
                filters_changed = True
            self._active_ba_punch_direction = next_dir
        if device_serials is not None:
            next_serials = await self._store.set_ba_device_serials(device_serials)
            if next_serials != cur_serials:
                filters_changed = True
            self._active_ba_device_serials = next_serials
        if disconnect_grace_sec is not None:
            next_grace = await self._store.set_ba_disconnect_grace_sec(disconnect_grace_sec)
            if next_grace != cur_grace:
                self._last_synced_ba_sig_on_device = None
            self._active_ba_disconnect_grace_sec = next_grace

        if filters_changed:
            self._core_recent_punches = []
            self._core_recent_punches_total = 0
            self._core_recent_punches_has_more = False
            self._core_recent_punches_gate = None
            self._core_recent_punches_direction = None
            self._core_recent_punches_serials = ()
            self._last_popup_key = None
            self._last_synced_ba_sig_on_device = None
            if self._adb_ba_adapter is not None:
                self._adb_ba_adapter.invalidate_device_session_caches(None)
        return await self.get_ba_settings()

    async def set_active_ba_gate_id(self, gate_id: str) -> str:
        """Persist a new BA gate for this workstation and invalidate cached gate punches."""
        gate, _, _, _ = await self.set_ba_settings(gate_id=gate_id)
        return gate

    @staticmethod
    def _is_entry_punch(item: RecentFrtPunchItem) -> bool:
        return item.decision == PunchDecision.ACCEPTED_IN or (
            item.decision == PunchDecision.DUPLICATE_IGNORED
            and item.resulting_presence != PresenceState.OUTSIDE
        )

    @classmethod
    def _is_direction_match(cls, item: RecentFrtPunchItem, direction: str) -> bool:
        norm_dir = direction.strip().upper()
        if norm_dir == "IN":
            return cls._is_entry_punch(item)
        if norm_dir == "OUT":
            return item.decision == PunchDecision.ACCEPTED_OUT or (
                item.decision == PunchDecision.DUPLICATE_IGNORED
                and item.resulting_presence == PresenceState.OUTSIDE
            )
        return item.decision in {
            PunchDecision.ACCEPTED_IN,
            PunchDecision.ACCEPTED_OUT,
            PunchDecision.DUPLICATE_IGNORED,
        }

    @staticmethod
    def _dedupe_sorted_punches(items: list[RecentFrtPunchItem]) -> list[RecentFrtPunchItem]:
        ordered = sorted(items, key=lambda item: item.event_time, reverse=True)
        deduped: list[RecentFrtPunchItem] = []
        seen: set[str] = set()
        for item in ordered:
            key = str(item.identity_id or item.device_pin or item.employee_id)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped

    async def get_merged_recent_punches(
        self,
        *,
        limit: int = 15,
        offset: int = 0,
        gate_id: str | None = None,
        entry_only: bool = False,
        punch_direction: str | None = None,
        device_serials: list[str] | None = None,
    ) -> list[RecentFrtPunchItem]:
        """Merge local Island punches with ML110 Core FRT punches sorted newest first."""
        page = await self.list_recent_punches_page(
            limit=limit,
            offset=offset,
            gate_id=gate_id,
            entry_only=entry_only,
            punch_direction=punch_direction,
            device_serials=device_serials,
            refresh_from_core=False,
        )
        return list(page.items)

    async def list_recent_punches_page(
        self,
        *,
        gate_id: str | None = None,
        limit: int = 10,
        offset: int = 0,
        entry_only: bool = True,
        punch_direction: str | None = None,
        device_serials: list[str] | None = None,
        refresh_from_core: bool = False,
    ) -> RecentFrtPunchesResponse:
        """Return paginated, gate/direction/device-filtered FRT punches across Core + Edge."""
        (
            active_ba_gate,
            active_dir,
            active_serials,
            _,
        ) = await self.get_ba_settings()
        raw_gate = gate_id.strip().upper() if gate_id and gate_id.strip() else active_ba_gate
        normalized_gate = None if raw_gate == "ALL" else raw_gate
        raw_dir = (
            punch_direction.strip().upper()
            if punch_direction and punch_direction.strip()
            else (active_dir if gate_id is None else ("IN" if entry_only else "BOTH"))
        )
        effective_dir: Literal["IN", "OUT", "BOTH"] = (
            raw_dir if raw_dir in {"IN", "OUT", "BOTH"} else "IN"  # type: ignore[assignment]
        )
        raw_serials = device_serials if device_serials is not None else active_serials
        cleaned_serials = [
            s.strip() for s in raw_serials if s.strip() and s.strip().upper() != "ALL"
        ]
        serials_key = tuple(sorted(set(cleaned_serials)))

        local_items = await self._store.list_recent_local_punches(
            limit=max(offset + limit + 25, 50),
            offset=0,
            gate_id=normalized_gate or "ALL",
            entry_only=effective_dir == "IN",
            punch_direction=effective_dir,
            device_serials=cleaned_serials,
        )

        effective_cache_gate = normalized_gate or "ALL"
        cache_matches = (
            self._core_recent_punches_gate == effective_cache_gate
            and self._core_recent_punches_direction == effective_dir
            and self._core_recent_punches_serials == serials_key
            and len(self._core_recent_punches) > 0
        )
        core_items = list(self._core_recent_punches) if cache_matches else []
        core_total_hint = self._core_recent_punches_total if cache_matches else 0
        core_has_more_hint = False

        needs_core_fetch = (
            refresh_from_core
            or not cache_matches
            or ((offset + limit) > len(core_items) and self._core_recent_punches_has_more)
        )

        if needs_core_fetch:
            fetched = await self._fetch_core_recent_punches(
                gate_id=effective_cache_gate,
                limit=min(max(offset + limit, 10), 500),
                offset=0,
                punch_direction=effective_dir,
                device_serials=cleaned_serials,
            )
            if fetched is not None:
                core_items = list(fetched.items)
                core_total_hint = fetched.total_count
                core_has_more_hint = fetched.has_more
                if (
                    effective_cache_gate == active_ba_gate
                    and effective_dir == active_dir
                    and serials_key == tuple(sorted(set(active_serials)))
                ):
                    self._core_recent_punches = list(fetched.items)
                    self._core_recent_punches_total = fetched.total_count
                    self._core_recent_punches_has_more = fetched.has_more
                    self._core_recent_punches_gate = effective_cache_gate
                    self._core_recent_punches_direction = effective_dir
                    self._core_recent_punches_serials = serials_key

        filtered_core = [
            item
            for item in core_items
            if (normalized_gate is None or item.gate_id == normalized_gate)
            and (not serials_key or item.device_serial in serials_key)
            and self._is_direction_match(item, effective_dir)
        ]
        deduped = self._dedupe_sorted_punches([*local_items, *filtered_core])
        total_count = max(len(deduped), core_total_hint)
        page_items = deduped[offset : offset + limit]
        has_more = core_has_more_hint or ((offset + len(page_items)) < total_count)
        return RecentFrtPunchesResponse(
            items=page_items,
            server_time_utc=datetime.now(UTC),
            gate_id=effective_cache_gate,
            punch_direction=effective_dir,
            device_serials=cleaned_serials,
            limit=limit,
            offset=offset,
            total_count=total_count,
            has_more=has_more,
        )

    def _active_core_url(self) -> str:
        if self._core_resolver is not None:
            return self._core_resolver.active_url
        return self._settings.CORE_SERVER_URL

    async def _fetch_core_recent_punches(
        self,
        *,
        gate_id: str | None,
        limit: int,
        offset: int = 0,
        entry_only: bool = False,
        punch_direction: str | None = None,
        device_serials: list[str] | None = None,
    ) -> RecentFrtPunchesResponse | None:
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            base_url=self._active_core_url(),
            timeout=self._settings.HTTP_TIMEOUT_SEC,
        )
        try:
            direction = (
                punch_direction.strip().upper()
                if punch_direction
                else ("IN" if entry_only else "BOTH")
            )
            params: dict[str, Any] = {
                "limit": limit,
                "offset": offset,
                "entry_only": direction == "IN",
                "punch_direction": direction,
            }
            if gate_id:
                params["gate_id"] = gate_id
            if device_serials:
                params["device_serials"] = ",".join(device_serials)
            resp = await client.get(
                "/api/v1/edge-sync/recent-punches",
                headers=self._auth_headers(),
                params=params,
            )
            if resp.status_code == 200:
                return RecentFrtPunchesResponse.model_validate(resp.json())
        except Exception:
            return None
        finally:
            if owns_client:
                await client.aclose()
        return None

    async def _pull_recent_punches(self, client: httpx.AsyncClient) -> None:
        active_gate, active_dir, active_serials, _ = await self.get_ba_settings()
        params: dict[str, Any] = {
            "limit": 50,
            "offset": 0,
            "gate_id": active_gate,
            "entry_only": active_dir == "IN",
            "punch_direction": active_dir,
        }
        if active_serials:
            params["device_serials"] = ",".join(active_serials)
        with suppress(Exception):
            resp = await client.get(
                "/api/v1/edge-sync/recent-punches",
                headers=self._auth_headers(),
                params=params,
            )
            if resp.status_code == 200:
                parsed = RecentFrtPunchesResponse.model_validate(resp.json())
                self._core_recent_punches = list(parsed.items)
                self._core_recent_punches_total = parsed.total_count
                self._core_recent_punches_has_more = parsed.has_more
                self._core_recent_punches_gate = active_gate
                self._core_recent_punches_direction = active_dir
                self._core_recent_punches_serials = tuple(sorted(set(active_serials)))

    async def _publish_adb_status_if_changed(
        self,
        adb_health: AdbBreathalyzerStatusResponse | None,
        active_ba_gate: str,
        active_dir: Literal["IN", "OUT", "BOTH"] = "IN",
        active_serials: list[str] | None = None,
        active_grace_sec: int = 60,
    ) -> bool:
        if adb_health is None:
            return False
        next_key = (adb_health.state, adb_health.device_serial)
        changed = self._last_adb_state_key != next_key
        if changed:
            self._last_adb_state_key = next_key
            if (
                adb_health.state is not EdgeHardwareDeviceState.CONNECTED_READY
                and self._adb_ba_adapter is not None
            ):
                self._adb_ba_adapter.invalidate_device_session_caches(None)
                self._adb_ba_adapter._companion_checked_serials.clear()
                self._last_popup_key = None
                self._last_synced_gate_on_device = None
                self._last_synced_ba_sig_on_device = None
                self._stop_logcat_watcher()
            first_time_setup = (
                await self._store.is_ba_device_first_time(adb_health.device_serial)
                if adb_health.state is EdgeHardwareDeviceState.CONNECTED_READY
                else False
            )
            if self._hw_bus is not None:
                self._hw_bus.publish(
                    EdgeHardwareLiveEvent(
                        event_id=uuid4(),
                        event_kind=EdgeHardwareEventKind.ADB_BA_STATUS_CHANGED,
                        workstation_code=self._settings.WORKSTATION_CODE,
                        gate_id=active_ba_gate,
                        emitted_at=datetime.now(UTC),
                        adb_ba_status=adb_health,
                        ba_gate_id=active_ba_gate,
                        ba_punch_direction=active_dir,
                        ba_device_serials=list(active_serials or []),
                        ba_disconnect_grace_sec=active_grace_sec,
                        ba_first_time_setup_required=first_time_setup,
                        ba_armed_active=self._armed_ba_active,
                        ba_armed_name=(
                            str(self._armed_session.get("employee_name"))
                            if self._armed_session
                            else None
                        ),
                    )
                )
        return changed and adb_health.state is EdgeHardwareDeviceState.CONNECTED_READY

    async def _sync_ba_usb_roster(
        self,
        adb_health: AdbBreathalyzerStatusResponse | None,
    ) -> None:
        async with self._adb_sync_lock:
            active_gate, active_dir, active_serials, active_grace = await self.get_ba_settings()
            just_connected = await self._publish_adb_status_if_changed(
                adb_health,
                active_gate,
                active_dir,
                active_serials,
                active_grace,
            )
            if (
                self._adb_ba_adapter is None
                or adb_health is None
                or adb_health.device_serial is None
                or adb_health.state.value != "CONNECTED_READY"
            ):
                return
            serial = adb_health.device_serial
            provisioned_ver = await self._store.get_ba_companion_provisioned_version(serial)
            if (
                just_connected
                or provisioned_ver is None
                or provisioned_ver < _COMPANION_APK_VERSION_CODE
            ):
                was_cached = serial in self._adb_ba_adapter._companion_checked_serials
                ok_install = await self._adb_ba_adapter.ensure_companion_apk_installed(
                    serial,
                    self._companion_apk_path,
                    provisioned_version=provisioned_ver,
                )
                if (
                    ok_install
                    and not was_cached
                    and (provisioned_ver is None or provisioned_ver < _COMPANION_APK_VERSION_CODE)
                ):
                    await self._store.mark_ba_companion_provisioned_version(
                        serial, _COMPANION_APK_VERSION_CODE
                    )

            page = await self.list_recent_punches_page(
                gate_id=active_gate,
                limit=10,
                offset=0,
                entry_only=active_dir == "IN",
                punch_direction=active_dir,
                device_serials=active_serials,
                refresh_from_core=just_connected or self._core_recent_punches_gate != active_gate,
            )
            roster_items: list[dict[str, Any]] = []
            for p in page.items:
                label = (
                    f"{p.rank_or_title} {p.full_name}".strip() if p.rank_or_title else p.full_name
                )
                roster_items.append(
                    {
                        "employee_id": p.employee_id,
                        "employee_name": label,
                        "display_pass_code": p.display_pass_code,
                        "identity_id": str(p.identity_id) if p.identity_id else None,
                        "gate_id": p.gate_id,
                        "device_serial": p.device_serial,
                        "device_display_name": p.device_display_name,
                        "rank_or_title": p.rank_or_title,
                        "decision": p.decision.value,
                        "resulting_presence": (
                            p.resulting_presence.value if p.resulting_presence else None
                        ),
                        "tx_id": int(p.tx_id.int % 2_000_000_000) or 1,
                        "time_short": p.event_time.astimezone(_IST_TZ).strftime("%H:%M"),
                        "event_time": p.event_time.isoformat(),
                    }
                )

            top_tx_key = str(page.items[0].tx_id) if page.items else None
            popup_key = (serial, top_tx_key)
            current_sig = (active_gate, active_dir, tuple(sorted(active_serials)), active_grace)
            gate_changed = self._last_synced_gate_on_device != active_gate
            settings_changed = self._last_synced_ba_sig_on_device != current_sig
            punch_arrived = (
                self._last_popup_key is not None
                and top_tx_key is not None
                and self._last_popup_key != popup_key
            )

            await self._adb_ba_adapter.ensure_reverse_tunnel(serial)
            if (
                just_connected
                or gate_changed
                or settings_changed
                or punch_arrived
                or self._last_popup_key is None
            ):
                self._last_popup_key = popup_key
                self._last_synced_gate_on_device = active_gate
                self._last_synced_ba_sig_on_device = current_sig
                started_ok = await self._adb_ba_adapter.trigger_device_popup(
                    serial,
                    gate_id=active_gate,
                    workstation_code=self._settings.WORKSTATION_CODE,
                    auto_open=False,
                    roster_count=len(roster_items),
                    armed_session=self._armed_session,
                    refresh_over_http=True,
                    punch_direction=active_dir,
                    disconnect_grace_sec=active_grace,
                )
                if not started_ok:
                    # APK may have been manually removed from handheld; re-provision once cleanly.
                    self._adb_ba_adapter.invalidate_companion_check(serial)
                    installed = await self._adb_ba_adapter.ensure_companion_apk_installed(
                        serial,
                        self._companion_apk_path,
                        provisioned_version=None,
                    )
                    if installed:
                        await self._store.mark_ba_companion_provisioned_version(
                            serial, _COMPANION_APK_VERSION_CODE
                        )
                        await self._adb_ba_adapter.trigger_device_popup(
                            serial,
                            gate_id=active_gate,
                            workstation_code=self._settings.WORKSTATION_CODE,
                            auto_open=False,
                            roster_count=len(roster_items),
                            armed_session=self._armed_session,
                            refresh_over_http=True,
                            punch_direction=active_dir,
                            disconnect_grace_sec=active_grace,
                        )

            await self._adb_ba_adapter.sync_roster_to_device(
                serial,
                roster_items=roster_items,
                has_armed_session=self._armed_ba_active,
                armed_session=self._armed_session,
                gate_id=active_gate,
                punch_direction=active_dir,
                device_serials=active_serials,
                disconnect_grace_sec=active_grace,
                workstation_code=self._settings.WORKSTATION_CODE,
                has_more=page.has_more,
                total_count=page.total_count,
            )
            await self._adb_ba_adapter.sync_records_to_device(
                serial,
                records=await self._store.get_recent_ba_records(),
            )
            self._ensure_logcat_watcher(serial)

            if self._xls_activity_handler is not None:
                xls_stat = self._adb_ba_adapter.get_last_xls_stat(serial)
                if xls_stat is not None:
                    await self._xls_activity_handler(serial, xls_stat)

    def _stop_logcat_watcher(self) -> None:
        if self._logcat_task is not None:
            self._logcat_task.cancel()
            self._logcat_task = None
        self._logcat_serial = None

    def _ensure_logcat_watcher(self, serial: str) -> None:
        if self._live_logcat_handler is None or self._adb_ba_adapter is None:
            return
        from edge_agent.hardware.adb_ba_adapter import SubprocessAdbRunner

        if not isinstance(self._adb_ba_adapter._runner, SubprocessAdbRunner):
            return
        if self._logcat_task is not None and not self._logcat_task.done():
            if self._logcat_serial == serial:
                return
            self._logcat_task.cancel()
        self._logcat_serial = serial
        self._logcat_task = asyncio.create_task(self._watch_br_logcat(serial))

    async def _watch_br_logcat(self, serial: str) -> None:
        if self._adb_ba_adapter is None:
            return
        adb_bin = getattr(self._adb_ba_adapter._runner, "_resolve_executable", lambda: "adb")()
        proc: asyncio.subprocess.Process | None = None
        kv_blocks: dict[str, dict[str, str]] = {}

        try:
            proc = await asyncio.create_subprocess_exec(
                adb_bin,
                "-s",
                serial,
                "logcat",
                "-v",
                "brief",
                "-T",
                "1",
                "-s",
                "InvestigateMainActivity:D",
                "InvestigateActivity:D",
                "InvestigateResultActivity:D",
                "ActiveResultFragment:D",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            if proc.stdout is None:
                return
            while not self._stop_event.is_set():
                raw_line = await proc.stdout.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                kv_match = _LOGCAT_D_KV_RE.match(line)
                if kv_match:
                    tag, key_name, key_val = kv_match.groups()
                    if key_name == "NUMBER":
                        kv_blocks[tag] = {"NUMBER": key_val}
                    else:
                        kv_blocks.setdefault(tag, {})[key_name] = key_val
                    continue
                up_match = _LOGCAT_UPLOAD_RE.match(line)
                if up_match:
                    tag = up_match.group(1)
                    blk = kv_blocks.pop(tag, None)
                    if blk and "CHECKVALUE" in blk:
                        raw_txt = blk["CHECKVALUE"].strip()
                        lower_txt = raw_txt.lower()
                        if any(
                            tok in lower_txt
                            for tok in ("fail", "error", "retry", "insufficient", "abort")
                        ):
                            continue
                        scaled_val: float | None = None
                        if lower_txt in {"no alcohol", "negative", "pass", "无酒精"}:
                            scaled_val = 0.0
                        else:
                            with suppress(ValueError):
                                raw_val = float(raw_txt or "0")
                                unit_str = blk.get("CHECKVALUEUNIT", "mg/100mL")
                                scaled_val = _scale_sc806_unit_to_bac(raw_val, unit_str)
                        if scaled_val is not None:
                            mode_str = blk.get("CHECKMODE", "").strip() or (
                                "Passive" if "Investigate" in tag else "Auto"
                            )
                            if self._live_logcat_handler is not None:
                                with suppress(Exception):
                                    await self._live_logcat_handler(serial, scaled_val, mode_str)
                    continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _logger.debug("sc806_logcat_watcher_stopped", serial=serial, error=str(exc))
        finally:
            if proc is not None and proc.returncode is None:
                with suppress(Exception):
                    proc.kill()
                    await proc.wait()

    async def poll_adb_ba_status_and_sync(self) -> AdbBreathalyzerStatusResponse | None:
        """Probe ADB BA connectivity rapidly and push gate roster when ready."""
        if self._adb_ba_adapter is None or not self._adb_ba_adapter.enabled:
            return None
        adb_health = await self._adb_ba_adapter.probe_device_health()
        await self._sync_ba_usb_roster(adb_health)
        return adb_health

    @property
    def active_software_version(self) -> str:
        """Return currently active verified workstation software version."""
        return self._active_software_version

    def _load_persisted_software_version(self) -> str:
        marker = Path(self._settings.EDGE_RELEASE_STAGING_DIR) / "current_release.json"
        if marker.is_file():
            with suppress(Exception):
                payload = json.loads(marker.read_text(encoding="utf-8"))
                version = str(payload.get("version") or "").strip()
                if version:
                    return version
        return self._settings.SOFTWARE_VERSION

    @property
    def http_client(self) -> httpx.AsyncClient | None:
        """Return currently configured upstream HTTP transport client."""
        return self._http_client

    def set_http_client(self, client: httpx.AsyncClient | None) -> None:
        """Replace the HTTP transport client (used to simulate LAN cuts/restorations)."""
        self._http_client = client

    def _auth_headers(self) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self._settings.EDGE_NODE_TOKEN}"}
        if self._local_mac:
            headers["X-Workstation-MAC"] = self._local_mac
        return headers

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

    async def _sync_lan_software_release(self, client: httpx.AsyncClient) -> str | None:
        """Poll ML110 for signed .afspkg upgrades, verify Ed25519 locally, and stage."""
        resp = await client.get(
            "/api/v1/system-updates/edge/target-release",
            headers=self._auth_headers(),
            params={"current_version": self._active_software_version},
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        target = EdgeTargetReleaseResponse.model_validate(resp.json())
        if not target.update_available or not target.download_path:
            return None

        dl_resp = await client.get(target.download_path, headers=self._auth_headers())
        dl_resp.raise_for_status()
        package_bytes = dl_resp.content
        if (
            target.package_sha256 is not None
            and hashlib.sha256(package_bytes).hexdigest() != target.package_sha256
        ):
            _logger.warning("edge_release_sha256_mismatch", target_version=target.target_version)
            return None

        verifier = Ed25519ReleaseVerifier.from_configured_key(
            self._settings.RELEASE_ED25519_PUBKEY_B64
        )
        try:
            verified = verifier.verify_afspkg_bytes(package_bytes)
        except ReleaseCryptoError as exc:
            _logger.warning("edge_release_ed25519_rejected", error=str(exc))
            return None

        if compare_semver(verified.manifest.version, self._active_software_version) <= 0:
            return None

        staging_dir = Path(self._settings.EDGE_RELEASE_STAGING_DIR)
        version_dir = staging_dir / verified.manifest.version
        extract_dir = version_dir / "extracted"

        def _stage_atomic() -> None:
            version_dir.mkdir(parents=True, exist_ok=True)
            bundle_tmp = version_dir / "bundle.afspkg.tmp"
            bundle_dst = version_dir / f"afs-sulur-{verified.manifest.version}.afspkg"
            bundle_tmp.write_bytes(package_bytes)
            os.replace(bundle_tmp, bundle_dst)

            if extract_dir.exists():
                shutil.rmtree(extract_dir)
            safe_extract_payload_tar(verified.payload_tar_bytes, extract_dir)

            marker_tmp = staging_dir / "current_release.json.tmp"
            marker_dst = staging_dir / "current_release.json"
            marker_tmp.write_text(
                json.dumps(
                    {
                        "version": verified.manifest.version,
                        "package_sha256": verified.package_sha256,
                        "activated_at": datetime.now(UTC).isoformat(),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(marker_tmp, marker_dst)

        await asyncio.to_thread(_stage_atomic)
        self._active_software_version = verified.manifest.version
        return verified.manifest.version

    async def _post_heartbeat(
        self,
        client: httpx.AsyncClient,
        *,
        watermark: datetime | None,
        pending_count: int,
        last_mirrored_backup_id: UUID | None,
        last_mirrored_at: datetime | None,
        adb_health: AdbBreathalyzerStatusResponse | None = None,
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
            software_version=self._active_software_version,
            adb_ba_enabled=(
                adb_health.enabled if adb_health is not None else self._settings.ENABLE_LOCAL_ADB_BA
            ),
            adb_ba_state=adb_health.state if adb_health is not None else None,
            adb_ba_serial=adb_health.device_serial if adb_health is not None else None,
            adb_ba_model=adb_health.device_model if adb_health is not None else None,
            adb_ba_battery_level=adb_health.battery_level if adb_health is not None else None,
            adb_ba_usb_powered=adb_health.usb_powered if adb_health is not None else None,
            adb_ba_detail=adb_health.detail if adb_health is not None else None,
            qr_reader_enabled=self._settings.ENABLE_LOCAL_QR_READER,
            anpr_enabled=self._settings.ENABLE_LOCAL_ANPR,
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
            adb_health = (
                await self._adb_ba_adapter.probe_device_health()
                if self._adb_ba_adapter is not None
                else None
            )

            owns_client = client is None and self._http_client is None
            active_client = client or self._http_client
            if active_client is None:
                active_client = httpx.AsyncClient(
                    base_url=self._active_core_url(),
                    timeout=self._settings.HTTP_TIMEOUT_SEC,
                )

            try:
                flushed = await self._flush_outbox_first(active_client)
                pages, id_count, veh_count, next_watermark = await self._pull_paginated_delta(
                    active_client,
                    initial_watermark=prev_state.last_synced_watermark,
                )
                await self._pull_recent_punches(active_client)
                await self._sync_ba_usb_roster(adb_health)
                mirrored_id, mirrored_at, mirror_updated = await self._sync_hdd_backup_mirror(
                    active_client,
                    prev_mirrored_id=prev_state.last_mirrored_backup_id,
                    prev_mirrored_at=prev_state.last_mirrored_at,
                )
                upgraded_version = await self._sync_lan_software_release(active_client)
                pending_after = await self._store.count_pending_outbox()
                await self._post_heartbeat(
                    active_client,
                    watermark=next_watermark,
                    pending_count=pending_after,
                    last_mirrored_backup_id=mirrored_id,
                    last_mirrored_at=mirrored_at,
                    adb_health=adb_health,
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
                    upgraded_to_version=upgraded_version,
                    error_detail=None,
                )
            except (httpx.RequestError, httpx.HTTPStatusError) as exc:
                await self._sync_ba_usb_roster(adb_health)
                if (
                    isinstance(exc, httpx.RequestError)
                    and owns_client
                    and self._core_resolver is not None
                    and self._settings.AUTO_DISCOVER_CORE_SERVER
                    and self._settings.APP_ENV != "test"
                ):
                    with suppress(Exception):
                        await self._core_resolver.discover_and_update()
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

    async def _adb_watch_loop(self) -> None:
        while not self._stop_event.is_set():
            with suppress(Exception):
                await self.poll_adb_ba_status_and_sync()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=1.5)
            except TimeoutError:
                continue

    def start_background_loop(self) -> None:
        """Start periodic background sync loop for unattended cold-boot catch-up."""
        if self._bg_task is None or self._bg_task.done():
            self._stop_event.clear()
            self._bg_task = asyncio.create_task(self._background_loop())
        if (
            self._adb_ba_adapter is not None
            and self._adb_ba_adapter.enabled
            and (self._adb_watch_task is None or self._adb_watch_task.done())
        ):
            self._stop_event.clear()
            self._adb_watch_task = asyncio.create_task(self._adb_watch_loop())

    async def stop_background_loop(self) -> None:
        """Gracefully stop periodic background sync loop without orphan tasks."""
        self._stop_event.set()
        self._stop_logcat_watcher()
        for task_attr in ("_bg_task", "_adb_watch_task"):
            task = getattr(self, task_attr)
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                setattr(self, task_attr, None)
