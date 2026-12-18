"""Execution modes: live/GUI pipeline runner, --self-test, --bench, and --eval."""

from __future__ import annotations

import logging
import os
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

import cv2
import numpy as np
import psutil

from anpr_core.artifacts import ArtifactStore
from anpr_core.capture import CapturedFrame, default_capture_factory, is_file_source
from anpr_core.config import AnprConfig
from anpr_core.display_server import DisplayEventBus, DisplayWebServer
from anpr_core.logging_setup import sanitize_url
from anpr_core.models import AlprEngine
from anpr_core.motion import MotionGate
from anpr_core.platform import get_platform_backend
from anpr_core.preprocess import compute_laplacian_variance, crop_with_padding, recognize_plate_crop
from anpr_core.preroll import PreRollBuffer
from anpr_core.sinks import SinkDispatcher, build_sinks
from anpr_core.supervisor import DisplaySnapshot, LatestDisplaySlot, MultiCameraSupervisor
from anpr_core.validator import normalize_and_validate, strip_plate_text

LOGGER = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}


def emit_privacy_startup_warning(config: AnprConfig) -> None:
    """Emit mandatory startup warning regarding authorization and personal-data governance."""
    LOGGER.warning(
        "PRIVACY NOTICE: License plate numbers and captured images may constitute personal data. "
        "Ensure you have documented authorization and a lawful basis before monitoring camera '%s' "
        "(retention_days=%d, hash_plates=%s).",
        config.camera.camera_id,
        config.storage.retention_days,
        config.privacy.hash_plates,
    )


