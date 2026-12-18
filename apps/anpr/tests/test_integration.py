"""Integration tests: RTSP reconnects, resolution changes, shutdown flush, watchdog, soak, and eval."""

from __future__ import annotations

import json
import sqlite3
import time
import tracemalloc
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np
from fast_alpr.base import DetectionResult, OcrResult
from open_image_models.detection.core.base import BoundingBox

from anpr_core.capture import CaptureThread, LatestFrameBuffer, VideoCaptureLike
from anpr_core.config import AnprConfig, CameraConfig
from anpr_core.models import AlprEngine
from anpr_core.runner import evaluate_predictions, levenshtein_ops
from anpr_core.supervisor import PipelineSupervisor
from tests.conftest import make_sharp_plate_crop


class MockDetector:
    """Deterministic fake detector returning fixed plate bounding box."""

    def __init__(self, bbox: tuple[int, int, int, int] = (200, 200, 440, 264)) -> None:
        self._bbox = bbox

    def predict(self, frame: np.ndarray) -> list[DetectionResult]:
        h, w = frame.shape[:2]
        x1 = min(self._bbox[0], w - 50)
        y1 = min(self._bbox[1], h - 30)
        x2 = min(self._bbox[2], w - 2)
        y2 = min(self._bbox[3], h - 2)
        if x2 <= x1 or y2 <= y1:
            return []
        return [DetectionResult(label="License Plate", confidence=0.92, bounding_box=BoundingBox(x1, y1, x2, y2))]


class MockOcr:
    """Deterministic fake OCR returning configurable plate text and confidences."""

    def __init__(self, text: str = "MH12AB1234", conf: float = 0.93) -> None:
        self._text = text
        self._conf = conf

    def predict(self, cropped_plate: np.ndarray) -> OcrResult | None:
        del cropped_plate
        return OcrResult(text=self._text, confidence=[self._conf] * len(self._text))


def _make_scene(width: int = 800, height: int = 600, plate_text: str = "MH12AB1234") -> np.ndarray:
    frame = np.full((height, width, 3), 70, dtype=np.uint8)
    crop = make_sharp_plate_crop(plate_text, width=240, height=64)
    y1 = min(200, height - 64)
    x1 = min(200, width - 240)
    frame[y1 : y1 + 64, x1 : x1 + 240] = crop
    return frame


class ScriptedCapture(VideoCaptureLike):
    """Scripted mock VideoCapture supporting opens, failures, corrupt frames, and resolution shifts."""

    def __init__(self, items: list[tuple[bool, np.ndarray | None]], opened: bool = True) -> None:
        self._items = list(items)
        self._opened = opened
        self.released = False

    def isOpened(self) -> bool:  # noqa: N802
        return self._opened

    def read(self) -> tuple[bool, np.ndarray | None]:
        if not self._items:
            return False, None
        return self._items.pop(0)

    def release(self) -> None:
        self.released = True
        self._opened = False

    def set(self, prop_id: int, value: float) -> bool:
        del prop_id, value
        return True

    def get(self, prop_id: int) -> float:
        del prop_id
        return 25.0


def test_rtsp_drop_recovery_corrupt_frames_and_resolution_change() -> None:
    import threading

    scene_small = _make_scene(640, 480)
    scene_large = _make_scene(1280, 720)
    # First open fails; second opens, gives corrupt frame then small frame then drops (6 fails);
    # third opens and gives large frame (resolution change).
    scripts = [
        ScriptedCapture([], opened=False),
        ScriptedCapture(
            [
                (True, np.empty((0, 0, 3), dtype=np.uint8)),  # corrupt
                (True, scene_small),
                *[(False, None)] * 6,  # triggers reconnect
            ],
            opened=True,
        ),
        ScriptedCapture([(True, scene_large)], opened=True),
    ]

    def factory(_src: str | int, _cfg: CameraConfig) -> VideoCaptureLike:
        if scripts:
            return scripts.pop(0)
        return ScriptedCapture([(True, scene_large)], opened=True)

    cfg = CameraConfig(
        source="rtsp://user:secret@192.0.2.5/stream1",
        reconnect_initial_delay_sec=0.1,
        reconnect_max_delay_sec=0.5,
        stall_timeout_sec=1.0,
        frozen_timeout_sec=0.0,
    )
    buf = LatestFrameBuffer()
    stop_event = threading.Event()
    cap_thread = CaptureThread(cfg, buf, stop_event, capture_factory=factory)
    cap_thread.start()

    seen_res_change = False
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        item = buf.get(timeout_sec=0.2)
        if item is not None and item.resolution_changed:
            seen_res_change = True
            break

    stop_event.set()
    cap_thread.join(timeout=2.0)

    metrics = cap_thread.snapshot_metrics()
    assert seen_res_change is True
    assert metrics.reconnects >= 2
    assert metrics.corrupt_frames >= 1
    assert metrics.resolution_changes >= 1


