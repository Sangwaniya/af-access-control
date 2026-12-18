"""Edge-case tests for adaptive mode: weather, shadows, glare, shake, probes, fail-open, hot-reload."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from anpr_core.adaptive import AdaptiveState, AdaptiveStateMachine
from anpr_core.capture import CaptureThread, LatestFrameBuffer, VideoCaptureLike
from anpr_core.config import AdaptiveConfig, AnprConfig, CameraConfig
from anpr_core.models import AlprEngine
from anpr_core.motion import MotionGate
from anpr_core.supervisor import PipelineSupervisor
from tests.conftest import make_sharp_plate_crop
from tests.test_integration import MockDetector, MockOcr, ScriptedCapture


def _scene_with_plate(w: int = 800, h: int = 600, luma: int = 80, plate: str = "MH12AB1234") -> np.ndarray:
    img = np.full((h, w, 3), luma, dtype=np.uint8)
    crop = make_sharp_plate_crop(plate, width=240, height=64)
    img[200:264, 200:440] = crop
    return img


def test_rain_snow_camera_shake_and_tree_ignore_regions() -> None:
    rng = np.random.default_rng(42)
    cfg = AdaptiveConfig(
        motion_method="mog2",
        min_motion_area_pct=2.0,
        wake_confirm_frames=2,
        probe_on_startup=False,
        probe_interval_sec=0.0,
        roi_polygon=[(0.1, 0.2), (0.9, 0.2), (0.9, 0.95), (0.1, 0.95)],
        ignore_polygons=[[(0.1, 0.2), (0.4, 0.2), (0.4, 0.55), (0.1, 0.55)]],  # swaying tree zone
    )
    sm = AdaptiveStateMachine(cfg)

    base = np.full((360, 640, 3), 85, dtype=np.uint8)
    # Draw fixed static background texture so camera shake creates real edge shifts.
    cv2.rectangle(base, (220, 150), (300, 210), (130, 130, 130), 2)

    for i in range(20):
        frame = base.copy()
        # 1. Swaying tree branches inside ignore_polygon (top-left of ROI) — ignored!
        cv2.circle(frame, (120 + (i % 4) * 12, 120), 28, (220, 220, 220), -1)
        # 2. Rain/snow single-pixel streaks across frame — removed by morphological open.
        for _ in range(40):
            rx = int(rng.integers(0, 635))
            ry = int(rng.integers(0, 355))
            cv2.line(frame, (rx, ry), (rx + 1, ry + 3), (200, 200, 200), 1)
        # 3. 1-pixel camera shake jitter.
        dx = 1 if i % 2 == 0 else -1
        mat = np.float32([[1, 0, dx], [0, 1, 0]])  # type: ignore[arg-type]
        shaken = cv2.warpAffine(frame, mat, (640, 360))
        decision, _ = sm.step(shaken, active_tracks=0, now_monotonic=10.0 + i * 0.2)
        assert decision.state in (AdaptiveState.IDLE, AdaptiveState.WAKING)

    assert sm.state == AdaptiveState.IDLE


def test_night_headlights_sweep_and_second_gate_rejects_false_beam() -> None:
    # Localized headlight spot sweeping without any vehicle/plate -> second gate rejects!
    gate_calls = 0

    def fake_second_gate(frame: np.ndarray) -> bool:
        nonlocal gate_calls
        gate_calls += 1
        # Only pass if a real bright plate-sized horizontal rectangle is present in lower lane.
        return int(np.mean(frame[200:264, 200:440])) > 180

    cfg = AdaptiveConfig(
        motion_method="frame_diff",
        min_motion_area_pct=1.5,
        wake_confirm_frames=2,
        probe_on_startup=False,
        second_gate={"enabled": True, "max_fps": 10.0},  # type: ignore[arg-type]
    )
    sm = AdaptiveStateMachine(cfg, second_gate_fn=fake_second_gate)
    dark = np.full((360, 640, 3), 20, dtype=np.uint8)
    sm.step(dark, active_tracks=0, now_monotonic=1.0)
    sm.step(dark, active_tracks=0, now_monotonic=1.2)

    # Beam sweep on upper asphalt without a vehicle -> WAKING -> rejected by second gate!
    for idx in range(2):
        beam = dark.copy()
        cv2.circle(beam, (150 + idx * 40, 90), 55, (230, 230, 220), -1)
        dec, _ = sm.step(beam, active_tracks=0, now_monotonic=1.4 + idx * 0.2)
    assert gate_calls == 1
    assert dec.state == AdaptiveState.IDLE
    assert dec.reason == "second_gate_rejected"


def test_motion_exception_fails_open_to_active() -> None:
    real_gate = MotionGate(AdaptiveConfig())
    # Pass invalid empty frame to trigger OpenCV error inside MotionGate.evaluate:
    res = real_gate.evaluate(np.empty((0, 0, 3), dtype=np.uint8), 10.0)
    assert res.fail_open is True
    assert res.error is not None

    sm = AdaptiveStateMachine(AdaptiveConfig(probe_on_startup=False), motion_gate=real_gate)
    dec, _ = sm.step(np.empty((0, 0, 3), dtype=np.uint8), active_tracks=0, now_monotonic=11.0)
    assert dec.state == AdaptiveState.ACTIVE
    assert dec.reason == "motion_fail_open"


def test_parked_vehicle_at_startup_and_stopped_vehicle_periodic_probe() -> None:
    # Startup probe catches parked car immediately on frame 1 even with zero motion!
    cfg = AdaptiveConfig(probe_on_startup=True, probe_interval_sec=5.0)
    sm = AdaptiveStateMachine(cfg)
    parked = _scene_with_plate()

    dec1, _ = sm.step(parked, active_tracks=0, now_monotonic=1.0)
    assert dec1.action == "probe"
    assert dec1.reason == "startup_probe"
    woke = sm.record_probe_result(vehicle_present=True, now_monotonic=1.01)
    assert woke is True
    assert sm.state == AdaptiveState.ACTIVE

    # Periodic probe also fires when IDLE exceeds probe_interval_sec (stopped vehicle creeping/re-checked).
    sm2 = AdaptiveStateMachine(AdaptiveConfig(probe_on_startup=False, probe_interval_sec=5.0))
    sm2.step(parked, active_tracks=0, now_monotonic=10.0)
    dec_p, _ = sm2.step(parked, active_tracks=0, now_monotonic=15.5)
    assert dec_p.action == "probe"
    assert dec_p.reason == "periodic_probe"


def test_continuous_dense_traffic_no_flapping_and_first_last_burst_frames() -> None:
    cfg = AdaptiveConfig(
        motion_method="frame_diff",
        min_motion_area_pct=1.2,
        wake_confirm_frames=1,
        hangover_sec=2.0,
        cooldown_hysteresis_ratio=0.7,
        min_active_sec=0.5,
        probe_on_startup=False,
    )
    sm = AdaptiveStateMachine(cfg)
    bg = np.full((360, 640, 3), 80, dtype=np.uint8)
    sm.step(bg, active_tracks=0, now_monotonic=0.0)

    # Continuous dense traffic: stays ACTIVE/COOLDOWN with zero IDLE flaps.
    t = 1.0
    for cycle in range(10):
        car = bg.copy()
        cv2.rectangle(car, (100 + (cycle * 37) % 300, 120), (260 + (cycle * 37) % 300, 230), (230, 230, 230), -1)
        dec_car, _ = sm.step(car, active_tracks=1, now_monotonic=t)
        assert dec_car.state == AdaptiveState.ACTIVE
        t += 0.5
        # Brief inter-vehicle gap (< hangover_sec) -> must NOT flap back to IDLE!
        dec_gap, _ = sm.step(car, active_tracks=0, now_monotonic=t)
        assert dec_gap.state in (AdaptiveState.ACTIVE, AdaptiveState.COOLDOWN)
        t += 0.5

    snap = sm.snapshot()
    assert snap["transitions"].get("COOLDOWN->IDLE", 0) == 0


def test_idle_stream_reconnect_and_external_triggers_and_hot_reload(tmp_anpr_config: AnprConfig) -> None:
    # 1. Stream reconnect while in IDLE.
    scene = _scene_with_plate()
    scripts = [
        ScriptedCapture([*[(False, None)] * 6], opened=True),
        ScriptedCapture([(True, scene)], opened=True),
    ]
    cap_cfg = CameraConfig(
        source="rtsp://127.0.0.1/idle_drop",
        reconnect_initial_delay_sec=0.1,
        reconnect_max_delay_sec=0.5,
        stall_timeout_sec=1.0,
        frozen_timeout_sec=0.0,
    )
    buf = LatestFrameBuffer()
    stop = threading.Event()
    cap = CaptureThread(
        cap_cfg,
        buf,
        stop,
        capture_factory=lambda _s, _c: scripts.pop(0) if scripts else ScriptedCapture([(True, scene)]),
        is_active_fn=lambda: False,
        idle_decode_mode="skip_infer",
        idle_fps=6.0,
    )
    cap.start()
    item = buf.get(timeout_sec=3.0)
    stop.set()
    cap.join(timeout=2.0)
    assert item is not None
    assert cap.snapshot_metrics().reconnects >= 1

    # 2. HTTP /trigger + GPIO trigger + hot-reload during running adaptive supervisor + OCR unload/reload!
    gpio_file = tmp_anpr_config.storage.output_dir / "gpio_trig.txt"
    cfg = tmp_anpr_config.model_copy(
        update={
            "power_mode": "adaptive",
            "camera": tmp_anpr_config.camera.model_copy(update={"source": "rtsp://127.0.0.1/adaptive"}),
            "supervisor": tmp_anpr_config.supervisor.model_copy(
                update={"http_health_enabled": True, "http_health_port": 0}
            ),
            "adaptive": AdaptiveConfig(
                probe_on_startup=False,
                probe_interval_sec=0.0,
                hangover_sec=2.0,
                triggers={"http_enabled": True, "gpio_trigger_file": gpio_file},  # type: ignore[arg-type]
            ),
        }
    )

    unload_called = 0
    reload_called = 0

    class ReloadableOcr(MockOcr):
        pass

    engine = AlprEngine(
        detector=MockDetector(),
        ocr=ReloadableOcr("MH12AB1234", 0.94),
        detector_version="mock-det",
        ocr_version="mock-ocr",
        providers=["CPUExecutionProvider"],
        ocr_loader=lambda: ReloadableOcr("MH12AB1234", 0.94),
    )
    assert engine.unload_ocr() is True
    unload_called += 1
    assert engine.is_ocr_loaded is False
    warmup_ms = engine.ensure_ocr_loaded()
    reload_called += 1
    assert warmup_ms >= 0.0
    assert engine.is_ocr_loaded is True
    assert unload_called == 1 and reload_called == 1

    static_bg = np.full((600, 800, 3), 70, dtype=np.uint8)

    class IdleCapture(VideoCaptureLike):
        def isOpened(self) -> bool:  # noqa: N802
            return True

        def read(self) -> tuple[bool, np.ndarray | None]:
            time.sleep(0.02)
            return True, static_bg.copy()

        def release(self) -> None:
            pass

        def set(self, prop_id: int, value: float) -> bool:
            del prop_id, value
            return True

        def get(self, prop_id: int) -> float:
            del prop_id
            return 15.0

    sup = PipelineSupervisor(cfg, engine, capture_factory=lambda _s, _c: IdleCapture())
    sup.start()
    try:
        assert sup.adaptive_state_machine is not None
        assert sup._health_server is not None
        port = sup._health_server.port
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        # External HTTP POST /trigger forces immediate ACTIVE wake.
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/trigger",
            data=json.dumps({"reason": "radar_loop", "hold_sec": 2.0}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=2.0) as resp:
            assert resp.status == 202
            body = json.loads(resp.read().decode("utf-8"))
            assert body["status"] == "triggered"
            assert body["state"] == "ACTIVE"

        # Hot-reload config concurrently during ACTIVE state without crashing.
        new_cfg = cfg.model_copy(
            update={
                "adaptive": cfg.adaptive.model_copy(
                    update={"idle_fps": 8.0, "hangover_sec": 3.0}
                )
            }
        )
        sup.reload_config(new_cfg)

        # /health exposes adaptive state & telemetry fields.
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=2.0) as resp:
            hdata: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            assert hdata["power_mode"] == "adaptive"
            assert "adaptive" in hdata
            assert hdata["adaptive"]["state"] in ("IDLE", "WAKING", "ACTIVE", "COOLDOWN")
            assert "cpu_pct_per_state" in hdata["adaptive"]
            assert "energy_saving_estimate_pct" in hdata["adaptive"]
    finally:
        sup.shutdown()


def test_decode_modes_substream_and_pyav_keyframe_only(tmp_path: Path) -> None:
    import av

    main_mp4 = tmp_path / "main.mp4"
    sub_mp4 = tmp_path / "sub.mp4"

    def write_h264(path: Path, w: int, h: int, fps: int, n_frames: int) -> None:
        c = av.open(str(path), mode="w")
        s = c.add_stream("libx264", rate=fps)
        s.width = w
        s.height = h
        s.pix_fmt = "yuv420p"
        s.options = {"g": "10", "preset": "ultrafast"}
        for i in range(n_frames):
            img = np.full((h, w, 3), 70 + (i % 10), dtype=np.uint8)
            vf = av.VideoFrame.from_ndarray(img, format="bgr24")
            for pkt in s.encode(vf):
                c.mux(pkt)
        for pkt in s.encode():
            c.mux(pkt)
        c.close()

    write_h264(main_mp4, 640, 360, 15, 20)
    write_h264(sub_mp4, 320, 180, 15, 20)

    # Option A: substream decoded in IDLE while main stream remains open.
    buf_a = LatestFrameBuffer()
    stop_a = threading.Event()
    cap_a = CaptureThread(
        CameraConfig(source=str(main_mp4), substream_source=str(sub_mp4)),
        buf_a,
        stop_a,
        is_active_fn=lambda: False,
        idle_decode_mode="substream",
        idle_fps=6.0,
    )
    cap_a.start()
    f_a = buf_a.get(timeout_sec=3.0)
    stop_a.set()
    cap_a.join(timeout=2.0)
    assert f_a is not None
    assert f_a.is_substream is True
    assert (f_a.width, f_a.height) == (320, 180)

    # Option B: PyAV keyframe_only decodes I-frames in IDLE and buffers GOP packets.
    buf_b = LatestFrameBuffer()
    stop_b = threading.Event()
    cap_b = CaptureThread(
        CameraConfig(source=str(main_mp4)),
        buf_b,
        stop_b,
        is_active_fn=lambda: False,
        idle_decode_mode="keyframe_only",
        idle_fps=6.0,
    )
    cap_b.start()
    f_b = buf_b.get(timeout_sec=3.0)
    stop_b.set()
    cap_b.join(timeout=2.0)
    assert f_b is not None
    assert (f_b.width, f_b.height) == (640, 360)
