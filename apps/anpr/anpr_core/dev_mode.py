"""macOS-first development mode (--dev, --simulate, --sim-rtsp) with display server."""

from __future__ import annotations

import logging
import shutil
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from anpr_core.artifacts import ArtifactStore
from anpr_core.config import AnprConfig
from anpr_core.display_server import DisplayEventBus, DisplayWebServer
from anpr_core.models import AlprEngine
from anpr_core.platform import get_platform_backend
from anpr_core.sinks import SinkDispatcher
from anpr_core.supervisor import LatestDisplaySlot, PipelineSupervisor

LOGGER = logging.getLogger(__name__)


def prepare_dev_config(config: AnprConfig, dev_dir: Path = Path("dev-data")) -> AnprConfig:
    """Configure ./dev-data paths, relaxed localhost display, and default webcam if unset."""
    dev_dir.mkdir(parents=True, exist_ok=True)
    cfg = config.model_copy(deep=True)
    cfg.storage.output_dir = dev_dir
    cfg.sinks.jsonl.path = dev_dir / "events.jsonl"
    cfg.sinks.sqlite.path = dev_dir / "anpr_events.db"
    cfg.sinks.webhook.spool_db_path = dev_dir / "webhook_spool.db"
    cfg.supervisor.health_file = dev_dir / "health.json"
    if cfg.camera.source is None:
        cfg.camera.source = 0
    if not cfg.display.allowed_plates:
        cfg.display.allowed_plates = ["MH12AB1234", "KA01AB1234"]
    if not cfg.display.blocked_plates:
        cfg.display.blocked_plates = ["DL9CAB9999"]
    return cfg


def _make_sim_images(
    plate: str,
    bg_color: tuple[int, int, int] = (240, 242, 245),
) -> tuple[np.ndarray, np.ndarray]:
    """Generate synthetic crop and scene snapshot BGR images for --simulate."""
    scene = np.full((540, 960, 3), 65, dtype=np.uint8)
    cv2.rectangle(scene, (220, 120), (740, 470), (42, 48, 58), cv2.FILLED)
    px1, py1, px2, py2 = 360, 330, 600, 392
    cv2.rectangle(scene, (px1, py1), (px2, py2), bg_color, cv2.FILLED)
    cv2.rectangle(scene, (px1, py1), (px2, py2), (18, 18, 18), 2)
    fg = (15, 15, 15) if sum(bg_color) > 300 else (240, 240, 240)
    cv2.putText(scene, plate, (px1 + 18, py1 + 42), cv2.FONT_HERSHEY_SIMPLEX, 0.95, fg, 2, cv2.LINE_AA)
    crop = scene[py1 - 6 : py2 + 6, px1 - 8 : px2 + 8].copy()
    return crop, scene


def run_dev(
    config: AnprConfig,
    fullscreen: bool = False,
    screen_index: int = 0,
    open_browser: bool = True,
    config_reload_fn: Callable[[], AnprConfig] | None = None,
) -> int:
    """Run engine + local API + display server in foreground using ./dev-data."""
    cfg = prepare_dev_config(config)
    platform = get_platform_backend()
    LOGGER.info("Starting dev mode on platform=%s source=%s", platform.name, cfg.camera.source)

    bus = DisplayEventBus(buffer_size=cfg.api.sse_buffer_size)
    artifacts = ArtifactStore(cfg.storage, cfg.privacy)
    def _publish_vehicle(payload: dict[str, Any]) -> None:
        bus.publish("vehicle", payload)

    dispatcher = SinkDispatcher(
        cfg,
        artifacts,
        on_event=_publish_vehicle,
    )
    engine = AlprEngine.from_config(cfg.models)
    display_slot = LatestDisplaySlot()
    supervisor = PipelineSupervisor(
        config=cfg,
        engine=engine,
        dispatcher=dispatcher,
        display_slot=display_slot,
        reload_fn=config_reload_fn,
    )

    def _health() -> dict[str, Any]:
        st = supervisor.health_snapshot()
        st["camera_online"] = st.get("status") != "unhealthy"
        return st

    display_srv = DisplayWebServer(cfg, bus, _health)
    display_srv.start()
    LOGGER.info("Display UI available at %s", display_srv.url)

    bridge_stop = threading.Event()

    def _frame_bridge() -> None:
        interval = 1.0 / max(1.0, cfg.display.stream_fps)
        while not bridge_stop.is_set():
            snap = display_slot.pop()
            if snap is not None:
                display_srv.frame_hub.publish_frame(
                    snap.frame_bgr,
                    overlays=snap.overlays,
                    fps=snap.fps,
                    latency_ms=snap.latency_ms,
                )
            bridge_stop.wait(interval)

    bridge_thread = threading.Thread(target=_frame_bridge, name="display-frame-bridge", daemon=True)
    bridge_thread.start()

    supervisor.install_signal_handlers()
    supervisor.start()
    platform.notify_ready()

    if open_browser:
        platform.open_display_browser(display_srv.url, fullscreen=fullscreen, screen_index=screen_index)

    try:
        while supervisor.step_watchdog():
            platform.notify_watchdog()
            bus.publish("health", _health())
            time.sleep(1.0)
    except KeyboardInterrupt:
        supervisor.stop_event.set()
    finally:
        bridge_stop.set()
        bridge_thread.join(timeout=1.5)
        platform.notify_stopping()
        supervisor.shutdown()
        display_srv.stop()
    return 0


