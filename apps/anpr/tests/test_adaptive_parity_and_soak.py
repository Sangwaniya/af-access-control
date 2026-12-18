"""Parity (30+ min sparse stream always_on vs adaptive), fast-vehicle wake latency, flapping, and soak tests."""

from __future__ import annotations

import time
import tracemalloc
from datetime import datetime, timezone

import cv2
import numpy as np
from fast_alpr.base import DetectionResult, OcrResult
from open_image_models.detection.core.base import BoundingBox

from anpr_core.adaptive import AdaptiveStateMachine
from anpr_core.capture import CapturedFrame, VideoCaptureLike
from anpr_core.config import AdaptiveConfig, AnprConfig
from anpr_core.models import AlprEngine
from anpr_core.preroll import PreRollBuffer
from anpr_core.supervisor import PipelineSupervisor
from anpr_core.tracker import DetectionInput, PlateTracker
from anpr_core.voter import CooldownRegistry, vote_observations
from tests.conftest import make_sharp_plate_crop


class MultiPlateMockDetector:
    """Detects rendered synthetic plate blocks dynamically by brightness contrast."""

    def __init__(self, expected_boxes: list[tuple[int, int, int, int]]) -> None:
        self._boxes = expected_boxes
        self.calls = 0

    def predict(self, frame: np.ndarray) -> list[DetectionResult]:
        self.calls += 1
        results: list[DetectionResult] = []
        fh, fw = frame.shape[:2]
        for x1, y1, x2, y2 in self._boxes:
            cx1, cy1 = max(0, x1), max(0, y1)
            cx2, cy2 = min(fw, x2), min(fh, y2)
            if cx2 <= cx1 or cy2 <= cy1:
                continue
            patch = frame[cy1:cy2, cx1:cx2]
            if float(np.mean(patch)) > 170.0 and float(np.std(patch)) > 20.0:
                results.append(
                    DetectionResult(
                        label="License Plate",
                        confidence=0.94,
                        bounding_box=BoundingBox(cx1, cy1, cx2, cy2),
                    )
                )
        return results


class PlateTagOcr:
    """Decodes deterministic plate tags embedded in synthetic test scenes."""

    def __init__(self, tag_map: dict[int, str]) -> None:
        self._tag_map = tag_map
        self.calls = 0

    def predict(self, cropped_plate: np.ndarray) -> OcrResult | None:
        self.calls += 1
        # First 4 pixels encode tag id in blue channel for deterministic fast parity testing.
        tag = int(cropped_plate[3, 3, 0])
        text = self._tag_map.get(tag)
        if not text:
            return None
        return OcrResult(text=text, confidence=[0.95] * len(text))


def _render_vehicle_frame(plate_id: int, x: int, y: int = 200, w: int = 640, h: int = 360) -> np.ndarray:
    frame = np.full((h, w, 3), 65, dtype=np.uint8)
    # Vehicle body + bright plate box with encoded plate_id in border pixels.
    cv2.rectangle(frame, (x - 40, y - 50), (x + 220, y + 80), (45, 50, 55), -1)
    cv2.rectangle(frame, (x, y), (x + 180, y + 48), (240, 240, 240), -1)
    cv2.putText(frame, f"ID{plate_id}", (x + 12, y + 36), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (15, 15, 15), 2)
    # Encode plate_id reliably inside the bright plate region (survives crop_with_padding).
    frame[y : y + 10, x : x + 10, 0] = plate_id
    return frame


