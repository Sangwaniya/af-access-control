"""Pipeline orchestration, inference worker, heartbeat, health endpoint, watchdog, and shutdown."""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
from open_image_models.detection.core.base import BoundingBox, DetectionResult

from anpr_core.adaptive import AdaptiveState, AdaptiveStateMachine, ExternalTriggerWatcher
from anpr_core.artifacts import ArtifactStore, sanitize_event_privacy
from anpr_core.capture import (
    CapturedFrame,
    CaptureThread,
    LatestFrameBuffer,
    VideoCaptureLike,
    default_capture_factory,
    is_file_source,
)
from anpr_core.config import AnprConfig, CameraConfig
from anpr_core.models import AlprEngine, SecondGateDetector
from anpr_core.motion import MotionResult, compute_motion_outside_boxes, compute_roi_bbox
from anpr_core.preprocess import crop_with_padding, evaluate_crop_quality, recognize_plate_crop
from anpr_core.preroll import PreRollBuffer
from anpr_core.sinks import PendingEvent, SinkDispatcher
from anpr_core.tracker import BBox, CropSample, DetectionInput, PlateTrack, PlateTracker, TrackOcrObservation
from anpr_core.vehicle_lookup import apply_vehicle_info_to_event, get_cached_vehicle_summary
from anpr_core.voter import CooldownRegistry, VoteOutcome, vote_observations

LOGGER = logging.getLogger(__name__)


@dataclass
class OverlayBox:
    """Visual overlay payload for --show GUI mode."""

    bbox: BBox
    track_id: int
    label: str
    confidence: float
    valid_format: bool


@dataclass
class DisplaySnapshot:
    """Latest annotated frame pushed from InferenceWorker for --show / LiveFrameHub display."""

    frame_bgr: np.ndarray
    fps: float
    latency_ms: float
    paused: bool
    overlays: list[OverlayBox] = field(default_factory=list)
    adaptive_state: str | None = None
    motion_pct: float = 0.0