def run_simulate(
    config: AnprConfig,
    fullscreen: bool = False,
    screen_index: int = 0,
    open_browser: bool = True,
    interval_sec: float = 4.0,
    cycles: int = 0,
) -> int:
    """Generate synthetic vehicle events (civilian, blocked, multi-vehicle, degraded) for display testing."""
    cfg = prepare_dev_config(config)
    platform = get_platform_backend()
    bus = DisplayEventBus(buffer_size=cfg.api.sse_buffer_size)
    artifacts = ArtifactStore(cfg.storage, cfg.privacy)
    stop_event = threading.Event()
    camera_online = True

    def _health() -> dict[str, Any]:
        return {
            "status": "healthy" if camera_online else "unhealthy",
            "camera_online": camera_online,
            "mode": "simulate",
            "platform": platform.name,
        }

    display_srv = DisplayWebServer(cfg, bus, _health)
    display_srv.start()
    LOGGER.info("Simulation Display UI running at %s", display_srv.url)

    if open_browser:
        platform.open_display_browser(display_srv.url, fullscreen=fullscreen, screen_index=screen_index)

    def _on_sig(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    scenarios: list[tuple[str, list[tuple[str, str, float, bool]]]] = [
        ("civilian_allowed", [("MH12AB1234", "standard", 0.985, False)]),
        ("blocked_alert", [("DL9CAB9999", "standard", 0.972, False)]),
        ("unknown_visitor", [("GJ05XY4411", "standard", 0.78, True)]),
        (
            "multi_vehicle",
            [
                ("MH12AB1234", "standard", 0.99, False),
                ("KA01AB1234", "standard", 0.96, False),
                ("22BH6517AA", "bh", 0.95, False),
            ],
        ),
        ("degraded_banner", []),
    ]

    try:
        idx = 0
        while not stop_event.is_set():
            name, plates = scenarios[idx % len(scenarios)]
            if name == "degraded_banner":
                camera_online = False
                display_srv.frame_hub.clear()
                bus.publish("health", _health())
                LOGGER.info("Simulated state: DEGRADED")
            else:
                if not camera_online:
                    camera_online = True
                    bus.publish("health", _health())
                for plate, ptype, conf, low_conf in plates:
                    now = datetime.now(timezone.utc)
                    ev_id = uuid.uuid4().hex
                    crop, scene = _make_sim_images(plate)
                    display_srv.frame_hub.publish_frame(scene, fps=12.0, latency_ms=18.0)
                    crop_path, snap_path = artifacts.save_event_images(ev_id, now, crop, scene)
                    payload: dict[str, Any] = {
                        "event_id": ev_id,
                        "ts_utc": now.isoformat().replace("+00:00", "Z"),
                        "camera_id": cfg.camera.camera_id,
                        "plate": plate,
                        "raw_text": plate,
                        "confidence": conf,
                        "valid_format": not low_conf,
                        "plate_type": ptype,
                        "track_id": idx + 1,
                        "frames_used": 3,
                        "bbox": [360, 330, 600, 392],
                        "crop_path": crop_path,
                        "snapshot_path": snap_path,
                    }
                    if low_conf:
                        payload["low_confidence"] = True
                    bus.publish("vehicle", payload)
                LOGGER.info("Simulated scenario=%s plates=%s", name, [p[0] for p in plates])

            idx += 1
            if cycles > 0 and idx >= cycles:
                break
            stop_event.wait(interval_sec)
    finally:
        display_srv.stop()
    return 0


def run_sim_rtsp(source: str, port: int = 8554, stream_name: str = "anpr") -> int:
    """Helper to restream a webcam or video file over local RTSP using mediamtx + ffmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    mediamtx = shutil.which("mediamtx")
    if not ffmpeg or not mediamtx:
        LOGGER.error(
            "Both 'ffmpeg' and 'mediamtx' are required for --sim-rtsp (ffmpeg=%s, mediamtx=%s). "
            "On macOS: `brew install ffmpeg mediamtx`.",
            ffmpeg,
            mediamtx,
        )
        return 1

    rtsp_url = f"rtsp://127.0.0.1:{port}/{stream_name}"
    LOGGER.info("Starting MediaMTX + FFmpeg restream -> %s (source=%s)", rtsp_url, source)
    mtx_proc = subprocess.Popen([mediamtx], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    try:
        in_args = (
            ["-f", "avfoundation", "-framerate", "30", "-i", source]
            if source.isdigit()
            else ["-re", "-stream_loop", "-1", "-i", source]
        )
        ff_cmd = [
            ffmpeg,
            *in_args,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-f",
            "rtsp",
            rtsp_url,
        ]
        return subprocess.run(ff_cmd, check=False).returncode
    finally:
        mtx_proc.terminate()
        mtx_proc.wait(timeout=3.0)