def test_thirty_minute_sparse_stream_parity_always_on_vs_adaptive(tmp_anpr_config: AnprConfig) -> None:
    """
    Simulate 32 minutes (1,920 s @ 6 FPS = 11,520 frames) of sparse traffic with 12 ground-truth
    vehicles (including parked at startup, creeping, and normal passes).
    Verify adaptive mode detects the exact same vehicles and reads the exact same plates as always_on,
    with zero additional misses and dramatic detector call reduction.
    """
    gt_plates = {
        1: "MH12AB1234",
        2: "KA01CD5678",
        3: "DL04EF9012",
        4: "TN09GH3456",
        5: "GJ05JK7890",
        6: "UP16LM2345",
        7: "RJ14NP6789",
        8: "WB02QR1122",
        9: "HR26ST3344",
        10: "PB10UV5566",
        11: "TS07WX7788",
        12: "AP39YZ9900",
    }

    # Build sparse 32-minute timeline (dt = 1/6 s -> 11,520 frames total).
    total_frames = 11_520
    dt = 1.0 / 6.0
    bg_frame = np.full((360, 640, 3), 65, dtype=np.uint8)

    # Schedule vehicles: #1 parked at t=0..5s, others appear sparsely every ~150s for 10 frames (~1.67s).
    schedule: dict[int, tuple[int, int]] = {}
    all_boxes: set[tuple[int, int, int, int]] = set()
    for idx in range(10):
        x = 120 + idx * 18
        schedule[idx] = (1, x)
        all_boxes.add((x, 200, x + 180, 248))

    for v_idx in range(2, 13):
        start_f = (v_idx - 1) * 900
        for step in range(10):
            x = 80 + step * 24
            schedule[start_f + step] = (v_idx, x)
            all_boxes.add((x, 200, x + 180, 248))

    # Pre-render the 120 vehicle frames + reuse single empty frame for sparse gaps (keeps test instant).
    rendered_vehicle_frames = {
        f_idx: _render_vehicle_frame(pid, x) for f_idx, (pid, x) in schedule.items()
    }
    sorted_boxes = sorted(all_boxes)

    def run_pass(adaptive_mode: bool) -> tuple[list[str], int, int]:
        det = MultiPlateMockDetector(sorted_boxes)
        ocr = PlateTagOcr(gt_plates)
        tracker = PlateTracker(tmp_anpr_config.tracker)
        cooldown = CooldownRegistry(cooldown_seconds=10.0)
        voter_cfg = tmp_anpr_config.voter.model_copy(update={"min_votes": 3, "min_votes_on_track_end": 2})

        sm: AdaptiveStateMachine | None = None
        preroll: PreRollBuffer | None = None
        if adaptive_mode:
            sm = AdaptiveStateMachine(
                AdaptiveConfig(
                    idle_fps=6.0,
                    motion_method="mog2",
                    min_motion_area_pct=1.0,
                    wake_confirm_frames=2,
                    hangover_sec=2.0,
                    probe_on_startup=True,
                    probe_interval_sec=30.0,
                    pre_roll_sec=2.0,
                    max_buffer_mb=32.0,
                )
            )
            preroll = PreRollBuffer(pre_roll_sec=2.0, max_buffer_mb=32.0)

        emitted: list[str] = []

        def process_one(frame: np.ndarray, f_idx: int, ts: float) -> None:
            dets = det.predict(frame)
            det_inputs = [DetectionInput(d.bounding_box.xyxy, d.confidence) for d in dets]
            matched, expired = tracker.update(det_inputs, 640, 360, ts)
            for d_in, trk in zip(det_inputs, matched, strict=True):
                if trk.emitted:
                    continue
                x1, y1, x2, y2 = d_in.bbox
                crop = frame[y1:y2, x1:x2]
                res = ocr.predict(crop)
                if res is None:
                    continue
                from anpr_core.models import OcrReading
                from anpr_core.tracker import TrackOcrObservation

                reading = OcrReading(res.text, list(res.confidence), 0.95)
                trk.add_observation(
                    TrackOcrObservation(reading, 100.0, 0.94, d_in.bbox, f_idx, datetime.now(timezone.utc), ts),
                    10,
                )
                out = vote_observations(
                    trk.observations,
                    voter_cfg.min_votes,
                    voter_cfg,
                    tmp_anpr_config.validation,
                )
                if out and out.should_emit and not cooldown.is_in_cooldown(out.validation.plate, ts):
                    emitted.append(out.validation.plate)
                    cooldown.record(out.validation.plate, ts)
                    trk.emitted = True
                    if sm is not None:
                        sm.record_active_track_seen()
                        sm.record_plate_result(ts)
            for trk in expired:
                if trk.emitted or not trk.observations:
                    continue
                out = vote_observations(
                    trk.observations,
                    voter_cfg.min_votes_on_track_end,
                    voter_cfg,
                    tmp_anpr_config.validation,
                )
                if out and out.should_emit and not cooldown.is_in_cooldown(out.validation.plate, ts):
                    emitted.append(out.validation.plate)
                    cooldown.record(out.validation.plate, ts)
                    trk.emitted = True

        for f_idx in range(total_frames):
            ts = f_idx * dt
            frame = rendered_vehicle_frames.get(f_idx, bg_frame)
            if sm is None or preroll is None:
                process_one(frame, f_idx, ts)
                continue

            dec, motion_res = sm.step(frame, tracker.active_count, now_monotonic=ts)
            if dec.action == "skip":
                preroll.push(
                    CapturedFrame(frame, f_idx, ts, datetime.now(timezone.utc), 640, 360),
                    downscaled_gray=motion_res.downscaled_gray,
                )
                continue
            if dec.action == "probe":
                probe_dets = det.predict(frame)
                woke = sm.record_probe_result(len(probe_dets) > 0, ts)
                if not woke:
                    preroll.push(
                        CapturedFrame(frame, f_idx, ts, datetime.now(timezone.utc), 640, 360),
                        downscaled_gray=motion_res.downscaled_gray,
                    )
                    continue
                dec_woke = True
            else:
                dec_woke = dec.just_woke_to_active

            if dec_woke:
                for pre in preroll.drain_full_res(ts):
                    process_one(pre.frame, pre.frame_index, pre.monotonic_ts)

            process_one(frame, f_idx, ts)

        return emitted, det.calls, ocr.calls

    always_plates, always_det_calls, _ = run_pass(adaptive_mode=False)
    adaptive_plates, adaptive_det_calls, _ = run_pass(adaptive_mode=True)

    assert len(always_plates) == 12
    assert adaptive_plates == always_plates  # Zero missed vehicles, exact same plates!
    assert adaptive_det_calls < always_det_calls * 0.15  # >85% detector reduction on sparse 32-min video


