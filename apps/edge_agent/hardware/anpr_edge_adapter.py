"""Main/Tech Gate local ANPR ingestion, intra-lane dedup & upstream ML110 bridge."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime

from edge_agent.hardware.qr_reader_adapter import EdgeHardwareDisabledError
from edge_agent.island_evaluator import IslandEvaluator
from edge_agent.upstream_bridge import UpstreamBridge
from shared_contracts.schemas import (
    AnprGateDecisionResponse,
    AnprScanEventRequest,
    EdgeAnprCameraHealth,
    EdgeAnprIngestResponse,
)

_PLATE_DEDUP_STRIP_RE = re.compile(r"[^A-Z0-9\u2191]")


class EdgeAnprAdapter:
    """Workstation-local ANPR camera pipeline adapter for WKS-G2-MAIN & WKS-G5-TECH."""

    def __init__(
        self,
        *,
        enabled: bool,
        camera_ids: Sequence[str],
        dedup_window_sec: float = 3.0,
        evaluator: IslandEvaluator,
        upstream_bridge: UpstreamBridge,
    ) -> None:
        self._enabled = enabled
        self._dedup_window_sec = dedup_window_sec
        self._evaluator = evaluator
        self._upstream_bridge = upstream_bridge
        self._cameras: dict[str, EdgeAnprCameraHealth] = {
            cam.strip(): EdgeAnprCameraHealth(camera_id=cam.strip(), status="IDLE")
            for cam in camera_ids
            if cam.strip()
        }
        self._recent_plate_cache: dict[
            tuple[str, str, str], tuple[datetime, AnprGateDecisionResponse]
        ] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def get_camera_health(self) -> list[EdgeAnprCameraHealth]:
        """Return health snapshots for configured gate ANPR camera streams."""
        return list(self._cameras.values())

    def _record_camera_heartbeat(self, camera_id: str | None, seen_at: datetime) -> None:
        if not camera_id or not camera_id.strip():
            return
        cam_key = camera_id.strip()
        prev = self._cameras.get(cam_key)
        prev_count = prev.events_seen if prev is not None else 0
        self._cameras[cam_key] = EdgeAnprCameraHealth(
            camera_id=cam_key,
            status="ONLINE",
            last_seen_at=seen_at,
            events_seen=prev_count + 1,
        )

    def _prune_stale_dedup(self, now_utc: datetime) -> None:
        max_age = max(12.0, self._dedup_window_sec * 4.0)
        stale_keys = [
            key
            for key, (ts, _) in self._recent_plate_cache.items()
            if (now_utc - ts).total_seconds() > max_age
        ]
        for key in stale_keys:
            self._recent_plate_cache.pop(key, None)

    async def ingest_scan(self, payload: AnprScanEventRequest) -> EdgeAnprIngestResponse:
        """Evaluate plate locally (<15ms), collapse <3s bursts, and forward upstream."""
        if not self._enabled:
            raise EdgeHardwareDisabledError(
                "Local Edge ANPR engine is disabled on this workstation"
            )

        now_utc = payload.scanned_at.astimezone(UTC) if payload.scanned_at else datetime.now(UTC)
        self._record_camera_heartbeat(payload.camera_id, now_utc)
        self._prune_stale_dedup(now_utc)

        plate_key = _PLATE_DEDUP_STRIP_RE.sub("", payload.raw_plate_text.upper())
        dedup_key = (payload.gate_id, (payload.camera_id or "").strip(), plate_key)
        cached = self._recent_plate_cache.get(dedup_key)
        if cached is not None and self._dedup_window_sec > 0.0:
            prev_ts, prev_decision = cached
            if 0.0 <= (now_utc - prev_ts).total_seconds() < self._dedup_window_sec:
                mode = await self._upstream_bridge.current_operating_mode()
                return EdgeAnprIngestResponse(
                    decision=prev_decision,
                    deduplicated=True,
                    upstream_synced=False,
                    outbox_queued=False,
                    operating_mode=mode,
                )

        decision, outbox_item = await self._evaluator.process_anpr_scan_with_outbox(payload=payload)
        self._recent_plate_cache[dedup_key] = (now_utc, decision)
        if outbox_item is None:
            mode = await self._upstream_bridge.current_operating_mode()
            return EdgeAnprIngestResponse(
                decision=decision,
                deduplicated=False,
                upstream_synced=False,
                outbox_queued=False,
                operating_mode=mode,
            )
        dispatch = await self._upstream_bridge.dispatch_event(outbox_item, already_enqueued=True)
        return EdgeAnprIngestResponse(
            decision=decision,
            deduplicated=False,
            upstream_synced=dispatch.upstream_synced,
            outbox_queued=dispatch.outbox_queued,
            operating_mode=dispatch.operating_mode,
        )