class LatestDisplaySlot:
    """Capacity-1 slot passing annotated frames to the main GUI thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._item: DisplaySnapshot | None = None

    def put(self, snap: DisplaySnapshot) -> None:
        """Overwrite latest display snapshot."""
        with self._lock:
            self._item = snap

    def pop(self) -> DisplaySnapshot | None:
        """Pop latest display snapshot if available."""
        with self._lock:
            item = self._item
            self._item = None
            return item


@dataclass
class InferenceMetrics:
    """Thread-safe performance and recognition telemetry."""

    frames_processed: int = 0
    frames_skipped_adaptive: int = 0
    plates_detected: int = 0
    events_emitted: int = 0
    low_confidence_events: int = 0
    cooldown_suppressed: int = 0
    static_dropped: int = 0
    active_tracks: int = 0
    ema_latency_ms: float = 0.0
    last_processed_monotonic: float = 0.0


class InferenceWorker(threading.Thread):
    """
    Consumes latest frames, runs plate detection + tracking + quality-gated OCR +
    temporal voting, and submits finalized events to SinkDispatcher.
    """

    def __init__(
        self,
        config: AnprConfig,
        engine: AlprEngine,
        frame_buffer: LatestFrameBuffer,
        dispatcher: SinkDispatcher,
        stop_event: threading.Event,
        pause_event: threading.Event | None = None,
        display_slot: LatestDisplaySlot | None = None,
        clock: Callable[[], float] = time.monotonic,
        adaptive_sm: AdaptiveStateMachine | None = None,
        preroll: PreRollBuffer | None = None,
        drain_pyav_fn: Callable[[], list[CapturedFrame]] | None = None,
        frame_hub: Any | None = None,
        on_presence_refresh: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__(name=f"inference-{config.camera.camera_id}", daemon=True)
        self._cfg = config
        self._cfg_lock = threading.Lock()
        self._engine = engine
        self._buffer = frame_buffer
        self._dispatcher = dispatcher
        self._stop_event = stop_event
        self._pause_event = pause_event
        self._display_slot = display_slot
        self._frame_hub = frame_hub
        self._on_presence_refresh = on_presence_refresh
        self._clock = clock
        self._adaptive_sm = adaptive_sm
        self._preroll = preroll
        self._drain_pyav_fn = drain_pyav_fn

        self._tracker = PlateTracker(config.tracker)
        self._cooldown = CooldownRegistry(self._compute_effective_cooldown(config))
        self._cached_events: dict[str, dict[str, Any]] = {}
        self._last_refresh_ts: dict[str, float] = {}
        self._metrics_lock = threading.Lock()
        self._latencies_ms: deque[float] = deque(maxlen=256)
        self.metrics = InferenceMetrics(last_processed_monotonic=clock())
        self.fatal_error: BaseException | None = None
        self.eof_completed = threading.Event()
        self._last_static_warn_track_ids: set[int] = set()
        self._last_new_track_ts = clock()
        self._last_detector_ts = 0.0
        self._last_track_count = 0

    @staticmethod
    def _compute_effective_cooldown(config: AnprConfig) -> float:
        base_cd = float(config.voter.cooldown_seconds)
        if base_cd <= 0.0:
            return 0.0
        if config.vehicle_lookup.enabled and config.vehicle_lookup.event_url:
            return max(base_cd, float(config.vehicle_lookup.presence_cache_sec))
        return base_cd

    def update_config(self, new_config: AnprConfig) -> None:
        """Hot-reload inference worker configuration safely."""
        with self._cfg_lock:
            self._cfg = new_config

    def _publish_live_frame(
        self,
        frame_bgr: np.ndarray,
        overlays: list[OverlayBox],
        fps: float,
        latency_ms: float,
        adaptive_state: str | None,
        motion_pct: float = 0.0,
    ) -> None:
        paused = bool(self._pause_event is not None and self._pause_event.is_set())
        if self._display_slot is not None:
            self._display_slot.put(
                DisplaySnapshot(
                    frame_bgr=frame_bgr,
                    fps=fps,
                    latency_ms=latency_ms,
                    paused=paused,
                    overlays=overlays,
                    adaptive_state=adaptive_state,
                    motion_pct=motion_pct,
                )
            )
        if self._frame_hub is not None:
            with self._cfg_lock:
                cam_id = self._cfg.camera.camera_id
                direction = self._cfg.camera.direction
            parts = [cam_id]
            if direction != "AUTO":
                parts.append(direction)
            if adaptive_state:
                parts.append(f"{adaptive_state} {motion_pct:.1f}%")
            else:
                parts.append("LIVE")
            self._frame_hub.publish_frame(
                frame_bgr,
                overlays=overlays,
                fps=fps,
                latency_ms=latency_ms,
                status_label=" | ".join(parts),
            )

    def _maybe_refresh_presence(self, dedup_key: str, plate_plain: str, now_monotonic: float) -> None:
        if self._on_presence_refresh is None or not plate_plain:
            return
        with self._cfg_lock:
            cfg = self._cfg
        interval = max(0.5, float(cfg.vehicle_lookup.display_refresh_interval_sec))
        last_ts = self._last_refresh_ts.get(dedup_key, 0.0)
        if (now_monotonic - last_ts) < interval:
            return
        base_ev = self._cached_events.get(dedup_key)
        if base_ev is None:
            return
        refresh = dict(base_ev)
        refresh["ts_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        refresh["presence_refresh"] = True
        refresh["backend_from_cache"] = True
        if "vehicle_info" not in refresh and cfg.vehicle_lookup.enabled:
            cached_summary = get_cached_vehicle_summary(
                plate_plain,
                cfg.vehicle_lookup,
                gate_id=str(refresh.get("gate_id") or cfg.vehicle_lookup.gate_id),
                camera_id=str(refresh.get("camera_id") or cfg.camera.camera_id),
                direction=str(refresh.get("direction") or cfg.camera.direction),
            )
            if cached_summary is not None:
                apply_vehicle_info_to_event(refresh, cached_summary)
                self._cached_events[dedup_key] = dict(refresh)
        self._last_refresh_ts[dedup_key] = now_monotonic
        try:
            self._on_presence_refresh(refresh)
        except Exception as exc:
            LOGGER.debug("Presence refresh hook failed: %s", exc)

    def snapshot_metrics(self) -> tuple[InferenceMetrics, float, float]:
        """Return (metrics_copy, p50_ms, p95_ms)."""
        with self._metrics_lock:
            copy = InferenceMetrics(**vars(self.metrics))
            lats = list(self._latencies_ms)
        if not lats:
            return copy, 0.0, 0.0
        arr = np.asarray(lats, dtype=np.float64)
        return copy, float(np.percentile(arr, 50)), float(np.percentile(arr, 95))

    def _update_metrics(self, **kwargs: object) -> None:
        with self._metrics_lock:
            for k, v in kwargs.items():
                setattr(self.metrics, k, v)

    def _inc_metric(self, name: str, delta: int = 1) -> None:
        with self._metrics_lock:
            setattr(self.metrics, name, getattr(self.metrics, name) + delta)

    def run(self) -> None:
        """Main inference loop draining latest frames until stop or EOF."""
        try:
            self._run_loop()
        except BaseException as exc:
            self.fatal_error = exc
            LOGGER.exception("InferenceWorker crashed unexpectedly: %s", exc)

    def _run_loop(self) -> None:
        skip_budget = 0
        last_tick = self._clock()
        fps_ema = 0.0

        while not self._stop_event.is_set():
            with self._cfg_lock:
                cfg = self._cfg
            target_interval = 1.0 / max(0.1, cfg.pipeline.target_fps)

            if self._pause_event is not None and self._pause_event.is_set():
                time.sleep(0.05)
                continue

            if self._buffer.is_eof:
                self._flush_tracks(self._tracker.flush_all(), self._clock())
                self.eof_completed.set()
                break

            captured = self._buffer.get(timeout_sec=0.1)
            if captured is None:
                continue

            if captured.resolution_changed:
                LOGGER.info("Expiring %d tracks due to mid-stream resolution change", self._tracker.active_count)
                self._flush_tracks(self._tracker.flush_all(), captured.monotonic_ts)

            # Adaptive mode state gate: runs cheap ROI motion in IDLE, confirms WAKING, replays pre-roll.
            motion_res: MotionResult | None = None
            adaptive_state_label: str | None = None
            motion_pct_val = 0.0
            if self._adaptive_sm is not None:
                now_step = self._clock()
                decision, motion_res = self._adaptive_sm.step(
                    captured.frame,
                    self._tracker.active_count,
                    now_step,
                )
                adaptive_state_label = decision.state.value
                motion_pct_val = float(decision.motion_pct)

                if decision.action == "skip":
                    if (
                        cfg.adaptive.idle_unload_minutes > 0
                        and decision.state == AdaptiveState.IDLE
                        and self._adaptive_sm.time_in_state_sec >= cfg.adaptive.idle_unload_minutes * 60.0
                    ):
                        self._engine.unload_ocr()

                    self._publish_live_frame(
                        captured.frame,
                        overlays=[],
                        fps=fps_ema,
                        latency_ms=0.0,
                        adaptive_state=adaptive_state_label,
                        motion_pct=motion_pct_val,
                    )
                    if (
                        decision.state == AdaptiveState.IDLE
                        and (not is_file_source(cfg.camera.source or "") or cfg.camera.file_realtime_pacing)
                    ):
                        idle_interval = 1.0 / max(0.5, cfg.adaptive.idle_fps)
                        elapsed_idle = self._clock() - now_step
                        if elapsed_idle < idle_interval:
                            self._stop_event.wait(timeout=idle_interval - elapsed_idle)
                    continue

                if decision.action == "probe":
                    probe_dets = self._detect_for_frame(captured.frame, cfg)
                    woke = self._adaptive_sm.record_probe_result(len(probe_dets) > 0, self._clock())
                    if not woke:
                        self._publish_live_frame(
                            captured.frame,
                            overlays=[],
                            fps=fps_ema,
                            latency_ms=0.0,
                            adaptive_state=self._adaptive_sm.state.value,
                            motion_pct=motion_pct_val,
                        )
                        if not is_file_source(cfg.camera.source or "") or cfg.camera.file_realtime_pacing:
                            idle_interval = 1.0 / max(0.5, cfg.adaptive.idle_fps)
                            elapsed_idle = self._clock() - now_step
                            if elapsed_idle < idle_interval:
                                self._stop_event.wait(timeout=idle_interval - elapsed_idle)
                        continue
                    adaptive_state_label = AdaptiveState.ACTIVE.value

                if decision.just_woke_to_active or (
                    decision.action == "probe" and adaptive_state_label == "ACTIVE"
                ):
                    if not self._engine.is_ocr_loaded:
                        warmup_ms = self._engine.ensure_ocr_loaded()
                        self._adaptive_sm.telemetry.record_ocr_warmup(warmup_ms)
                    skip_budget = 0
                    self._replay_preroll(captured.frame_index, cfg)

            if skip_budget > 0:
                skip_budget -= 1
                self._inc_metric("frames_skipped_adaptive")
                continue

            t0 = self._clock()
            self._process_frame(
                captured.frame,
                captured.frame_index,
                captured.utc_ts,
                captured.monotonic_ts,
                motion_res=motion_res,
                cfg_override=cfg,
            )
            t1 = self._clock()

            latency_ms = (t1 - t0) * 1000.0
            with self._metrics_lock:
                self._latencies_ms.append(latency_ms)
                prev_ema = self.metrics.ema_latency_ms
                ema = latency_ms if prev_ema <= 0.0 else (0.2 * latency_ms + 0.8 * prev_ema)
                self.metrics.ema_latency_ms = ema
                self.metrics.frames_processed += 1
                self.metrics.active_tracks = self._tracker.active_count
                self.metrics.last_processed_monotonic = t1

            dt = max(1e-4, t1 - last_tick)
            inst_fps = 1.0 / dt
            fps_ema = inst_fps if fps_ema <= 0.0 else (0.2 * inst_fps + 0.8 * fps_ema)
            last_tick = t1

            overlays = self._build_overlays()
            self._publish_live_frame(
                captured.frame,
                overlays=overlays,
                fps=fps_ema,
                latency_ms=latency_ms,
                adaptive_state=adaptive_state_label,
                motion_pct=motion_pct_val,
            )

            # Adaptive frame skipping under CPU/GPU overload.
            if ema > cfg.pipeline.max_latency_ms and cfg.pipeline.max_adaptive_skip > 0:
                overload_ratio = ema / cfg.pipeline.max_latency_ms
                skip_budget = min(cfg.pipeline.max_adaptive_skip, max(1, int(overload_ratio) - 1))

            # Pace to target_fps when running faster than requested rate.
            elapsed = self._clock() - t0
            if elapsed < target_interval:
                self._stop_event.wait(timeout=target_interval - elapsed)

        if self._stop_event.is_set():
            self._flush_tracks(self._tracker.flush_all(), self._clock())

    def _replay_preroll(self, current_frame_index: int, cfg: AnprConfig) -> None:
        """Replay pre-roll frames chronologically on wake without adaptive skipping."""
        replay_frames: list[CapturedFrame] = []
        if self._drain_pyav_fn is not None:
            replay_frames.extend(self._drain_pyav_fn())
        if self._preroll is not None:
            replay_frames.extend(self._preroll.drain_full_res(self._clock()))

        if not replay_frames:
            return
        replay_frames.sort(key=lambda item: item.monotonic_ts)
        LOGGER.info("Replaying %d pre-roll frame(s) on wake", len(replay_frames))
        for item in replay_frames:
            if item.frame_index == current_frame_index and not item.is_substream:
                continue
            self._process_frame(
                item.frame,
                item.frame_index,
                item.utc_ts,
                item.monotonic_ts,
                cfg_override=cfg,
            )

    def _detect_for_frame(self, frame: np.ndarray, cfg: AnprConfig) -> list[DetectionResult]:
        """Run plate detector on full frame or cropped lane ROI in adaptive mode."""
        fh, fw = frame.shape[:2]
        if self._adaptive_sm is not None and cfg.adaptive.active_crop_to_roi:
            roi_box = compute_roi_bbox(
                fw,
                fh,
                cfg.adaptive.roi_polygon,
                cfg.adaptive.roi_crop_margin_ratio,
            )
            if roi_box is not None:
                rx1, ry1, rx2, ry2 = roi_box
                sub = frame[ry1:ry2, rx1:rx2]
                dets = self._engine.detect(sub)
                shifted: list[DetectionResult] = []
                for d in dets:
                    bb = d.bounding_box
                    shifted.append(
                        DetectionResult(
                            label=d.label,
                            confidence=d.confidence,
                            bounding_box=BoundingBox(bb.x1 + rx1, bb.y1 + ry1, bb.x2 + rx1, bb.y2 + ry1),
                        )
                    )
                return shifted
        return self._engine.detect(frame)

    def _build_overlays(self) -> list[OverlayBox]:
        boxes: list[OverlayBox] = []
        for track in self._tracker.active_tracks():
            label = track.emitted_plate or track.last_candidate_text or "..."
            boxes.append(
                OverlayBox(
                    bbox=track.bbox,
                    track_id=track.track_id,
                    label=label,
                    confidence=track.last_candidate_conf,
                    valid_format=track.emitted,
                )
            )
        return boxes

    def _process_frame(
        self,
        frame: np.ndarray,
        frame_index: int,
        utc_ts: datetime,
        now_monotonic: float,
        motion_res: MotionResult | None = None,
        cfg_override: AnprConfig | None = None,
    ) -> None:
        cfg = cfg_override or self._cfg
        fh, fw = frame.shape[:2]

        # Active-mode efficiency: reduce detector FPS when scene has only settled/emitted tracks and no new motion.
        if self._adaptive_sm is not None and self._tracker.active_count > 0:
            active_list = self._tracker.active_tracks()
            all_emitted = all(t.emitted for t in active_list)
            if (
                all_emitted
                and (now_monotonic - self._last_new_track_ts) >= cfg.adaptive.steady_scene_delay_sec
            ):
                motion_out = (
                    compute_motion_outside_boxes(
                        motion_res.fg_mask,
                        [t.bbox for t in active_list],
                        fw,
                        fh,
                    )
                    if motion_res is not None
                    else 0.0
                )
                steady_interval = 1.0 / max(0.5, cfg.adaptive.active_steady_fps)
                if motion_out < cfg.adaptive.min_motion_area_pct and (
                    now_monotonic - self._last_detector_ts
                ) < steady_interval:
                    for active_t in active_list:
                        if active_t.emitted and active_t.emitted_plate:
                            dk = f"{cfg.camera.camera_id}:{cfg.camera.direction}:{active_t.emitted_plate}"
                            self._maybe_refresh_presence(dk, active_t.emitted_plate, now_monotonic)
                    return

        self._last_detector_ts = now_monotonic
        detections_raw = self._detect_for_frame(frame, cfg)
        if not detections_raw and cfg.plate_coverage.mode != "off":
            try:
                from anpr_core.coverage_detect import recover_missed_plates

                recovered = recover_missed_plates(frame, self._engine.detect, cfg.plate_coverage)
                if recovered:
                    if cfg.plate_coverage.mode == "shadow":
                        LOGGER.info(
                            "COVERAGE_SHADOW recovered=%d stages=%s",
                            len(recovered),
                            [r.source_stage for r in recovered],
                        )
                    else:
                        detections_raw = [r.detection for r in recovered]
            except Exception as exc:
                LOGGER.warning("Plate coverage recovery failed (%s); falling back to existing result", exc)

        det_inputs: list[DetectionInput] = []
        for det in detections_raw:
            if det.confidence < cfg.models.detector_conf_thresh:
                continue
            bb = det.bounding_box.clamp(fw, fh)
            if bb.is_empty:
                continue
            det_inputs.append(DetectionInput(bbox=bb.xyxy, confidence=float(det.confidence)))

        self._inc_metric("plates_detected", len(det_inputs))
        matched_tracks, expired_tracks = self._tracker.update(det_inputs, fw, fh, now_monotonic)

        if self._adaptive_sm is not None and self._tracker.active_count > 0:
            self._adaptive_sm.record_active_track_seen()
        if self._tracker.active_count > self._last_track_count:
            self._last_new_track_ts = now_monotonic
        self._last_track_count = self._tracker.active_count

        for det_in, track in zip(det_inputs, matched_tracks, strict=True):
            if track.static_flagged and track.track_id not in self._last_static_warn_track_ids:
                self._last_static_warn_track_ids.add(track.track_id)
                if len(self._last_static_warn_track_ids) > 1000:
                    self._last_static_warn_track_ids.clear()
                LOGGER.warning(
                    "Static plate flagged on track_id=%d (displacement=%.1fpx over >= %.1fs)",
                    track.track_id,
                    track.max_displacement_px,
                    self._cfg.tracker.static_duration_sec,
                )

            if track.emitted:
                # Vehicle already confirmed on this track; skip redundant OCR and refresh overlay only.
                if track.emitted_plate:
                    dk = f"{cfg.camera.camera_id}:{cfg.camera.direction}:{track.emitted_plate}"
                    self._maybe_refresh_presence(dk, track.emitted_plate, now_monotonic)
                continue

            crop_bgr, padded_bbox = crop_with_padding(
                frame,
                det_in.bbox,
                pad_x_ratio=self._cfg.pipeline.crop_pad_x_ratio,
                pad_y_ratio=self._cfg.pipeline.crop_pad_y_ratio,
            )
            quality = evaluate_crop_quality(crop_bgr, fw, self._cfg.pipeline)
            if not quality.passed_size:
                continue

            sample = CropSample(
                crop_bgr=crop_bgr,
                bbox=padded_bbox,
                det_confidence=det_in.confidence,
                sharpness=quality.laplacian_var,
                frame_index=frame_index,
                utc_ts=utc_ts,
                monotonic_ts=now_monotonic,
            )
            entered_top_k = track.add_crop_sample(
                sample=sample,
                context_frame=frame,
                top_k=self._cfg.pipeline.top_k_crops,
                passed_sharpness=quality.passed_sharpness,
            )
            if not quality.passed_sharpness:
                continue
            if track.ocr_calls >= self._cfg.pipeline.max_ocr_per_track and not entered_top_k:
                continue

            reading = recognize_plate_crop(
                crop_bgr=crop_bgr,
                lap_var=quality.laplacian_var,
                cfg=self._cfg.pipeline,
                ocr_fn=self._engine.recognize,
            )
            if reading is None:
                continue

            obs = TrackOcrObservation(
                reading=reading,
                sharpness=quality.laplacian_var,
                det_confidence=det_in.confidence,
                bbox=padded_bbox,
                frame_index=frame_index,
                utc_ts=utc_ts,
                monotonic_ts=now_monotonic,
            )
            track.add_observation(obs, max_observations=self._cfg.pipeline.max_ocr_per_track)

            outcome = vote_observations(
                track.observations,
                min_votes_required=self._cfg.voter.min_votes,
                voter_cfg=self._cfg.voter,
                validation_cfg=self._cfg.validation,
            )
            if outcome is not None:
                track.last_candidate_text = outcome.validation.plate or outcome.validation.raw_text
                track.last_candidate_conf = outcome.avg_confidence
                if self._adaptive_sm is not None:
                    self._adaptive_sm.record_plate_result(now_monotonic)
                if outcome.should_emit:
                    self._emit_track_outcome(track, outcome, now_monotonic)

        if expired_tracks:
            self._flush_tracks(expired_tracks, now_monotonic)

    def _flush_tracks(self, tracks: list[PlateTrack], now_monotonic: float) -> None:
        for track in tracks:
            if track.emitted:
                continue

            # If no sharp frames passed the sharpness gate during a very fast pass,
            # try the single sharpest fallback crop before giving up.
            if not track.observations and track.best_fallback_crop is not None:
                fb = track.best_fallback_crop
                reading = recognize_plate_crop(
                    crop_bgr=fb.crop_bgr,
                    lap_var=fb.sharpness,
                    cfg=self._cfg.pipeline,
                    ocr_fn=self._engine.recognize,
                )
                if reading is not None:
                    track.add_observation(
                        TrackOcrObservation(
                            reading=reading,
                            sharpness=fb.sharpness,
                            det_confidence=fb.det_confidence,
                            bbox=fb.bbox,
                            frame_index=fb.frame_index,
                            utc_ts=fb.utc_ts,
                            monotonic_ts=fb.monotonic_ts,
                        ),
                        max_observations=self._cfg.pipeline.max_ocr_per_track,
                    )

            if not track.observations:
                continue

            outcome = vote_observations(
                track.observations,
                min_votes_required=self._cfg.voter.min_votes_on_track_end,
                voter_cfg=self._cfg.voter,
                validation_cfg=self._cfg.validation,
            )
            if outcome is not None:
                self._emit_track_outcome(track, outcome, now_monotonic)

    def _emit_track_outcome(self, track: PlateTrack, outcome: VoteOutcome, now_monotonic: float) -> None:
        if track.static_flagged and self._cfg.tracker.static_action == "drop":
            self._inc_metric("static_dropped")
            track.emitted = True
            LOGGER.info(
                "Dropped static plate track_id=%d candidate=%s",
                track.track_id,
                outcome.validation.plate,
            )
            return

        best_crop = (
            track.top_crops[0].crop_bgr
            if track.top_crops
            else (track.best_fallback_crop.crop_bgr if track.best_fallback_crop else None)
        )
        two_row_res = None
        if (
            self._cfg.plate_coverage.mode != "off"
            and best_crop is not None
            and (not outcome.validation.valid_format or outcome.is_low_confidence)
        ):
            try:
                from anpr_core.two_row_reader import classify_plate_layout, read_two_row_plate

                if classify_plate_layout(best_crop) == "double":
                    cand_2r = read_two_row_plate(best_crop, self._engine.recognize)
                    if self._cfg.plate_coverage.mode == "shadow":
                        LOGGER.info(
                            "COVERAGE_TWO_ROW_SHADOW plate=%s rows=%s method=%s conf=%.3f",
                            cand_2r.plate,
                            cand_2r.row_texts,
                            cand_2r.method_used,
                            cand_2r.confidence,
                        )
                    elif cand_2r.valid_format:
                        two_row_res = cand_2r
            except Exception as exc:
                LOGGER.warning("Two-row coverage reader failed (%s); falling back", exc)

        plate_plain = two_row_res.plate if two_row_res is not None else outcome.validation.plate
        raw_plain = two_row_res.raw_text if two_row_res is not None else outcome.validation.raw_text
        plate_out, raw_out = sanitize_event_privacy(plate_plain, raw_plain, self._cfg.privacy)

        dedup_key = f"{self._cfg.camera.camera_id}:{self._cfg.camera.direction}:{plate_out or raw_out}"
        if outcome.is_low_confidence and two_row_res is None:
            self._inc_metric("low_confidence_events")
            LOGGER.info(
                "low_confidence track_id=%d plate=%s conf=%.3f consensus=%.3f frames=%d valid=%s",
                track.track_id,
                plate_out,
                outcome.avg_confidence,
                outcome.min_consensus,
                outcome.frames_used,
                outcome.validation.valid_format,
            )
            if self._cfg.voter.low_confidence_policy == "drop":
                track.emitted = True
                return

        if plate_out and self._cooldown.is_in_cooldown(dedup_key, now_monotonic):
            self._inc_metric("cooldown_suppressed")
            self._maybe_refresh_presence(dedup_key, plate_out, now_monotonic)
            track.emitted = True
            track.emitted_plate = plate_out
            return

        best_obs = outcome.best_observation
        utc_ts = best_obs.utc_ts if best_obs is not None else datetime.now(timezone.utc)
        bbox = list(best_obs.bbox) if best_obs is not None else list(track.bbox)
        event_id = uuid.uuid4().hex
        cam_cfg = self._cfg.camera

        payload: dict[str, Any] = {
            "event_id": event_id,
            "ts_utc": utc_ts.isoformat().replace("+00:00", "Z"),
            "camera_id": cam_cfg.camera_id,
            "gate_id": cam_cfg.gate_id or self._cfg.vehicle_lookup.gate_id,
            "direction": cam_cfg.direction,
            "lane_type": cam_cfg.lane_type,
            "lane": cam_cfg.label or cam_cfg.camera_id,
            "plate": plate_out,
            "raw_text": raw_out,
            "confidence": round(
                two_row_res.confidence if two_row_res is not None else outcome.avg_confidence,
                4,
            ),
            "char_confidences": outcome.char_confidences,
            "valid_format": (
                two_row_res.valid_format if two_row_res is not None else outcome.validation.valid_format
            ),
            "plate_type": two_row_res.plate_type if two_row_res is not None else outcome.validation.plate_type,
            "track_id": track.track_id,
            "frames_used": outcome.frames_used,
            "bbox": bbox,
            "crop_path": None,
            "snapshot_path": None,
            "model_versions": dict(self._engine.model_versions),
        }
        if two_row_res is not None:
            payload.update(two_row_res.to_event_fields())
        if outcome.is_low_confidence and two_row_res is None:
            payload["low_confidence"] = True
        if track.static_flagged:
            payload["static_plate"] = True

        if outcome is not None and self._adaptive_sm is not None:
            self._adaptive_sm.record_plate_result(now_monotonic)
        self._dispatcher.enqueue(
            PendingEvent(
                payload=payload,
                utc_ts=utc_ts,
                crop_bgr=best_crop,
                context_bgr=track.best_context_frame,
            )
        )
        if plate_out:
            self._cooldown.record(dedup_key, now_monotonic)
            self._cached_events[dedup_key] = dict(payload)
            self._last_refresh_ts[dedup_key] = now_monotonic
        track.emitted = True
        track.emitted_plate = plate_out
        self._inc_metric("events_emitted")


class _HealthHttpServer:
    """Lightweight stdlib HTTP health/metrics and wake-trigger server."""

    def __init__(
        self,
        host: str,
        port: int,
        status_fn: Callable[[], dict[str, Any]],
        trigger_fn: Callable[[str, float | None], dict[str, Any]] | None = None,
    ) -> None:
        self._status_fn = status_fn

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path not in ("/health", "/healthz", "/metrics"):
                    self.send_response(404)
                    self.end_headers()
                    return
                payload = status_fn()
                code = 200 if payload.get("status") in ("healthy", "degraded") else 503
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/trigger" or trigger_fn is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0") or "0")
                reason = "http_trigger"
                hold_sec: float | None = None
                if 0 < length <= 4096:
                    try:
                        raw = self.rfile.read(length)
                        data = json.loads(raw.decode("utf-8"))
                        if isinstance(data, dict):
                            if isinstance(data.get("reason"), str) and data["reason"].strip():
                                reason = data["reason"].strip()[:64]
                            if isinstance(data.get("hold_sec"), (int, float)):
                                hold_sec = float(data["hold_sec"])
                    except Exception:
                        pass
                resp_payload = trigger_fn(reason, hold_sec)
                body = json.dumps(resp_payload, separators=(",", ":")).encode("utf-8")
                self.send_response(202)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, name="health-http", daemon=True)

    @property
    def port(self) -> int:
        """Bound server port (useful when initialized with port=0 in tests)."""
        return int(self._server.server_address[1])

    def start(self) -> None:
        """Start serving /health requests in background."""
        self._thread.start()

    def stop(self) -> None:
        """Shutdown HTTP server cleanly."""
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def write_atomic_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically write JSON status file via temporary sibling and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


class PipelineSupervisor:
    """
    Coordinates capture, inference, sink workers, watchdog restarts, heartbeat logs,
    health reporting, and graceful shutdown.
    """

    def __init__(
        self,
        config: AnprConfig,
        engine: AlprEngine,
        capture_factory: Callable[[str | int, CameraConfig], VideoCaptureLike] = default_capture_factory,
        display_slot: LatestDisplaySlot | None = None,
        dispatcher: SinkDispatcher | None = None,
        reload_fn: Callable[[], AnprConfig] | None = None,
        frame_hub: Any | None = None,
        on_presence_refresh: Callable[[dict[str, Any]], None] | None = None,
        owns_dispatcher: bool = True,
        start_health_server: bool = True,
        stop_event: threading.Event | None = None,
    ) -> None:
        self._cfg = config
        self._engine = engine
        self._capture_factory = capture_factory
        self._display_slot = display_slot
        self._frame_hub = frame_hub
        self._on_presence_refresh = on_presence_refresh
        self._owns_dispatcher = owns_dispatcher
        self._start_health_server = start_health_server
        self._reload_fn = reload_fn
        self.stop_event = stop_event or threading.Event()
        self.pause_event = threading.Event()
        self._start_monotonic = time.monotonic()

        self._frame_buffer = LatestFrameBuffer()
        self._artifacts = ArtifactStore(config.storage, config.privacy)
        self._dispatcher = dispatcher or SinkDispatcher(config, self._artifacts)
        self._capture: CaptureThread | None = None
        self._inference: InferenceWorker | None = None
        self._health_server: _HealthHttpServer | None = None
        self._trigger_watcher: ExternalTriggerWatcher | None = None
        self._restart_timestamps: deque[float] = deque()
        self._last_heartbeat_ts = self._start_monotonic
        self._last_hb_frames = 0
        self._last_health_write_ts = 0.0
        self._final_status: str = "starting"

        self._preroll: PreRollBuffer | None = None
        self._adaptive_sm: AdaptiveStateMachine | None = None
        self._second_gate: SecondGateDetector | None = None
        if config.power_mode == "adaptive":
            self._preroll = PreRollBuffer(
                pre_roll_sec=config.adaptive.pre_roll_sec,
                max_buffer_mb=config.adaptive.max_buffer_mb,
                compression=config.adaptive.preroll_compression,
            )
            second_gate_fn: Callable[[np.ndarray], bool] | None = None
            if config.adaptive.second_gate.enabled:
                self._second_gate = SecondGateDetector.from_config(
                    config.models,
                    config.adaptive.second_gate,
                )
                second_gate_fn = self._second_gate.has_vehicle
            self._adaptive_sm = AdaptiveStateMachine(
                cfg=config.adaptive,
                second_gate_fn=second_gate_fn,
            )

    @property
    def frame_hub(self) -> Any | None:
        """Return attached LiveFrameHub if any."""
        return self._frame_hub

    @property
    def adaptive_state_machine(self) -> AdaptiveStateMachine | None:
        """Expose adaptive state machine when running in adaptive power mode."""
        return self._adaptive_sm

    def trigger_wake(self, reason: str = "manual_trigger", hold_sec: float | None = None) -> dict[str, Any]:
        """Force immediate wake in adaptive mode (used by HTTP/MQTT/GPIO/GUI triggers)."""
        if self._adaptive_sm is None:
            return {"status": "ignored", "reason": "always_on"}
        self._adaptive_sm.trigger_wake(reason=reason, hold_sec=hold_sec)
        return {"status": "triggered", "state": self._adaptive_sm.state.value, "reason": reason}

    def reload_config(self, new_config: AnprConfig) -> None:
        """Thread-safe hot-reload of adaptive and runtime thresholds without dropping the stream."""
        self._cfg = new_config
        if self._adaptive_sm is not None:
            self._adaptive_sm.update_config(new_config.adaptive)
        if self._preroll is not None:
            self._preroll.update_limits(
                pre_roll_sec=new_config.adaptive.pre_roll_sec,
                max_buffer_mb=new_config.adaptive.max_buffer_mb,
                compression=new_config.adaptive.preroll_compression,
            )
        if self._capture is not None:
            self._capture.set_idle_fps(new_config.adaptive.idle_fps)
        if self._inference is not None:
            self._inference.update_config(new_config)

    def install_signal_handlers(self) -> None:
        """Register SIGINT and SIGTERM handlers for graceful shutdown (main thread only)."""
        if threading.current_thread() is not threading.main_thread():
            return

        def _handle_signal(signum: int, _frame: object) -> None:
            LOGGER.info("Received signal %s; initiating graceful shutdown", signum)
            self.stop_event.set()

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
        sighup = getattr(signal, "SIGHUP", None)
        if sighup is not None and self._reload_fn is not None:
            reload_fn = self._reload_fn

            def _handle_hup(_signum: int, _frame: object) -> None:
                try:
                    new_cfg = reload_fn()
                    self.reload_config(new_cfg)
                except Exception as exc:
                    LOGGER.error("Config hot-reload on SIGHUP failed: %s", exc)

            signal.signal(sighup, _handle_hup)

    def start(self) -> None:
        """Start sink dispatcher, capture thread, inference worker, and optional health HTTP server."""
        if self._owns_dispatcher and not self._dispatcher.is_alive():
            self._dispatcher.start()
        self._spawn_capture()
        self._spawn_inference()

        if self._adaptive_sm is not None:
            self._trigger_watcher = ExternalTriggerWatcher(
                cfg=self._cfg.adaptive.triggers,
                camera_id=self._cfg.camera.camera_id,
                mqtt_host=self._cfg.sinks.mqtt.host,
                mqtt_port=self._cfg.sinks.mqtt.port,
                state_machine=self._adaptive_sm,
            )
            self._trigger_watcher.start()

        if self._start_health_server and self._cfg.supervisor.http_health_enabled:
            trigger_cb = (
                self.trigger_wake
                if (self._adaptive_sm is not None and self._cfg.adaptive.triggers.http_enabled)
                else None
            )
            self._health_server = _HealthHttpServer(
                self._cfg.supervisor.http_health_host,
                self._cfg.supervisor.http_health_port,
                self.health_snapshot,
                trigger_fn=trigger_cb,
            )
            self._health_server.start()
            LOGGER.info(
                "Health HTTP endpoint listening on http://%s:%d/health",
                self._cfg.supervisor.http_health_host,
                self._health_server.port,
            )

        self._final_status = "healthy"
        if self._owns_dispatcher:
            self._write_health_file()

    def _spawn_capture(self) -> None:
        self._frame_buffer.reset_eof()
        sm = self._adaptive_sm
        is_active_fn = (lambda: sm.state != AdaptiveState.IDLE) if sm is not None else None
        self._capture = CaptureThread(
            config=self._cfg.camera,
            frame_buffer=self._frame_buffer,
            stop_event=self.stop_event,
            pause_event=self.pause_event,
            capture_factory=self._capture_factory,
            is_active_fn=is_active_fn,
            idle_decode_mode=self._cfg.adaptive.idle_decode_mode,
            idle_fps=self._cfg.adaptive.idle_fps,
            preroll_buffer=self._preroll,
        )
        self._capture.start()

    def _spawn_inference(self) -> None:
        drain_pyav_fn = self._capture.drain_pyav_preroll if self._capture is not None else None
        self._inference = InferenceWorker(
            config=self._cfg,
            engine=self._engine,
            frame_buffer=self._frame_buffer,
            dispatcher=self._dispatcher,
            stop_event=self.stop_event,
            pause_event=self.pause_event,
            display_slot=self._display_slot,
            adaptive_sm=self._adaptive_sm,
            preroll=self._preroll,
            drain_pyav_fn=drain_pyav_fn,
            frame_hub=self._frame_hub,
            on_presence_refresh=self._on_presence_refresh,
        )
        self._inference.start()

    def _record_restart_allowed(self, now: float) -> bool:
        cutoff = now - 3600.0
        while self._restart_timestamps and self._restart_timestamps[0] < cutoff:
            self._restart_timestamps.popleft()
        limit = self._cfg.supervisor.max_thread_restarts_per_hour
        if len(self._restart_timestamps) >= limit:
            return False
        self._restart_timestamps.append(now)
        return True

    def step_watchdog(self) -> bool:
        """
        Run one watchdog + heartbeat tick. Returns False when pipeline finished (EOF or stop_event).
        """
        if self.stop_event.is_set():
            return False

        now = time.monotonic()

        # Check clean EOF completion for non-looping video files.
        src = self._cfg.camera.source
        if (
            src is not None
            and is_file_source(src)
            and not self._cfg.camera.file_loop
            and self._inference is not None
            and self._inference.eof_completed.is_set()
        ):
            LOGGER.info("File pipeline completed EOF flush; stopping")
            return False

        # Watchdog: restart dead threads unexpectedly terminated while running.
        if self._capture is not None and not self._capture.is_alive() and not self._frame_buffer.is_eof:
            if self._capture.fatal_error is not None or not is_file_source(src or ""):
                LOGGER.error("Capture thread died unexpectedly; attempting restart")
                if not self._record_restart_allowed(now):
                    LOGGER.critical("Thread restart budget exhausted; shutting down")
                    self._final_status = "unhealthy"
                    self.stop_event.set()
                    return False
                self._spawn_capture()

        if (
            self._inference is not None
            and not self._inference.is_alive()
            and not self._inference.eof_completed.is_set()
        ):
            LOGGER.error("Inference thread died unexpectedly; attempting restart")
            if not self._record_restart_allowed(now):
                LOGGER.critical("Thread restart budget exhausted; shutting down")
                self._final_status = "unhealthy"
                self.stop_event.set()
                return False
            self._spawn_inference()

        if not self._dispatcher.is_alive():
            LOGGER.error("Sink worker thread died unexpectedly; attempting restart")
            if not self._record_restart_allowed(now):
                LOGGER.critical("Thread restart budget exhausted; shutting down")
                self._final_status = "unhealthy"
                self.stop_event.set()
                return False
            self._dispatcher.start()

        # Periodic heartbeat logging.
        if (now - self._last_heartbeat_ts) >= self._cfg.supervisor.heartbeat_interval_sec:
            self._log_heartbeat(now)
            self._last_heartbeat_ts = now

        if (now - self._last_health_write_ts) >= min(5.0, self._cfg.supervisor.heartbeat_interval_sec):
            self._write_health_file()
            self._last_health_write_ts = now

        return True

    def run_forever(self) -> None:
        """Block in watchdog loop until SIGINT/SIGTERM, EOF, or fatal budget exhaustion."""
        try:
            while self.step_watchdog():
                self.stop_event.wait(timeout=self._cfg.supervisor.watchdog_poll_sec)
        finally:
            self.shutdown()

    def health_snapshot(self) -> dict[str, Any]:
        """Return current structured health and telemetry dictionary."""
        now = time.monotonic()
        cap_metrics = self._capture.snapshot_metrics() if self._capture is not None else None
        inf_metrics, p50_ms, p95_ms = (
            self._inference.snapshot_metrics() if self._inference is not None else (InferenceMetrics(), 0.0, 0.0)
        )
        capture_alive = self._capture is not None and self._capture.is_alive()
        inf_alive = self._inference is not None and self._inference.is_alive()
        sink_alive = self._dispatcher.is_alive()

        status = self._final_status
        if status != "stopped":
            if not inf_alive or not sink_alive:
                status = "unhealthy"
            elif cap_metrics is not None and (not cap_metrics.connected or cap_metrics.black_frame_active):
                status = "degraded"
            else:
                status = "healthy"

        payload: dict[str, Any] = {
            "status": status,
            "power_mode": self._cfg.power_mode,
            "ts_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "camera_id": self._cfg.camera.camera_id,
            "uptime_sec": round(now - self._start_monotonic, 2),
            "threads": {
                "capture": capture_alive,
                "inference": inf_alive,
                "sink": sink_alive,
            },
            "metrics": {
                "frames_read": cap_metrics.frames_read if cap_metrics else 0,
                "frames_processed": inf_metrics.frames_processed,
                "frames_skipped_adaptive": inf_metrics.frames_skipped_adaptive,
                "dropped_frames_capture": self._frame_buffer.dropped_frames,
                "dropped_events_sink": self._dispatcher.dropped_events,
                "reconnects": cap_metrics.reconnects if cap_metrics else 0,
                "resolution_changes": cap_metrics.resolution_changes if cap_metrics else 0,
                "events_emitted": inf_metrics.events_emitted,
                "low_confidence_events": inf_metrics.low_confidence_events,
                "active_tracks": inf_metrics.active_tracks,
                "ema_latency_ms": round(inf_metrics.ema_latency_ms, 2),
                "p50_latency_ms": round(p50_ms, 2),
                "p95_latency_ms": round(p95_ms, 2),
                "queue_depth": {
                    "capture": self._frame_buffer.depth,
                    "sink": self._dispatcher.qsize,
                },
                "sink_errors": self._dispatcher.sink_errors(),
            },
        }
        if self._adaptive_sm is not None:
            payload["adaptive"] = self._adaptive_sm.snapshot()
        return payload

    def _log_heartbeat(self, now: float) -> None:
        snap = self.health_snapshot()
        m = snap["metrics"]
        dt = max(1e-3, now - self._last_heartbeat_ts)
        fps = (m["frames_processed"] - self._last_hb_frames) / dt
        self._last_hb_frames = m["frames_processed"]
        adaptive_note = ""
        if "adaptive" in snap:
            a = snap["adaptive"]
            adaptive_note = (
                f" power_state={a['state']} wake_p95={a['wake_latency_ms']['p95']:.1f}ms"
                f" false_wake_rate={a['false_wake_rate']:.2f} save_est={a['energy_saving_estimate_pct']:.1f}%"
            )
        LOGGER.info(
            "heartbeat status=%s fps=%.2f lat_ema=%.1fms lat_p95=%.1fms q_cap=%d q_sink=%d "
            "events=%d low_conf=%d tracks=%d reconnects=%d drops_cap=%d drops_adapt=%d%s",
            snap["status"],
            fps,
            m["ema_latency_ms"],
            m["p95_latency_ms"],
            m["queue_depth"]["capture"],
            m["queue_depth"]["sink"],
            m["events_emitted"],
            m["low_confidence_events"],
            m["active_tracks"],
            m["reconnects"],
            m["dropped_frames_capture"],
            m["frames_skipped_adaptive"],
            adaptive_note,
        )

    def _write_health_file(self) -> None:
        try:
            write_atomic_json(self._cfg.resolved_health_file(), self.health_snapshot())
        except OSError as exc:
            LOGGER.warning("Failed to write health file: %s", exc)

    def live_descriptor(self) -> dict[str, Any]:
        """Return live camera status, direction, adaptive motion state, and stream paths."""
        snap = self.health_snapshot()
        adaptive_raw = snap.get("adaptive")
        adaptive: dict[str, Any] = adaptive_raw if isinstance(adaptive_raw, dict) else {}
        metrics_raw = snap.get("metrics")
        metrics: dict[str, Any] = metrics_raw if isinstance(metrics_raw, dict) else {}
        cap_metrics = self._capture.snapshot_metrics() if self._capture is not None else None
        cam = self._cfg.camera
        connected = bool(cap_metrics.connected) if cap_metrics is not None else False
        default_state = "ALWAYS_ON" if self._cfg.power_mode == "always_on" else "IDLE"
        return {
            "camera_id": cam.camera_id,
            "label": cam.label or cam.camera_id,
            "gate_id": cam.gate_id or self._cfg.vehicle_lookup.gate_id,
            "direction": cam.direction,
            "lane_type": cam.lane_type,
            "status": snap.get("status", "unknown"),
            "connected": connected,
            "adaptive_state": adaptive.get("state") or default_state,
            "motion_pct": adaptive.get("last_motion_pct", 0.0),
            "events_emitted": metrics.get("events_emitted", 0),
            "stream_url": f"/cameras/{cam.camera_id}/preview.mjpg",
            "snapshot_url": f"/cameras/{cam.camera_id}/snapshot",
        }

    def shutdown(self) -> None:
        """Gracefully stop capture, flush active tracks, drain sinks, and close resources."""
        LOGGER.info("Shutting down ANPR pipeline for camera=%s...", self._cfg.camera.camera_id)
        self.stop_event.set()
        timeout = self._cfg.supervisor.shutdown_timeout_sec

        if self._capture is not None and self._capture.is_alive():
            self._capture.join(timeout=min(3.0, timeout / 2.0))
        if self._inference is not None and self._inference.is_alive():
            self._inference.join(timeout=min(5.0, timeout / 2.0))

        if self._owns_dispatcher:
            self._dispatcher.close(timeout_sec=timeout)

        if self._trigger_watcher is not None:
            self._trigger_watcher.stop()

        if self._health_server is not None:
            self._health_server.stop()

        self._final_status = "stopped"
        if self._owns_dispatcher:
            self._write_health_file()
        LOGGER.info("ANPR pipeline shutdown complete for camera=%s", self._cfg.camera.camera_id)


class MultiCameraSupervisor:
    """Coordinates 1..N gate camera pipelines sharing a single AlprEngine and SinkDispatcher."""

    def __init__(
        self,
        config: AnprConfig,
        engine: AlprEngine,
        capture_factory: Callable[[str | int, CameraConfig], VideoCaptureLike] = default_capture_factory,
        display_slot: LatestDisplaySlot | None = None,
        dispatcher: SinkDispatcher | None = None,
        frame_hubs: dict[str, Any] | None = None,
        on_presence_refresh: Callable[[dict[str, Any]], None] | None = None,
        reload_fn: Callable[[], AnprConfig] | None = None,
    ) -> None:
        from anpr_core.display_server import LiveFrameHub

        self._cfg = config
        self._engine = engine
        self._reload_fn = reload_fn
        self.stop_event = threading.Event()
        self._start_monotonic = time.monotonic()
        self._last_health_write_ts = 0.0
        self._artifacts = ArtifactStore(config.storage, config.privacy)
        self._dispatcher = dispatcher or SinkDispatcher(config, self._artifacts)

        cams = config.resolved_cameras()
        self._frame_hubs: dict[str, LiveFrameHub] = {}
        self._supervisors: list[PipelineSupervisor] = []
        for idx, cam in enumerate(cams):
            hub = (frame_hubs or {}).get(cam.camera_id) or LiveFrameHub()
            self._frame_hubs[cam.camera_id] = hub
            cam_cfg = config.config_for_camera(cam)
            sup = PipelineSupervisor(
                config=cam_cfg,
                engine=engine,
                capture_factory=capture_factory,
                display_slot=display_slot if idx == 0 else None,
                dispatcher=self._dispatcher,
                reload_fn=None,
                frame_hub=hub,
                on_presence_refresh=on_presence_refresh,
                owns_dispatcher=False,
                start_health_server=(idx == 0),
                stop_event=self.stop_event,
            )
            self._supervisors.append(sup)

    @property
    def frame_hub(self) -> Any:
        """Primary LiveFrameHub (first configured camera)."""
        cams = self._cfg.resolved_cameras()
        first_id = cams[0].camera_id if cams else self._cfg.camera.camera_id
        return self._frame_hubs[first_id]

    @property
    def extra_frame_hubs(self) -> dict[str, Any]:
        """Map of camera_id -> LiveFrameHub for every active camera worker."""
        return dict(self._frame_hubs)

    @property
    def supervisors(self) -> list[PipelineSupervisor]:
        """Return child camera supervisors."""
        return list(self._supervisors)

    def install_signal_handlers(self) -> None:
        """Register SIGINT, SIGTERM, and SIGHUP handlers on main thread."""
        if threading.current_thread() is not threading.main_thread():
            return

        def _handle_signal(signum: int, _frame: object) -> None:
            LOGGER.info("Received signal %s; initiating multi-camera shutdown", signum)
            self.stop_event.set()

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
        sighup = getattr(signal, "SIGHUP", None)
        if sighup is not None and self._reload_fn is not None:
            reload_fn = self._reload_fn

            def _handle_hup(_signum: int, _frame: object) -> None:
                try:
                    self.reload_config(reload_fn())
                except Exception as exc:
                    LOGGER.error("Multi-camera config hot-reload failed: %s", exc)

            signal.signal(sighup, _handle_hup)

    def reload_config(self, new_config: AnprConfig) -> None:
        """Hot-reload thresholds on child supervisors matching camera_id."""
        self._cfg = new_config
        by_id = {cam.camera_id: cam for cam in new_config.resolved_cameras()}
        for sup in self._supervisors:
            cam_cfg = by_id.get(sup._cfg.camera.camera_id)
            if cam_cfg is not None:
                sup.reload_config(new_config.config_for_camera(cam_cfg))
            else:
                sup.reload_config(new_config)

    def start(self) -> None:
        """Start shared dispatcher and all camera supervisors."""
        if not self._dispatcher.is_alive():
            self._dispatcher.start()
        for sup in self._supervisors:
            sup.start()
        self._write_health_file()

    def step_watchdog(self) -> bool:
        """Tick every child camera watchdog; stop only when stop_event is set or all EOF."""
        if self.stop_event.is_set():
            return False
        any_running = False
        for sup in self._supervisors:
            if sup.step_watchdog():
                any_running = True
        now = time.monotonic()
        if (now - self._last_health_write_ts) >= min(5.0, self._cfg.supervisor.heartbeat_interval_sec):
            self._write_health_file()
            self._last_health_write_ts = now
        return any_running

    def camera_live_descriptors(self) -> list[dict[str, Any]]:
        """Return live status, motion state, and stream URLs for all configured cameras."""
        return [sup.live_descriptor() for sup in self._supervisors]

    def health_snapshot(self) -> dict[str, Any]:
        """Aggregate multi-camera health snapshot backward-compatible with display UI."""
        if len(self._supervisors) == 1:
            base = self._supervisors[0].health_snapshot()
            base["cameras"] = self.camera_live_descriptors()
            base["camera_online"] = base.get("status") != "unhealthy"
            return base

        snaps = [s.health_snapshot() for s in self._supervisors]
        statuses = [s.get("status", "unhealthy") for s in snaps]
        if all(st == "unhealthy" for st in statuses):
            agg_status = "unhealthy"
        elif any(st != "healthy" for st in statuses):
            agg_status = "degraded"
        else:
            agg_status = "healthy"
        cam_list = self.camera_live_descriptors()
        return {
            "status": agg_status,
            "camera_online": any(c.get("connected") for c in cam_list) or agg_status != "unhealthy",
            "power_mode": self._cfg.power_mode,
            "ts_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "camera_id": ",".join(c["camera_id"] for c in cam_list),
            "uptime_sec": round(time.monotonic() - self._start_monotonic, 2),
            "cameras": cam_list,
            "metrics": {
                "frames_read": sum(s["metrics"]["frames_read"] for s in snaps),
                "frames_processed": sum(s["metrics"]["frames_processed"] for s in snaps),
                "frames_skipped_adaptive": sum(s["metrics"]["frames_skipped_adaptive"] for s in snaps),
                "events_emitted": sum(s["metrics"]["events_emitted"] for s in snaps),
                "queue_depth": {"sink": self._dispatcher.qsize},
            },
        }

    def _write_health_file(self) -> None:
        try:
            write_atomic_json(self._cfg.resolved_health_file(), self.health_snapshot())
        except OSError as exc:
            LOGGER.warning("Failed to write multi-camera health file: %s", exc)

    def shutdown(self) -> None:
        """Stop all camera pipelines and drain the shared sink dispatcher once."""
        self.stop_event.set()
        for sup in self._supervisors:
            sup.shutdown()
        self._dispatcher.close(timeout_sec=self._cfg.supervisor.shutdown_timeout_sec)
        self._write_health_file()