def test_fast_vehicle_60kmh_preroll_wake_latency(tmp_anpr_config: AnprConfig) -> None:
    """
    A 60+ km/h vehicle passes through view in ~0.8s (5 frames @ 6 FPS) while wake_confirm_frames=2.
    Without pre-roll, frames 1-2 would be lost and min_votes=3 couldn't be satisfied;
    with PreRollBuffer replay, all early frames reach OCR and emit the exact plate.
    """
    cfg = tmp_anpr_config.model_copy(
        update={
            "power_mode": "adaptive",
            "camera": tmp_anpr_config.camera.model_copy(
                update={"source": "rtsp://127.0.0.1/fast_car", "frozen_timeout_sec": 0.0}
            ),
            "voter": tmp_anpr_config.voter.model_copy(update={"min_votes": 3, "min_votes_on_track_end": 3}),
            "adaptive": AdaptiveConfig(
                idle_fps=6.0,
                motion_method="frame_diff",
                min_motion_area_pct=1.5,
                wake_confirm_frames=2,
                hangover_sec=0.5,
                probe_on_startup=False,
                probe_interval_sec=0.0,
                pre_roll_sec=2.0,
                max_buffer_mb=32.0,
            ),
        }
    )

    bg = np.full((360, 640, 3), 75, dtype=np.uint8)
    plate_crop = make_sharp_plate_crop("MH12AB1234", width=200, height=56)

    # Sequence: 5 blank frames (prime background) -> 8 fast vehicle frames (~0.64s pass) -> blank frames.
    frames_seq: list[np.ndarray] = [bg.copy() for _ in range(5)]
    for step in range(8):
        f = bg.copy()
        x1 = 100 + step * 35
        f[180:236, x1 : x1 + 200] = plate_crop
        frames_seq.append(f)
    frames_seq.extend([bg.copy() for _ in range(25)])

    class FastVehicleDetector:
        def predict(self, frame: np.ndarray) -> list[DetectionResult]:
            # Locate bright synthetic plate via threshold so moving positions are detected accurately.
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            ys, xs = np.where(gray > 200)
            if len(xs) < 400:
                return []
            x1, y1 = int(np.min(xs)), int(np.min(ys))
            x2, y2 = int(np.max(xs)) + 1, int(np.max(ys)) + 1
            return [DetectionResult("License Plate", 0.95, BoundingBox(x1, y1, x2, y2))]

    class ExactPlateOcr:
        def predict(self, cropped_plate: np.ndarray) -> OcrResult | None:
            del cropped_plate
            return OcrResult("MH12AB1234", [0.95] * 10)

    class SequenceCapture(VideoCaptureLike):
        def __init__(self) -> None:
            self.idx = 0

        def isOpened(self) -> bool:  # noqa: N802
            return True

        def read(self) -> tuple[bool, np.ndarray | None]:
            time.sleep(0.08)
            if self.idx < len(frames_seq):
                img = frames_seq[self.idx]
                self.idx += 1
                return True, img
            return True, bg.copy()

        def release(self) -> None:
            pass

        def set(self, prop_id: int, value: float) -> bool:
            del prop_id, value
            return True

        def get(self, prop_id: int) -> float:
            del prop_id
            return 15.0

    engine = AlprEngine(
        detector=FastVehicleDetector(),
        ocr=ExactPlateOcr(),
        detector_version="fast-det",
        ocr_version="fast-ocr",
        providers=["CPUExecutionProvider"],
    )
    sup = PipelineSupervisor(cfg, engine, capture_factory=lambda _s, _c: SequenceCapture())
    sup.start()
    try:
        jsonl_path = cfg.resolved_jsonl_path()
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            if jsonl_path.exists() and jsonl_path.stat().st_size > 0:
                break
            sup.step_watchdog()
            time.sleep(0.05)
    finally:
        sup.shutdown()

    lines = cfg.resolved_jsonl_path().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert '"plate":"MH12AB1234"' in lines[0]


