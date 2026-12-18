"""Multi-camera supervised capture workers, fair round-robin scheduler, and hot-reload manager."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

import cv2
import numpy as np

from anpr_core.camera_store import CameraStore
from anpr_core.display_server import LiveFrameHub
from anpr_core.sources import (
    CameraSourceSpec,
    CameraStatus,
    CameraTelemetry,
    build_authenticated_url,
    classify_stream_error,
    is_corrupt_or_flat_frame,
    redact_url,
)

LOGGER = logging.getLogger(__name__)


class CameraWorker:
    """Isolated, supervised capture thread for a single camera."""

    def __init__(
        self,
        spec: CameraSourceSpec,
        *,
        capture_factory: Callable[[CameraSourceSpec], Any] | None = None,
    ) -> None:
        self.spec = spec
        self._capture_factory = capture_factory
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._latest_frame: np.ndarray | None = None
        self._latest_seq: int = 0
        self.frame_hub = LiveFrameHub()
        self._start_mono = time.monotonic()
        self.telemetry = CameraTelemetry(
            camera_id=spec.id,
            status=CameraStatus.CONNECTING if spec.enabled else CameraStatus.DISABLED,
        )

    def start(self) -> None:
        """Start capture thread if camera is enabled."""
        if not self.spec.enabled:
            self.telemetry.status = CameraStatus.DISABLED
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._start_mono = time.monotonic()
        self._thread = threading.Thread(
            target=self._run,
            name=f"cam-worker-{self.spec.id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_sec: float = 3.0) -> None:
        """Stop this camera worker cleanly without affecting sibling cameras."""
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_sec)
        self.frame_hub.clear()

    def get_latest_frame(self) -> tuple[int, np.ndarray | None]:
        """Return (seq, frame_copy) without blocking."""
        with self._lock:
            if self._latest_frame is None:
                return self._latest_seq, None
            return self._latest_seq, self._latest_frame.copy()

    def status_dict(self) -> dict[str, Any]:
        """Return JSON-serializable telemetry dict."""
        d = asdict(self.telemetry)
        d["status"] = self.telemetry.status.value
        if self.telemetry.status == CameraStatus.ONLINE:
            d["uptime_sec"] = round(time.monotonic() - self._start_mono, 1)
        return d

    def _open_capture(self) -> Any:
        if self._capture_factory is not None:
            return self._capture_factory(self.spec)
        if self.spec.source_type == "usb" and self.spec.main_url.isdigit():
            return cv2.VideoCapture(int(self.spec.main_url))
        if self.spec.source_type == "file":
            return cv2.VideoCapture(self.spec.main_url)
        auth_url = build_authenticated_url(self.spec.main_url, self.spec.username, self.spec.password)
        return cv2.VideoCapture(auth_url)

    def _run(self) -> None:
        backoff = 1.0
        min_interval = 1.0 / max(1.0, self.spec.fps_cap)
        while not self._stop.is_set():
            cap = None
            try:
                self.telemetry.status = CameraStatus.CONNECTING
                t0 = time.monotonic()
                cap = self._open_capture()
                if cap is None or not cap.isOpened():
                    raise RuntimeError(f"Failed to open {redact_url(self.spec.main_url)}")
                backoff = 1.0
                frame_count = 0
                fps_t0 = time.monotonic()
                while not self._stop.is_set():
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        raise RuntimeError("Stream read EOF/timeout")
                    if is_corrupt_or_flat_frame(frame):
                        self.telemetry.status = CameraStatus.DEGRADED
                        continue
                    now = time.monotonic()
                    frame_count += 1
                    h, w = frame.shape[:2]
                    self.telemetry.status = CameraStatus.ONLINE
                    self.telemetry.resolution = f"{w}x{h}"
                    self.telemetry.codec = self.spec.expected_codec
                    if frame_count == 1:
                        self.telemetry.latency_ms = round((now - t0) * 1000.0, 1)
                    self.telemetry.last_frame_utc = datetime.now(timezone.utc).isoformat()
                    if now - fps_t0 >= 1.0:
                        self.telemetry.fps = round(frame_count / (now - fps_t0), 1)
                        frame_count = 0
                        fps_t0 = now
                    with self._lock:
                        self._latest_frame = frame
                        self._latest_seq += 1
                    self.frame_hub.publish_frame(frame)
                    if self._stop.wait(timeout=min_interval):
                        break
            except Exception as exc:
                if self._stop.is_set():
                    break
                st, hint = classify_stream_error(str(exc))
                self.telemetry.status = st
                self.telemetry.last_error = redact_url(str(exc))
                self.telemetry.fix_hint = hint
                self.telemetry.reconnect_count += 1
                jitter = random.uniform(0.0, 0.3 * backoff)
                LOGGER.warning(
                    "Camera %s error (%s); reconnecting in %.1fs",
                    self.spec.id,
                    self.telemetry.last_error,
                    backoff + jitter,
                )
                self._stop.wait(timeout=backoff + jitter)
                backoff = min(backoff * 2.0, 30.0)
            finally:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass


class CameraManager:
    """Supervises N isolated CameraWorkers with hot add/remove/enable and fair round-robin scheduling."""

    def __init__(
        self,
        store: CameraStore,
        *,
        capture_factory: Callable[[CameraSourceSpec], Any] | None = None,
        recommended_max_cameras: int = 4,
    ) -> None:
        self.store = store
        self._capture_factory = capture_factory
        self._recommended_max = recommended_max_cameras
        self._lock = threading.Lock()
        self._workers: dict[str, CameraWorker] = {}
        self._rr_idx = 0
        self._last_seen_seq: dict[str, int] = {}

    def sync_all(self) -> None:
        """Reconcile running workers with SQLite cameras table without restarting unchanged cameras."""
        cams = self.store.list_cameras()
        desired_ids = {c["id"] for c in cams}
        with self._lock:
            for stale_id in list(self._workers):
                if stale_id not in desired_ids:
                    self._workers.pop(stale_id).stop()
        for c in cams:
            self.reload_camera(c["id"])

    def reload_camera(self, camera_id: str) -> None:
        """Hot-add, update, enable, or disable a single camera without touching others."""
        spec = self.store.get_source_spec(camera_id)
        with self._lock:
            old = self._workers.pop(camera_id, None)
        if old is not None:
            old.stop()
        if spec is not None and spec.enabled:
            worker = CameraWorker(spec, capture_factory=self._capture_factory)
            with self._lock:
                self._workers[camera_id] = worker
            worker.start()

    def remove_camera(self, camera_id: str) -> None:
        """Stop and remove a single camera worker."""
        with self._lock:
            old = self._workers.pop(camera_id, None)
        if old is not None:
            old.stop()

    def next_fair_frame(self) -> tuple[str, np.ndarray] | None:
        """Fair round-robin pick of the next unseen frame across all active cameras."""
        with self._lock:
            ids = sorted(self._workers.keys())
            if not ids:
                return None
            for offset in range(len(ids)):
                idx = (self._rr_idx + offset) % len(ids)
                cid = ids[idx]
                worker = self._workers[cid]
                seq, frame = worker.get_latest_frame()
                if frame is not None and seq > self._last_seen_seq.get(cid, 0):
                    self._last_seen_seq[cid] = seq
                    self._rr_idx = (idx + 1) % len(ids)
                    return cid, frame
        return None

    def get_worker(self, camera_id: str) -> CameraWorker | None:
        """Return active worker for a camera_id."""
        with self._lock:
            return self._workers.get(camera_id)

    def status_for(self, camera_id: str) -> dict[str, Any]:
        """Return live telemetry for one camera."""
        w = self.get_worker(camera_id)
        if w is not None:
            return w.status_dict()
        rec = self.store.get_camera(camera_id)
        st = CameraStatus.DISABLED.value if (rec and not rec["enabled"]) else CameraStatus.OFFLINE.value
        return {"camera_id": camera_id, "status": st}

    def health_summary(self) -> dict[str, Any]:
        """Return aggregate multi-camera health and capacity warning for /health."""
        cams = self.store.list_cameras()
        statuses = {c["id"]: self.status_for(c["id"]) for c in cams}
        enabled_count = sum(1 for c in cams if c["enabled"])
        return {
            "total_cameras": len(cams),
            "enabled_cameras": enabled_count,
            "capacity_warning": enabled_count > self._recommended_max,
            "recommended_max_cameras": self._recommended_max,
            "cameras": statuses,
        }

    def stop_all(self) -> None:
        """Stop all active camera workers."""
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for w in workers:
            w.stop()
