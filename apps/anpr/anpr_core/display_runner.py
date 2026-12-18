"""Standalone anpr-display service process bridging SQLite WAL events and health to SSE."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from anpr_core.config import load_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer
from anpr_core.logging_setup import configure_logging
from anpr_core.platform import get_platform_backend

LOGGER = logging.getLogger(__name__)


def _read_health(health_path: Path) -> dict[str, Any]:
    if not health_path.is_file():
        return {"status": "unhealthy", "camera_online": False, "reason": "engine_health_missing"}
    try:
        data = json.loads(health_path.read_text(encoding="utf-8"))
        age = time.time() - health_path.stat().st_mtime
        stale = age > 20.0
        data["camera_online"] = (not stale) and data.get("status") != "unhealthy"
        if stale:
            data["status"] = "unhealthy"
            data["reason"] = "engine_health_stale"
        return dict(data)
    except Exception:
        return {"status": "unhealthy", "camera_online": False, "reason": "health_parse_error"}


def run_display_service(config_path: Path | None = None) -> int:
    """Run the standalone read-only display server and tail SQLite WAL for new events."""
    cfg = load_config(config_path)
    configure_logging(level=cfg.logging.level)
    platform = get_platform_backend()
    bus = DisplayEventBus(buffer_size=cfg.api.sse_buffer_size)
    health_path = cfg.resolved_health_file()
    db_path = cfg.resolved_sqlite_path()

    srv = DisplayWebServer(cfg, bus, lambda: _read_health(health_path))
    srv.start()
    platform.notify_ready()
    LOGGER.info("Standalone anpr-display listening at %s", srv.url)

    stop_ev = threading.Event()

    def _on_sig(_signum: int, _frame: object) -> None:
        stop_ev.set()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    last_rowid = 0
    if db_path.is_file():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0) as conn:
                row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM plate_events").fetchone()
                if row:
                    last_rowid = int(row[0])
        except Exception:
            last_rowid = 0

    try:
        while not stop_ev.is_set():
            if db_path.is_file():
                try:
                    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0) as conn:
                        rows = conn.execute(
                            "SELECT id, event_id, ts_utc, camera_id, plate, raw_text, confidence, "
                            "valid_format, plate_type, track_id, frames_used, crop_path, snapshot_path, "
                            "low_confidence FROM plate_events WHERE id > ? ORDER BY id ASC LIMIT 50",
                            (last_rowid,),
                        ).fetchall()
                    for r in rows:
                        last_rowid = int(r[0])
                        bus.publish(
                            "vehicle",
                            {
                                "event_id": r[1],
                                "ts_utc": r[2],
                                "camera_id": r[3],
                                "plate": r[4],
                                "raw_text": r[5],
                                "confidence": r[6],
                                "valid_format": bool(r[7]),
                                "plate_type": r[8],
                                "track_id": r[9],
                                "frames_used": r[10],
                                "crop_path": r[11],
                                "snapshot_path": r[12],
                                "low_confidence": bool(r[13]),
                            },
                        )
                except Exception as exc:
                    LOGGER.debug("SQLite tail poll skipped: %s", exc)
            bus.publish("health", _read_health(health_path))
            stop_ev.wait(0.25)
    finally:
        platform.notify_stopping()
        srv.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for standalone anpr-display service."""
    parser = argparse.ArgumentParser(description="ANPR Read-Only Display Server")
    parser.add_argument("--config", type=Path, default=None, help="Path to YAML config")
    args = parser.parse_args(argv)
    return run_display_service(args.config)


if __name__ == "__main__":
    raise SystemExit(main())
