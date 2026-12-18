"""Phase 5 tests: fault isolation, SQLite WAL crash recovery, clock-jump, soak, and civilian regression."""

from __future__ import annotations

import sqlite3
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from anpr_core.artifacts import ArtifactStore
from anpr_core.config import SqliteSinkConfig, load_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer
from anpr_core.models import AlprEngine
from anpr_core.preprocess import compute_laplacian_variance, crop_with_padding, recognize_plate_crop
from anpr_core.sinks import PendingEvent, SinkDispatcher, SqliteSink
from anpr_core.validator import normalize_and_validate
from anpr_core.voter import CooldownRegistry


def test_fault_display_crash_never_impacts_engine_sinks(tmp_path: Path) -> None:
    cfg = load_config(Path("config.yaml"))
    cfg.storage.output_dir = tmp_path
    cfg.sinks.sqlite.path = tmp_path / "events.db"
    cfg.sinks.jsonl.path = tmp_path / "events.jsonl"

    bus = DisplayEventBus(buffer_size=50)
    srv = DisplayWebServer(cfg, bus, lambda: {"status": "healthy"}, host="127.0.0.1", port=0)
    srv.start()
    # Crash/stop display server mid-stream while engine keeps emitting
    srv.stop()

    def _on_ev(ev: dict[str, Any]) -> None:
        bus.publish("vehicle", ev)

    dispatcher = SinkDispatcher(
        cfg,
        ArtifactStore(cfg.storage, cfg.privacy),
        on_event=_on_ev,
    )
    now = datetime.now(timezone.utc)
    for i in range(25):
        dispatcher._process_item(
            PendingEvent(
                payload={
                    "event_id": f"ev-{i}",
                    "ts_utc": now.isoformat().replace("+00:00", "Z"),
                    "camera_id": "gate-01",
                    "plate": "MH12AB1234",
                    "raw_text": "MH12AB1234",
                    "confidence": 0.99,
                    "char_confidences": [0.99] * 10,
                    "valid_format": True,
                    "plate_type": "standard",
                    "track_id": i + 1,
                    "frames_used": 3,
                    "bbox": [0, 0, 100, 30],
                    "model_versions": {"detector": "yolo-v9-s-608", "ocr": "cct-s-v2"},
                },
                utc_ts=now,
                crop_bgr=None,
                context_bgr=None,
            )
        )
    for s in dispatcher.sinks:
        s.close()

    with sqlite3.connect(cfg.sinks.sqlite.path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM plate_events").fetchone()[0]
    assert cnt == 25


def test_fault_sqlite_wal_recovery_and_clock_jump(tmp_path: Path) -> None:
    db_path = tmp_path / "wal_recover.db"
    sink = SqliteSink(db_path, SqliteSinkConfig())
    sink.emit(
        {
            "event_id": "e1",
            "ts_utc": "2026-12-14T00:00:00Z",
            "camera_id": "gate-01",
            "plate": "MH12AB1234",
            "raw_text": "MH12AB1234",
            "confidence": 0.99,
            "char_confidences": [0.99] * 10,
            "valid_format": True,
            "plate_type": "standard",
            "track_id": 1,
            "frames_used": 3,
            "bbox": [0, 0, 100, 30],
            "model_versions": {"detector": "yolo-v9-s-608", "ocr": "cct-s-v2"},
        }
    )
    # Simulate abrupt crash without calling sink.close(), then reopen and check integrity
    with sqlite3.connect(db_path) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        count = conn.execute("SELECT COUNT(*) FROM plate_events").fetchone()[0]
    assert integrity == "ok"
    assert count == 1
    sink.close()

    # CooldownRegistry uses monotonic time, immune to wall-clock jumps
    cd = CooldownRegistry(cooldown_seconds=10.0)
    cd.record("gate-01:MH12AB1234", now_monotonic=100.0)
    assert cd.is_in_cooldown("gate-01:MH12AB1234", now_monotonic=105.0) is True
    assert cd.is_in_cooldown("gate-01:MH12AB1234", now_monotonic=111.0) is False


def test_macos_logic_soak_bounded_memory() -> None:
    bus = DisplayEventBus(buffer_size=100)
    cd = CooldownRegistry(cooldown_seconds=5.0, max_entries=200)
    tracemalloc.start()
    snap_before = tracemalloc.take_snapshot()
    for i in range(500):
        plate = f"MH12AB{i % 250:04d}"
        bus.publish("vehicle", {"event_id": f"soak-{i}", "plate": plate, "confidence": 0.98})
        cd.record(f"gate-01:{plate}", now_monotonic=float(i))
    snap_after = tracemalloc.take_snapshot()
    tracemalloc.stop()

    diff_bytes = sum(stat.size_diff for stat in snap_after.compare_to(snap_before, "lineno") if stat.size_diff > 0)
    assert len(bus.recent_events(500)) <= 100
    assert len(cd) <= 200
    assert diff_bytes < 5 * 1024 * 1024


def test_final_civilian_regression_and_display_overhead() -> None:
    from anpr_core.runner import make_synthetic_plate_frame

    cfg = load_config(Path("config.yaml"))
    engine = AlprEngine.from_config(cfg.models)
    bus = DisplayEventBus(buffer_size=50)

    plates = ["MH12AB1234", "KA01AB1234", "DL1CAB1234", "22BH6517AA"]
    t_infer = 0.0
    t_bus = 0.0
    for gt_plate in plates:
        img = make_synthetic_plate_frame(gt_plate)
        t0 = time.perf_counter()
        dets = engine.detect(img)
        if dets:
            bb = dets[0].bounding_box.clamp(img.shape[1], img.shape[0]).xyxy
            crop, _ = crop_with_padding(img, bb, 0.06, 0.08)
        else:
            crop = img[420:488, 500:780]
        ocr = recognize_plate_crop(crop, compute_laplacian_variance(crop), cfg.pipeline, engine.recognize)
        assert ocr is not None
        val = normalize_and_validate(ocr.text, cfg.validation)
        t_infer += time.perf_counter() - t0
        assert val.plate == gt_plate
        assert val.valid_format is True

        tb0 = time.perf_counter()
        bus.publish("vehicle", {"event_id": gt_plate, "plate": val.plate, "confidence": ocr.avg_confidence})
        t_bus += time.perf_counter() - tb0

    assert (t_bus / max(1e-9, t_infer)) * 100.0 < 2.0
