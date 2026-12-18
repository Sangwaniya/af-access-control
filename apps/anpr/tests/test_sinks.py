"""Tests for failure-isolated sinks, rotation, SQLite WAL, webhook spool, disk guard, and privacy."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from anpr_core.artifacts import ArtifactStore, sanitize_event_privacy
from anpr_core.config import (
    AnprConfig,
    JsonlSinkConfig,
    PrivacyConfig,
    SqliteSinkConfig,
    StorageConfig,
    WebhookSinkConfig,
)
from anpr_core.sinks import JsonlSink, PendingEvent, SinkDispatcher, SqliteSink, WebhookSink


def _sample_event(event_id: str, plate: str = "MH12AB1234") -> dict[str, Any]:
    return {
        "event_id": event_id,
        "ts_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "camera_id": "cam-01",
        "plate": plate,
        "raw_text": plate,
        "confidence": 0.95,
        "char_confidences": [0.95] * len(plate),
        "valid_format": True,
        "plate_type": "standard",
        "track_id": 1,
        "frames_used": 3,
        "bbox": [10, 10, 200, 60],
        "crop_path": None,
        "snapshot_path": None,
        "model_versions": {"detector": "det-v1", "ocr": "ocr-v1"},
    }


def test_jsonl_rotation_and_purge(tmp_path: Path) -> None:
    log_path = tmp_path / "events.jsonl"
    sink = JsonlSink(log_path, JsonlSinkConfig(enabled=True, max_bytes=1024, backup_count=2))
    for i in range(15):
        sink.emit(_sample_event(f"evt-{i:03d}"))
    sink.close()

    assert log_path.exists()
    assert (tmp_path / "events.jsonl.1").exists()
    # Every line in current file must parse as valid JSON.
    for line in log_path.read_text(encoding="utf-8").splitlines():
        parsed = json.loads(line)
        assert "event_id" in parsed


def test_sqlite_wal_indexes_and_lock_retry(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    sink = SqliteSink(db_path, SqliteSinkConfig(enabled=True, busy_timeout_ms=500, max_retries=3))
    assert sink.self_test() is True

    sink.emit(_sample_event("evt-1", "MH12AB1234"))
    sink.emit(_sample_event("evt-2", "KA01CD5678"))

    with sqlite3.connect(str(db_path)) as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"
        rows = conn.execute("SELECT event_id, plate FROM plate_events ORDER BY event_id").fetchall()
        assert rows == [("evt-1", "MH12AB1234"), ("evt-2", "KA01CD5678")]
        # Verify indexes exist.
        idx_names = {r[1] for r in conn.execute("PRAGMA index_list('plate_events');").fetchall()}
        assert "idx_plate_events_plate" in idx_names
        assert "idx_plate_events_ts" in idx_names

    # Purge future cutoff removes all rows.
    deleted = sink.purge_before(datetime.now(timezone.utc) + timedelta(minutes=1))
    assert deleted == 2
    sink.close()


def test_webhook_outage_disk_spool_and_recovery_drain(tmp_path: Path) -> None:
    class FakeResponse:
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code

    class FakeSession:
        def __init__(self) -> None:
            self.fail = True
            self.received: list[tuple[dict[str, Any], dict[str, str]]] = []

        def post(self, url: str, data: bytes, headers: dict[str, str], timeout: float) -> FakeResponse:
            del url, timeout
            if self.fail:
                raise OSError("connection refused")
            self.received.append((json.loads(data.decode("utf-8")), headers))
            return FakeResponse(200)

        def close(self) -> None:
            pass

    session = FakeSession()
    cfg = WebhookSinkConfig(
        enabled=True,
        url="https://example.invalid/hook",
        max_retries=1,
        hmac_secret="test-hmac-secret-123",  # type: ignore[arg-type]
        max_spool_events=50,
    )
    spool_path = tmp_path / "spool.db"
    sink = WebhookSink(cfg, spool_path, session=session)

    # Endpoint down -> events spooled to disk.
    sink.emit(_sample_event("evt-1"))
    sink.emit(_sample_event("evt-2"))
    assert sink.spool_size() == 2
    assert len(session.received) == 0

    # Endpoint recovers -> next emit drains FIFO spooled events first!
    session.fail = False
    sink.emit(_sample_event("evt-3"))
    assert sink.spool_size() == 0
    assert [payload["event_id"] for payload, _ in session.received] == ["evt-1", "evt-2", "evt-3"]
    assert all(hdrs["X-ANPR-Signature"].startswith("sha256=") for _, hdrs in session.received)
    sink.close()


def test_disk_space_guard_and_privacy_hashing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    privacy = PrivacyConfig(hash_plates=True, hash_salt="SuperSecretSalt99")  # type: ignore[arg-type]
    plate_out, raw_out = sanitize_event_privacy("MH12AB1234", "MH 12 AB 1234", privacy)
    assert plate_out.startswith("sha256:")
    assert raw_out == "[REDACTED]"
    # Deterministic with same salt.
    assert sanitize_event_privacy("MH12AB1234", "MH12AB1234", privacy)[0] == plate_out

    storage = StorageConfig(output_dir=tmp_path / "artifacts", min_free_disk_mb=500.0, min_free_disk_percent=5.0)
    store = ArtifactStore(storage, privacy)

    class LowUsage:
        total = 10_000 * 1024 * 1024
        used = 9_950 * 1024 * 1024
        free = 50 * 1024 * 1024  # 50 MB < 500 MB floor

    monkeypatch.setattr("shutil.disk_usage", lambda _p: LowUsage())
    crop_p, snap_p = store.save_event_images(
        "evt-disk-full",
        datetime.now(timezone.utc),
        np.zeros((40, 120, 3), dtype=np.uint8),
        np.zeros((100, 200, 3), dtype=np.uint8),
    )
    assert crop_p is None
    assert snap_p is None


def test_sink_dispatcher_failure_isolation(tmp_anpr_config: AnprConfig) -> None:
    class FailingSink:
        name = "failing"

        def emit(self, event: dict[str, Any]) -> None:
            raise RuntimeError("boom")

        def flush(self) -> None:
            pass

        def close(self) -> None:
            pass

        def self_test(self) -> bool:
            return False

        def purge_before(self, cutoff_utc: datetime) -> int:
            return 0

    received: list[dict[str, Any]] = []

    class HealthySink:
        name = "healthy"

        def emit(self, event: dict[str, Any]) -> None:
            received.append(event)

        def flush(self) -> None:
            pass

        def close(self) -> None:
            pass

        def self_test(self) -> bool:
            return True

        def purge_before(self, cutoff_utc: datetime) -> int:
            return 0

    store = ArtifactStore(tmp_anpr_config.storage, tmp_anpr_config.privacy)
    disp = SinkDispatcher(tmp_anpr_config, store, sinks=[FailingSink(), HealthySink()])
    disp.start()
    disp.enqueue(PendingEvent(_sample_event("evt-iso"), datetime.now(timezone.utc), None, None))
    disp.close(timeout_sec=3.0)

    assert disp.sink_errors()["failing"] == 1
    assert len(received) == 1
    assert received[0]["event_id"] == "evt-iso"