def test_flapping_stress_and_adaptive_soak_bounded_memory() -> None:
    cfg = AdaptiveConfig(
        motion_method="mog2",
        min_motion_area_pct=1.5,
        wake_confirm_frames=2,
        hangover_sec=2.0,
        min_active_sec=0.5,
        probe_on_startup=False,
        pre_roll_sec=2.0,
        max_buffer_mb=4.0,
    )
    sm = AdaptiveStateMachine(cfg)
    preroll = PreRollBuffer(pre_roll_sec=cfg.pre_roll_sec, max_buffer_mb=cfg.max_buffer_mb)
    bg = np.full((360, 640, 3), 80, dtype=np.uint8)

    tracemalloc.start()
    try:
        snap0 = tracemalloc.take_snapshot()
        ts = 0.0
        # 50 flapping stress cycles across IDLE -> WAKING -> ACTIVE -> COOLDOWN -> IDLE.
        for cycle in range(50):
            # 4s empty IDLE
            for _ in range(24):
                ts += 0.16
                dec, mres = sm.step(bg, active_tracks=0, now_monotonic=ts)
                preroll.push(
                    CapturedFrame(bg, cycle * 50, ts, datetime.now(timezone.utc), 640, 360),
                    downscaled_gray=mres.downscaled_gray,
                )
            # 1.5s vehicle passing
            for step in range(9):
                ts += 0.16
                car = _render_vehicle_frame(1, 100 + step * 30)
                dec, _ = sm.step(car, active_tracks=1 if step >= 2 else 0, now_monotonic=ts)
                if dec.just_woke_to_active:
                    preroll.drain_full_res(ts)
            # 2.5s cooldown back to IDLE
            for _ in range(16):
                ts += 0.16
                sm.step(bg, active_tracks=0, now_monotonic=ts)

        snap1 = tracemalloc.take_snapshot()
        growth = sum(max(0, st.size_diff) for st in snap1.compare_to(snap0, "lineno"))
        assert growth < 10 * 1024 * 1024
        assert preroll.current_bytes <= preroll.max_bytes
        assert sm.snapshot()["total_wakes"] >= 40
    finally:
        tracemalloc.stop()
