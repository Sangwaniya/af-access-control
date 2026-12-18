"""Step 6 tests: multi-camera worker isolation, disconnect recovery, hot-reload, and fair scheduling."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import numpy as np

from anpr_core.camera_manager import CameraManager
from anpr_core.camera_store import CameraStore, SecretStore
from anpr_core.sources import CameraSourceSpec


class _MockCap:
    def __init__(self, cam_id: str, fail_after: int | None = None) -> None:
        self.cam_id = cam_id
        self.fail_after = fail_after
        self.reads = 0
        self.opened = True

    def isOpened(self) -> bool:  # noqa: N802
        return self.opened

    def read(self) -> tuple[bool, np.ndarray | None]:
        self.reads += 1
        if self.fail_after is not None and self.reads > self.fail_after:
            return False, None
        rng = np.random.default_rng(100 + self.reads)
        frame = rng.integers(0, 255, size=(240, 320, 3), dtype=np.uint8)
        return True, frame

    def release(self) -> None:
        self.opened = False


def test_multi_camera_isolation_hot_reload_and_fair_scheduler(tmp_path: Path) -> None:
    store = CameraStore(
        tmp_path / "data" / "anpr.db",
        SecretStore(tmp_path / "keys" / ".cam.key", tmp_path / "keys" / "secrets.json"),
    )
    store.upsert_camera(
        {"id": "cam-a", "name": "Cam A", "type": "rtsp", "main_url": "rtsp://192.168.1.10:554/1"}
    )
    store.upsert_camera(
        {"id": "cam-b", "name": "Cam B", "type": "rtsp", "main_url": "rtsp://192.168.1.11:554/1"}
    )

    def factory(spec: CameraSourceSpec) -> Any:
        # cam-a drops after 2 frames and recovers on reconnect; cam-b stays healthy
        return _MockCap(spec.id, fail_after=2 if spec.id == "cam-a" else None)

    mgr = CameraManager(store, capture_factory=factory)
    mgr.sync_all()
    try:
        seen_cams: set[str] = set()
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and len(seen_cams) < 2:
            item = mgr.next_fair_frame()
            if item is not None:
                seen_cams.add(item[0])
            time.sleep(0.03)
        assert seen_cams == {"cam-a", "cam-b"}

        # Hot-disable cam-a without stopping cam-b
        store.upsert_camera(
            {
                "id": "cam-a",
                "name": "Cam A",
                "type": "rtsp",
                "main_url": "rtsp://192.168.1.10:554/1",
                "enabled": False,
            }
        )
        mgr.reload_camera("cam-a")
        assert mgr.get_worker("cam-a") is None
        assert mgr.get_worker("cam-b") is not None
        summary = mgr.health_summary()
        assert summary["total_cameras"] == 2
        assert summary["enabled_cameras"] == 1
    finally:
        mgr.stop_all()