def render_overlay(snapshot: DisplaySnapshot) -> np.ndarray:
    """Draw bounding boxes, track IDs, plate labels, confidence, and FPS HUD onto a copy of the frame."""
    canvas = snapshot.frame_bgr.copy()
    for box in snapshot.overlays:
        x1, y1, x2, y2 = box.bbox
        color = (36, 220, 64) if box.valid_format else (0, 190, 255)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 2)
        text = f"T{box.track_id} {box.label} {box.confidence * 100:.0f}%"
        (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
        ty = max(th + 8, y1 - 6)
        cv2.rectangle(canvas, (x1, ty - th - 6), (x1 + tw + 8, ty + 4), (0, 0, 0), cv2.FILLED)
        cv2.putText(canvas, text, (x1 + 4, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2, cv2.LINE_AA)

    hud = f"FPS: {snapshot.fps:.1f} | Lat: {snapshot.latency_ms:.1f}ms"
    if snapshot.adaptive_state:
        hud = f"[{snapshot.adaptive_state}] {hud}"
    if snapshot.paused:
        hud += " | PAUSED"
    cv2.rectangle(canvas, (8, 8), (8 + len(hud) * 10 + 16, 36), (0, 0, 0), cv2.FILLED)
    cv2.putText(canvas, hud, (14, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)
    return cast(np.ndarray, canvas)


def run_live(
    config: AnprConfig,
    show: bool = False,
    config_reload_fn: Callable[[], AnprConfig] | None = None,
) -> int:
    """Run the unattended (or --show interactive) ANPR pipeline with unified TV display."""
    cams = config.resolved_cameras()
    active_cams = [c for c in cams if c.source is not None]
    if not active_cams:
        LOGGER.error(
            "No video source configured. Pass --source, set ANPR_SOURCE, or set camera/cameras source in YAML."
        )
        return 2

    emit_privacy_startup_warning(config)
    for cam in active_cams:
        LOGGER.info(
            "Starting ANPR pipeline cam=%s dir=%s gate=%s power_mode=%s source=%s",
            cam.camera_id,
            cam.direction,
            cam.gate_id or config.vehicle_lookup.gate_id,
            config.power_mode,
            sanitize_url(str(cam.source)),
        )

    engine = AlprEngine.from_config(config.models)
    display_slot = LatestDisplaySlot() if show else None
    bus = DisplayEventBus(buffer_size=config.api.sse_buffer_size)
    artifacts = ArtifactStore(config.storage, config.privacy)

    def _publish_vehicle(payload: dict[str, Any]) -> None:
        bus.publish("vehicle", payload)

    dispatcher = SinkDispatcher(config, artifacts, on_event=_publish_vehicle)
    multi = MultiCameraSupervisor(
        config=config,
        engine=engine,
        display_slot=display_slot,
        dispatcher=dispatcher,
        on_presence_refresh=_publish_vehicle,
        reload_fn=config_reload_fn,
    )
    multi.install_signal_handlers()
    multi.start()

    display_srv: DisplayWebServer | None = None
    disable_embedded = os.environ.get("ANPR_DISABLE_EMBEDDED_DISPLAY", "").strip() == "1"
    if not show and config.display.enabled and not disable_embedded:
        try:
            display_srv = DisplayWebServer(
                config,
                bus,
                multi.health_snapshot,
                frame_hub=multi.frame_hub,
                extra_frame_hubs=multi.extra_frame_hubs,
                live_cameras_fn=multi.camera_live_descriptors,
            )
            display_srv.start()
            LOGGER.info("TV HDMI display active at %s", display_srv.url)
            if display_srv.lan_url:
                LOGGER.info("LAN remote display available at %s", display_srv.lan_url)
        except OSError as exc:
            LOGGER.warning(
                "Could not bind embedded display server on port %d (%s); continuing engine only",
                config.display.port,
                exc,
            )

    primary_sup = multi.supervisors[0]

    if not show:
        platform = get_platform_backend()
        platform.notify_ready()
        last_bus_health_ts = 0.0
        try:
            while multi.step_watchdog():
                platform.notify_watchdog()
                now_m = time.monotonic()
                if (now_m - last_bus_health_ts) >= 2.0:
                    bus.publish("health", multi.health_snapshot())
                    last_bus_health_ts = now_m
                time.sleep(0.5)
        finally:
            platform.notify_stopping()
            multi.shutdown()
            if display_srv is not None:
                display_srv.stop()
        return 0

    keys_hint = (
        "q:quit p:pause s:snapshot w:wake"
        if config.power_mode == "adaptive"
        else "q:quit p:pause s:snapshot"
    )
    window_name = f"ANPR [{active_cams[0].camera_id}] ({keys_hint})"
    last_snap: DisplaySnapshot | None = None
    try:
        cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
        while multi.step_watchdog():
            new_snap = display_slot.pop() if display_slot is not None else None
            if new_snap is not None:
                last_snap = new_snap
            if last_snap is not None:
                paused = primary_sup.pause_event.is_set()
                view = render_overlay(
                    DisplaySnapshot(
                        frame_bgr=last_snap.frame_bgr,
                        fps=last_snap.fps,
                        latency_ms=last_snap.latency_ms,
                        paused=paused,
                        overlays=last_snap.overlays,
                        adaptive_state=last_snap.adaptive_state,
                        motion_pct=last_snap.motion_pct,
                    )
                )
                cv2.imshow(window_name, view)

            key = cv2.waitKey(20) & 0xFF
            if key in (ord("q"), 27):
                multi.stop_event.set()
                break
            if key == ord("p"):
                for sup in multi.supervisors:
                    if sup.pause_event.is_set():
                        sup.pause_event.clear()
                    else:
                        sup.pause_event.set()
            elif key == ord("w"):
                for sup in multi.supervisors:
                    sup.trigger_wake("manual_gui_key")
            elif key == ord("s") and last_snap is not None:
                snap_dir = config.storage.output_dir / "snapshots"
                snap_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                out_path = snap_dir / f"manual_{stamp}.jpg"
                cv2.imwrite(str(out_path), last_snap.frame_bgr)
                LOGGER.info("Saved manual snapshot to %s", out_path)
    except cv2.error as exc:
        LOGGER.error(
            "OpenCV GUI failed (%s). Run without --show on headless systems or install opencv-python.",
            exc,
        )
        return 1
    finally:
        try:
            cv2.destroyAllWindows()
        except cv2.error:
            pass
        multi.shutdown()
        if display_srv is not None:
            display_srv.stop()

    return 0


def make_synthetic_plate_frame(plate_text: str = "MH12AB1234", width: int = 1280, height: int = 720) -> np.ndarray:
    """Create a synthetic BGR image containing a realistic-contrast simulated plate."""
    frame = np.full((height, width, 3), 85, dtype=np.uint8)
    # Vehicle silhouette backdrop.
    cv2.rectangle(frame, (320, 180), (960, 620), (45, 50, 60), cv2.FILLED)
    # White HSRP-like plate rectangle.
    px1, py1, px2, py2 = 500, 420, 780, 488
    cv2.rectangle(frame, (px1, py1), (px2, py2), (240, 242, 245), cv2.FILLED)
    cv2.rectangle(frame, (px1, py1), (px2, py2), (20, 20, 20), 2)
    # Blue IND badge strip.
    cv2.rectangle(frame, (px1 + 2, py1 + 2), (px1 + 24, py2 - 2), (170, 60, 20), cv2.FILLED)
    cv2.putText(
        frame,
        plate_text,
        (px1 + 32, py1 + 48),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.1,
        (15, 15, 15),
        3,
        cv2.LINE_AA,
    )
    return frame


def run_self_test(config: AnprConfig) -> int:
    """
    Verify models load, camera source opens (if provided), one inference executes,
    and configured sinks are writable. Writes PASS/FAIL lines to stdout.
    """
    results: list[tuple[str, bool, str]] = [("config", True, "Configuration valid")]
    engine: AlprEngine | None = None

    try:
        engine = AlprEngine.from_config(config.models)
        results.append(
            (
                "models_load",
                True,
                f"providers={engine.providers} versions={engine.model_versions}",
            )
        )
    except Exception as exc:
        results.append(("models_load", False, str(exc)))

    if engine is not None:
        try:
            test_frame = make_synthetic_plate_frame("MH12AB1234")
            t0 = time.monotonic()
            dets = engine.detect(test_frame)
            if dets:
                crop, _ = crop_with_padding(test_frame, dets[0].bounding_box.clamp(1280, 720).xyxy, 0.06, 0.08)
                ocr_res = engine.recognize(crop)
                detail = f"detections={len(dets)}, ocr={ocr_res.text if ocr_res else 'none'}"
            else:
                # Still verify OCR head on synthetic crop directly.
                ocr_res = engine.recognize(test_frame[420:488, 500:780])
                detail = f"detections=0, direct_ocr={ocr_res.text if ocr_res else 'none'}"
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            results.append(("inference", True, f"{detail} ({elapsed_ms:.1f}ms)"))
        except Exception as exc:
            results.append(("inference", False, str(exc)))
    else:
        results.append(("inference", False, "Skipped because models failed to load"))

    # Camera check.
    if config.camera.source is None:
        results.append(("camera_open", False, "No camera.source configured (pass --source)"))
    else:
        src = config.camera.source
        if is_file_source(src) and not Path(str(src)).is_file():
            results.append(("camera_open", False, f"File not found: {src}"))
        else:
            cap = None
            try:
                cap = default_capture_factory(src, config.camera)
                if not cap.isOpened():
                    results.append(("camera_open", False, f"Could not open {sanitize_url(str(src))}"))
                else:
                    ret, frame = cap.read()
                    if not ret or frame is None or frame.size == 0:
                        results.append(("camera_open", False, "Opened source but failed to read valid frame"))
                    else:
                        results.append(
                            (
                                "camera_open",
                                True,
                                f"source={sanitize_url(str(src))} shape={frame.shape[1]}x{frame.shape[0]}",
                            )
                        )
            except Exception as exc:
                results.append(("camera_open", False, str(exc)))
            finally:
                if cap is not None:
                    cap.release()

    # Sinks writability check.
    artifacts = ArtifactStore(config.storage, config.privacy)
    storage_ok = artifacts.check_writable()
    results.append(("storage_writable", storage_ok, str(config.storage.output_dir)))

    sinks = []
    try:
        sinks = build_sinks(config)
        for sink in sinks:
            ok = False
            try:
                ok = sink.self_test()
            except Exception as exc:
                results.append((f"sink:{sink.name}", False, str(exc)))
                continue
            results.append((f"sink:{sink.name}", ok, "writable" if ok else "self_test failed"))
    except Exception as exc:
        results.append(("sinks_init", False, str(exc)))
    finally:
        for sink in sinks:
            try:
                sink.close()
            except Exception:
                pass

    all_passed = True
    for name, passed, detail in results:
        status = "PASS" if passed else "FAIL"
        if not passed:
            all_passed = False
        sys.stdout.write(f"{status:<4}  {name:<20}  {detail}\n")
    sys.stdout.flush()
    return 0 if all_passed else 1


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    return float(np.percentile(np.asarray(values, dtype=np.float64), pct))


def run_bench(config: AnprConfig, num_frames: int = 50, use_source: bool = False) -> int:
    """Benchmark detector, crop quality, OCR, and validation stages (FPS + p50/p95 ms)."""
    engine = AlprEngine.from_config(config.models)
    samples: list[np.ndarray] = []

    if use_source and config.camera.source is not None:
        cap = default_capture_factory(config.camera.source, config.camera)
        if cap.isOpened():
            while len(samples) < min(num_frames, 30):
                ret, frame = cap.read()
                if not ret or frame is None or frame.size == 0:
                    break
                samples.append(frame)
            cap.release()

    if not samples:
        samples = [make_synthetic_plate_frame("MH12AB1234")]

    warmup = min(10, max(2, num_frames // 5))
    for i in range(warmup):
        frame = samples[i % len(samples)]
        dets = engine.detect(frame)
        if dets:
            clamped = dets[0].bounding_box.clamp(frame.shape[1], frame.shape[0]).xyxy
            crop, _ = crop_with_padding(frame, clamped, 0.06, 0.08)
            recognize_plate_crop(crop, compute_laplacian_variance(crop), config.pipeline, engine.recognize)

    det_times: list[float] = []
    crop_times: list[float] = []
    ocr_times: list[float] = []
    val_times: list[float] = []
    total_times: list[float] = []

    t_bench_start = time.monotonic()
    for i in range(num_frames):
        frame = samples[i % len(samples)]
        fh, fw = frame.shape[:2]

        t0 = time.perf_counter()
        dets = engine.detect(frame)
        t1 = time.perf_counter()
        det_times.append((t1 - t0) * 1000.0)

        crop_ms = 0.0
        ocr_ms = 0.0
        val_ms = 0.0

        for det in dets:
            tc0 = time.perf_counter()
            bb = det.bounding_box.clamp(fw, fh).xyxy
            crop, _ = crop_with_padding(
                frame,
                bb,
                config.pipeline.crop_pad_x_ratio,
                config.pipeline.crop_pad_y_ratio,
            )
            lap_var = compute_laplacian_variance(crop) if crop.size > 0 else 0.0
            tc1 = time.perf_counter()
            crop_ms += (tc1 - tc0) * 1000.0

            if crop.size > 0:
                to0 = time.perf_counter()
                reading = recognize_plate_crop(crop, lap_var, config.pipeline, engine.recognize)
                to1 = time.perf_counter()
                ocr_ms += (to1 - to0) * 1000.0

                if reading is not None:
                    tv0 = time.perf_counter()
                    normalize_and_validate(reading.text, config.validation)
                    tv1 = time.perf_counter()
                    val_ms += (tv1 - tv0) * 1000.0

        t_end = time.perf_counter()
        crop_times.append(crop_ms)
        ocr_times.append(ocr_ms)
        val_times.append(val_ms)
        total_times.append((t_end - t0) * 1000.0)

    wall_sec = max(1e-6, time.monotonic() - t_bench_start)
    fps = num_frames / wall_sec

    sys.stdout.write(
        f"Benchmark ({num_frames} frames, providers={engine.providers}, "
        f"models={engine.model_versions})\n"
    )
    sys.stdout.write(f"Overall Throughput: {fps:.2f} FPS (mean {statistics.mean(total_times):.2f} ms/frame)\n")
    sys.stdout.write(f"{'Stage':<18} {'p50 (ms)':>10} {'p95 (ms)':>10}\n")
    for name, vals in (
        ("detector", det_times),
        ("crop_quality", crop_times),
        ("preprocess_ocr", ocr_times),
        ("validate", val_times),
        ("end_to_end", total_times),
    ):
        sys.stdout.write(f"{name:<18} {_percentile(vals, 50):>10.2f} {_percentile(vals, 95):>10.2f}\n")
    sys.stdout.flush()
    return 0


def run_bench_adaptive(config: AnprConfig, num_frames: int = 100) -> int:
    """
    Benchmark adaptive IDLE vs ACTIVE vs always_on CPU, RSS memory, and OCR cold/warm wake latency.
    """
    engine = AlprEngine.from_config(config.models)
    proc = psutil.Process()
    empty_frame = np.full((720, 1280, 3), 85, dtype=np.uint8)
    plate_frame = make_synthetic_plate_frame("MH12AB1234")

    # Warm up models once.
    engine.detect(plate_frame)
    engine.recognize(plate_frame[420:488, 500:780])

    def _measure_cpu(fn: Callable[[int], None], n: int) -> tuple[float, float, float]:
        c0 = proc.cpu_times()
        t0 = time.perf_counter()
        for idx in range(n):
            fn(idx)
        wall = max(1e-6, time.perf_counter() - t0)
        c1 = proc.cpu_times()
        cpu_s = max(0.0, (c1.user - c0.user) + (c1.system - c0.system))
        rss_mb = float(proc.memory_info().rss) / (1024.0 * 1024.0)
        return (100.0 * cpu_s / wall), (cpu_s * 1000.0 / n), rss_mb

    gate = MotionGate(config.adaptive)
    preroll = PreRollBuffer(
        pre_roll_sec=config.adaptive.pre_roll_sec,
        max_buffer_mb=config.adaptive.max_buffer_mb,
        compression=config.adaptive.preroll_compression,
    )

    # 1. always_on empty-scene baseline (detector runs every frame at target_fps cadence equivalent).
    def _always_on_step(idx: int) -> None:
        del idx
        engine.detect(empty_frame)

    always_cpu_pct, always_ms, always_rss = _measure_cpu(_always_on_step, num_frames)

    # 2. adaptive IDLE (motion gate + pre-roll at idle_fps without ONNX).
    def _idle_step(idx: int) -> None:
        res = gate.evaluate(empty_frame, float(idx) * 0.16)
        preroll.push(
            CapturedFrame(
                frame=empty_frame,
                frame_index=idx,
                monotonic_ts=float(idx) * 0.16,
                utc_ts=datetime.now(timezone.utc),
                width=1280,
                height=720,
            ),
            downscaled_gray=res.downscaled_gray,
        )

    idle_cpu_pct, idle_ms, idle_rss = _measure_cpu(_idle_step, num_frames)

    # 3. adaptive ACTIVE (detector + OCR).
    def _active_step(idx: int) -> None:
        del idx
        dets = engine.detect(plate_frame)
        if dets:
            bb = dets[0].bounding_box.clamp(1280, 720).xyxy
            crop, _ = crop_with_padding(plate_frame, bb, 0.06, 0.08)
            recognize_plate_crop(crop, compute_laplacian_variance(crop), config.pipeline, engine.recognize)

    active_cpu_pct, active_ms, active_rss = _measure_cpu(_active_step, max(10, num_frames // 3))

    # 4. OCR unload + wake warmup measurement.
    t_warm_ocr0 = time.perf_counter()
    engine.recognize(plate_frame[420:488, 500:780])
    warm_ocr_ms = (time.perf_counter() - t_warm_ocr0) * 1000.0

    unloaded = engine.unload_ocr()
    cold_wake_ms = engine.ensure_ocr_loaded() if unloaded else warm_ocr_ms

    # Effective per-frame CPU savings scaling IDLE at idle_fps (6) vs always_on at target_fps (15):
    always_cpu_per_sec_ms = always_ms * config.pipeline.target_fps
    idle_cpu_per_sec_ms = idle_ms * config.adaptive.idle_fps
    idle_saving_pct = (
        max(0.0, 100.0 * (1.0 - idle_cpu_per_sec_ms / always_cpu_per_sec_ms))
        if always_cpu_per_sec_ms > 0
        else 0.0
    )

    sys.stdout.write(
        f"Adaptive Benchmark (providers={engine.providers}, target_fps={config.pipeline.target_fps}, "
        f"idle_fps={config.adaptive.idle_fps})\n"
    )
    sys.stdout.write(f"{'Mode':<22} {'CPU (1-core %)':>15} {'CPU ms/frame':>14} {'RSS (MB)':>10}\n")
    sys.stdout.write(f"{'always_on (empty)':<22} {always_cpu_pct:>15.1f} {always_ms:>14.2f} {always_rss:>10.1f}\n")
    sys.stdout.write(f"{'adaptive_IDLE':<22} {idle_cpu_pct:>15.1f} {idle_ms:>14.2f} {idle_rss:>10.1f}\n")
    sys.stdout.write(f"{'adaptive_ACTIVE':<22} {active_cpu_pct:>15.1f} {active_ms:>14.2f} {active_rss:>10.1f}\n")
    sys.stdout.write(
        f"IDLE CPU saving vs always_on (paced {config.adaptive.idle_fps} "
        f"vs {config.pipeline.target_fps} FPS): {idle_saving_pct:.1f}%\n"
    )
    sys.stdout.write(f"OCR wake latency: warm={warm_ocr_ms:.2f}ms, after_unload={cold_wake_ms:.2f}ms\n")
    sys.stdout.flush()
    return 0


def levenshtein_ops(truth: str, pred: str) -> tuple[int, list[tuple[str, str]]]:
    """
    Compute Levenshtein edit distance and character-level substitution/deletion/insertion
    confusion pairs (gt_char, pred_char).
    """
    m, n = len(truth), len(pred)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m + 1):
        dp[i][0] = i
    for j in range(n + 1):
        dp[0][j] = j

    for i in range(1, m + 1):
        for j in range(1, n + 1):
            cost = 0 if truth[i - 1] == pred[j - 1] else 1
            dp[i][j] = min(
                dp[i - 1][j] + 1,
                dp[i][j - 1] + 1,
                dp[i - 1][j - 1] + cost,
            )

    # Backtrace confusion pairs.
    confusions: list[tuple[str, str]] = []
    i, j = m, n
    while i > 0 or j > 0:
        if i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] and truth[i - 1] == pred[j - 1]:
            i -= 1
            j -= 1
        elif i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + 1:
            confusions.append((truth[i - 1], pred[j - 1]))
            i -= 1
            j -= 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            confusions.append((truth[i - 1], "<DEL>"))
            i -= 1
        else:
            confusions.append(("<INS>", pred[j - 1]))
            j -= 1
    confusions.reverse()
    return dp[m][n], confusions


@dataclass(frozen=True)
class EvalMetrics:
    """Summary metrics from evaluating labelled images."""

    total: int
    detected: int
    exact_matches: int
    valid_format_count: int
    total_gt_chars: int
    total_edits: int
    exact_accuracy: float
    cer: float
    confusions: Counter[tuple[str, str]]


def evaluate_predictions(pairs: list[tuple[str, str, bool]]) -> EvalMetrics:
    """Compute exact-match accuracy, CER, and confusion matrix from (gt, pred, valid_format)."""
    total = len(pairs)
    detected = sum(1 for _, pred, _ in pairs if pred)
    exact = sum(1 for gt, pred, _ in pairs if gt == pred)
    valid_cnt = sum(1 for _, _, vf in pairs if vf)
    total_chars = sum(len(gt) for gt, _, _ in pairs)
    total_edits = 0
    confusions: Counter[tuple[str, str]] = Counter()

    for gt, pred, _ in pairs:
        dist, ops = levenshtein_ops(gt, pred)
        total_edits += dist
        for pair in ops:
            confusions[pair] += 1

    exact_acc = (exact / total) if total > 0 else 0.0
    cer = (total_edits / total_chars) if total_chars > 0 else 0.0
    return EvalMetrics(
        total=total,
        detected=detected,
        exact_matches=exact,
        valid_format_count=valid_cnt,
        total_gt_chars=total_chars,
        total_edits=total_edits,
        exact_accuracy=exact_acc,
        cer=cer,
        confusions=confusions,
    )


def run_eval(config: AnprConfig, folder: Path, cropped_fallback: bool = False) -> int:
    """Evaluate pipeline accuracy against a folder of images named <PLATE>.<ext>."""
    if not folder.is_dir():
        LOGGER.error("Evaluation folder does not exist: %s", folder)
        return 2

    image_paths = sorted(
        p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in _IMAGE_EXTENSIONS
    )
    if not image_paths:
        LOGGER.error("No images found in evaluation folder: %s", folder)
        return 2

    engine = AlprEngine.from_config(config.models)
    records: list[tuple[str, str, bool]] = []
    mismatches: list[tuple[str, str, str]] = []

    for img_path in image_paths:
        gt = strip_plate_text(img_path.stem.split("__")[0])
        img = cv2.imread(str(img_path))
        if img is None or img.size == 0:
            LOGGER.warning("Skipping unreadable eval image: %s", img_path)
            continue

        fh, fw = img.shape[:2]
        dets = engine.detect(img)
        pred_plate = ""
        valid_fmt = False

        if dets:
            best_det = max(dets, key=lambda d: d.confidence)
            bb = best_det.bounding_box.clamp(fw, fh).xyxy
            crop, _ = crop_with_padding(
                img,
                bb,
                config.pipeline.crop_pad_x_ratio,
                config.pipeline.crop_pad_y_ratio,
            )
        elif cropped_fallback:
            crop = img
        else:
            crop = np.empty((0, 0, 3), dtype=np.uint8)

        if crop.size > 0:
            lap_var = compute_laplacian_variance(crop)
            reading = recognize_plate_crop(crop, lap_var, config.pipeline, engine.recognize)
            if reading is not None:
                val = normalize_and_validate(reading.text, config.validation)
                pred_plate = val.plate
                valid_fmt = val.valid_format

        records.append((gt, pred_plate, valid_fmt))
        if pred_plate != gt:
            mismatches.append((img_path.name, gt, pred_plate or "<NONE>"))

    metrics = evaluate_predictions(records)
    sys.stdout.write(f"Evaluation folder: {folder}\n")
    sys.stdout.write(f"Images evaluated:  {metrics.total}\n")
    sys.stdout.write(f"Plates detected:   {metrics.detected}/{metrics.total}\n")
    sys.stdout.write(f"Valid format:      {metrics.valid_format_count}/{metrics.total}\n")
    sys.stdout.write(
        f"Exact-match acc:   {metrics.exact_accuracy * 100:.2f}% ({metrics.exact_matches}/{metrics.total})\n"
    )
    sys.stdout.write(
        f"Char error rate:   {metrics.cer * 100:.2f}% "
        f"({metrics.total_edits} edits / {metrics.total_gt_chars} chars)\n"
    )

    if metrics.confusions:
        sys.stdout.write("\nConfusion Matrix (truth -> predicted : count):\n")
        for (gt_ch, pred_ch), cnt in metrics.confusions.most_common(25):
            sys.stdout.write(f"  {gt_ch:>5} -> {pred_ch:<5} : {cnt}\n")

    if mismatches:
        sys.stdout.write("\nSample Mismatches (up to 20):\n")
        for fname, gt, pred in mismatches[:20]:
            sys.stdout.write(f"  {fname}: truth={gt} pred={pred}\n")

    sys.stdout.flush()
    return 0