def test_end_to_end_pipeline_schema_health_and_graceful_shutdown(tmp_anpr_config: AnprConfig) -> None:
    cfg = tmp_anpr_config.model_copy(
        update={
            "camera": tmp_anpr_config.camera.model_copy(
                update={"source": "rtsp://127.0.0.1:8554/mock", "frozen_timeout_sec": 0.0}
            ),
            "supervisor": tmp_anpr_config.supervisor.model_copy(
                update={"http_health_enabled": True, "http_health_port": 0}
            ),
            "voter": tmp_anpr_config.voter.model_copy(
                update={"min_votes": 3, "cooldown_seconds": 60.0}
            ),
        }
    )

    scene = _make_scene(800, 600, "MH12AB1234")

    class ContinuousCapture(VideoCaptureLike):
        def isOpened(self) -> bool:  # noqa: N802
            return True

        def read(self) -> tuple[bool, np.ndarray | None]:
            time.sleep(0.015)
            return True, scene.copy()

        def release(self) -> None:
            pass

        def set(self, prop_id: int, value: float) -> bool:
            del prop_id, value
            return True

        def get(self, prop_id: int) -> float:
            del prop_id
            return 30.0

    engine = AlprEngine(
        detector=MockDetector(),
        ocr=MockOcr("MH12AB1234", 0.94),
        detector_version="yolo-v9-t-384-license-plate-end2end",
        ocr_version="cct-s-v2-global-model",
        providers=["CPUExecutionProvider"],
    )
    sup = PipelineSupervisor(cfg, engine, capture_factory=lambda _s, _c: ContinuousCapture())
    sup.start()

    try:
        # Query /health HTTP endpoint directly (bypassing any HTTP_PROXY env var).
        assert sup._health_server is not None
        url = f"http://127.0.0.1:{sup._health_server.port}/health"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=2.0) as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))
            assert body["status"] in ("healthy", "degraded")

        # Wait until at least one event is flushed to JSONL.
        jsonl_path = cfg.resolved_jsonl_path()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if jsonl_path.exists() and jsonl_path.stat().st_size > 0:
                break
            sup.step_watchdog()
            time.sleep(0.05)
    finally:
        sup.shutdown()

    # Validate emitted JSONL schema & single deduplicated event (cooldown suppresses repeats).
    lines = cfg.resolved_jsonl_path().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    evt: dict[str, Any] = json.loads(lines[0])
    required_keys = {
        "event_id",
        "ts_utc",
        "camera_id",
        "plate",
        "raw_text",
        "confidence",
        "char_confidences",
        "valid_format",
        "plate_type",
        "track_id",
        "frames_used",
        "bbox",
        "crop_path",
        "snapshot_path",
        "model_versions",
    }
    assert required_keys.issubset(evt.keys())
    assert evt["plate"] == "MH12AB1234"
    assert evt["valid_format"] is True
    assert evt["plate_type"] == "standard"
    assert evt["crop_path"] is not None and Path(evt["crop_path"]).is_file()
    assert evt["snapshot_path"] is not None and Path(evt["snapshot_path"]).is_file()

    # Verify SQLite also recorded the event.
    with sqlite3.connect(str(cfg.resolved_sqlite_path())) as conn:
        count = conn.execute("SELECT COUNT(*) FROM plate_events WHERE plate = 'MH12AB1234'").fetchone()[0]
        assert count == 1

    # Health file reflects stopped state cleanly.
    health_data = json.loads(cfg.resolved_health_file().read_text(encoding="utf-8"))
    assert health_data["status"] == "stopped"


def test_watchdog_restarts_dead_inference_thread_and_soak_bounded_memory(tmp_anpr_config: AnprConfig) -> None:
    cfg = tmp_anpr_config.model_copy(
        update={
            "camera": tmp_anpr_config.camera.model_copy(update={"source": "rtsp://127.0.0.1/soak"}),
            "storage": tmp_anpr_config.storage.model_copy(update={"save_crops": False, "save_snapshots": False}),
            "voter": tmp_anpr_config.voter.model_copy(update={"cooldown_seconds": 0.1}),
        }
    )
    scene = _make_scene(640, 480, "KA01AB1234")

    class FastCapture(VideoCaptureLike):
        def isOpened(self) -> bool:  # noqa: N802
            return True

        def read(self) -> tuple[bool, np.ndarray | None]:
            time.sleep(0.005)
            return True, scene

        def release(self) -> None:
            pass

        def set(self, prop_id: int, value: float) -> bool:
            del prop_id, value
            return True

        def get(self, prop_id: int) -> float:
            del prop_id
            return 60.0

    engine = AlprEngine(
        detector=MockDetector((200, 200, 440, 264)),
        ocr=MockOcr("KA01AB1234", 0.91),
        detector_version="mock-det",
        ocr_version="mock-ocr",
        providers=["CPUExecutionProvider"],
    )
    sup = PipelineSupervisor(cfg, engine, capture_factory=lambda _s, _c: FastCapture())
    sup.start()

    tracemalloc.start()
    try:
        # Force inference worker exit and confirm watchdog restarts it.
        assert sup._inference is not None
        old_inf = sup._inference
        old_inf.eof_completed.clear()
        sup.stop_event.set()
        old_inf.join(timeout=2.0)
        sup.stop_event.clear()
        sup.step_watchdog()
        assert sup._inference is not old_inf
        assert sup._inference.is_alive()

        # Short soak test: verify memory stays tightly bounded.
        snap_before = tracemalloc.take_snapshot()
        end = time.monotonic() + 1.0
        while time.monotonic() < end:
            sup.step_watchdog()
            time.sleep(0.02)
        snap_after = tracemalloc.take_snapshot()
        diff_stats = snap_after.compare_to(snap_before, "lineno")
        total_growth_bytes = sum(max(0, stat.size_diff) for stat in diff_stats)
        assert total_growth_bytes < 15 * 1024 * 1024
    finally:
        tracemalloc.stop()
        sup.shutdown()


def test_eval_levenshtein_cer_and_confusion_matrix() -> None:
    dist, ops = levenshtein_ops("MH12AB1234", "MHI2A81234")
    assert dist == 2
    assert ("1", "I") in ops
    assert ("B", "8") in ops

    metrics = evaluate_predictions(
        [
            ("MH12AB1234", "MH12AB1234", True),
            ("KA01AB1234", "KA01A81234", True),
        ]
    )
    assert metrics.total == 2
    assert metrics.exact_matches == 1
    assert metrics.exact_accuracy == 0.5
    assert metrics.total_edits == 1
    assert metrics.confusions[("B", "8")] == 1
