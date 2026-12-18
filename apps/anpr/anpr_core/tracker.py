"""IoU + centroid fallback plate tracker with top-K sharpness crop retention."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from anpr_core.config import TrackerConfig
from anpr_core.models import OcrReading

BBox = tuple[int, int, int, int]


def bbox_iou(a: BBox, b: BBox) -> float:
    """Compute Intersection-over-Union between two (x1, y1, x2, y2) bounding boxes."""
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    iw = max(0, ix2 - ix1)
    ih = max(0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
    area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
    union = area_a + area_b - inter
    return float(inter) / float(union) if union > 0 else 0.0


def bbox_center(box: BBox) -> tuple[float, float]:
    """Return center (cx, cy) of a bounding box."""
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


@dataclass(frozen=True)
class DetectionInput:
    """Single plate detection passed into the tracker."""

    bbox: BBox
    confidence: float


@dataclass(frozen=True)
class CropSample:
    """Sharp crop sample captured for a tracked plate."""

    crop_bgr: np.ndarray
    bbox: BBox
    det_confidence: float
    sharpness: float
    frame_index: int
    utc_ts: datetime
    monotonic_ts: float


@dataclass(frozen=True)
class TrackOcrObservation:
    """OCR observation tied to a specific frame in a track."""

    reading: OcrReading
    sharpness: float
    det_confidence: float
    bbox: BBox
    frame_index: int
    utc_ts: datetime
    monotonic_ts: float


@dataclass
class PlateTrack:
    """Stateful track for a single physical license plate across frames."""

    track_id: int
    bbox: BBox
    first_seen_ts: float
    last_seen_ts: float
    first_center: tuple[float, float]
    max_displacement_px: float = 0.0
    missed_frames: int = 0
    total_hits: int = 1
    ocr_calls: int = 0
    top_crops: list[CropSample] = field(default_factory=list)
    best_fallback_crop: CropSample | None = None
    best_context_frame: np.ndarray | None = None
    best_context_sharpness: float = -1.0
    observations: list[TrackOcrObservation] = field(default_factory=list)
    emitted: bool = False
    emitted_plate: str | None = None
    last_candidate_text: str | None = None
    last_candidate_conf: float = 0.0
    static_flagged: bool = False

    def add_crop_sample(
        self,
        sample: CropSample,
        context_frame: np.ndarray,
        top_k: int,
        passed_sharpness: bool,
    ) -> bool:
        """
        Retain up to top_k sharpest crops (plus one sharpest fallback if none passed).
        Returns True if this sample entered the top-K set.
        """
        if self.best_fallback_crop is None or sample.sharpness > self.best_fallback_crop.sharpness:
            self.best_fallback_crop = sample
        if sample.sharpness > self.best_context_sharpness:
            # Keep only a single context frame per track to strictly bound memory.
            self.best_context_frame = context_frame
            self.best_context_sharpness = sample.sharpness

        if not passed_sharpness:
            return False

        if len(self.top_crops) < top_k:
            self.top_crops.append(sample)
            self.top_crops.sort(key=lambda item: item.sharpness, reverse=True)
            return True

        if sample.sharpness > self.top_crops[-1].sharpness:
            self.top_crops[-1] = sample
            self.top_crops.sort(key=lambda item: item.sharpness, reverse=True)
            return True

        return False

    def add_observation(self, obs: TrackOcrObservation, max_observations: int) -> None:
        """Record an OCR reading while keeping observation list bounded."""
        self.observations.append(obs)
        self.ocr_calls += 1
        if len(self.observations) > max_observations:
            # Keep highest-sharpness / highest-confidence readings.
            self.observations.sort(
                key=lambda item: (item.reading.avg_confidence, item.sharpness),
                reverse=True,
            )
            del self.observations[max_observations:]

    def update_motion(self, new_bbox: BBox, now_monotonic: float, cfg: TrackerConfig) -> None:
        """Update track position, displacement, and static-plate check."""
        self.bbox = new_bbox
        self.last_seen_ts = now_monotonic
        self.missed_frames = 0
        self.total_hits += 1
        cx, cy = bbox_center(new_bbox)
        disp = math.hypot(cx - self.first_center[0], cy - self.first_center[1])
        if disp > self.max_displacement_px:
            self.max_displacement_px = disp

        if (
            cfg.static_plate_check_enabled
            and (now_monotonic - self.first_seen_ts) >= cfg.static_duration_sec
            and self.max_displacement_px <= cfg.static_max_displacement_px
        ):
            self.static_flagged = True


class PlateTracker:
    """
    Assigns persistent track IDs across video frames using IoU matching with a
    size-gated centroid distance fallback for fast-moving vehicles.
    """

    def __init__(self, cfg: TrackerConfig) -> None:
        self._cfg = cfg
        self._next_id = 1
        self._tracks: dict[int, PlateTrack] = {}

    @property
    def active_count(self) -> int:
        """Number of currently active tracks."""
        return len(self._tracks)

    def active_tracks(self) -> list[PlateTrack]:
        """Return active tracks ordered by track_id."""
        return [self._tracks[tid] for tid in sorted(self._tracks)]

    def flush_all(self) -> list[PlateTrack]:
        """Pop and return all active tracks (used on shutdown or stream resolution change)."""
        tracks = self.active_tracks()
        self._tracks.clear()
        return tracks

    def update(
        self,
        detections: list[DetectionInput],
        frame_width: int,
        frame_height: int,
        now_monotonic: float,
    ) -> tuple[list[PlateTrack], list[PlateTrack]]:
        """
        Match detections against existing tracks and return (matched_or_new_tracks, expired_tracks).
        """
        frame_diag = math.hypot(max(1, frame_width), max(1, frame_height))
        max_center_dist = self._cfg.centroid_max_distance_ratio * frame_diag

        matched_det_indices: set[int] = set()
        matched_track_ids: set[int] = set()
        det_to_track: dict[int, PlateTrack] = {}

        # Stage 1: IoU-based assignment (greedy highest IoU).
        iou_candidates: list[tuple[float, int, int]] = []
        for det_idx, det in enumerate(detections):
            for tid, track in self._tracks.items():
                iou = bbox_iou(det.bbox, track.bbox)
                if iou >= self._cfg.iou_threshold:
                    iou_candidates.append((iou, det_idx, tid))
        iou_candidates.sort(key=lambda item: item[0], reverse=True)

        for _, det_idx, tid in iou_candidates:
            if det_idx in matched_det_indices or tid in matched_track_ids:
                continue
            track = self._tracks[tid]
            track.update_motion(detections[det_idx].bbox, now_monotonic, self._cfg)
            matched_det_indices.add(det_idx)
            matched_track_ids.add(tid)
            det_to_track[det_idx] = track

        # Stage 2: Centroid fallback for fast-moving plates whose consecutive IoU dropped.
        centroid_candidates: list[tuple[float, int, int]] = []
        for det_idx, det in enumerate(detections):
            if det_idx in matched_det_indices:
                continue
            dcx, dcy = bbox_center(det.bbox)
            dw = max(1, det.bbox[2] - det.bbox[0])
            dh = max(1, det.bbox[3] - det.bbox[1])

            for tid, track in self._tracks.items():
                if tid in matched_track_ids:
                    continue
                tcx, tcy = bbox_center(track.bbox)
                tw = max(1, track.bbox[2] - track.bbox[0])
                th = max(1, track.bbox[3] - track.bbox[1])

                w_ratio = max(dw / tw, tw / dw)
                h_ratio = max(dh / th, th / dh)
                if w_ratio > self._cfg.max_size_change_ratio or h_ratio > self._cfg.max_size_change_ratio:
                    continue

                dist = math.hypot(dcx - tcx, dcy - tcy)
                if dist <= max_center_dist:
                    centroid_candidates.append((dist, det_idx, tid))
        centroid_candidates.sort(key=lambda item: item[0])

        for _, det_idx, tid in centroid_candidates:
            if det_idx in matched_det_indices or tid in matched_track_ids:
                continue
            track = self._tracks[tid]
            track.update_motion(detections[det_idx].bbox, now_monotonic, self._cfg)
            matched_det_indices.add(det_idx)
            matched_track_ids.add(tid)
            det_to_track[det_idx] = track

        # Spawn new tracks for unmatched detections.
        for det_idx, det in enumerate(detections):
            if det_idx in matched_det_indices:
                continue
            tid = self._next_id
            self._next_id += 1
            track = PlateTrack(
                track_id=tid,
                bbox=det.bbox,
                first_seen_ts=now_monotonic,
                last_seen_ts=now_monotonic,
                first_center=bbox_center(det.bbox),
            )
            self._tracks[tid] = track
            det_to_track[det_idx] = track

        # Increment missed_frames on unmatched existing tracks and expire stale ones.
        expired: list[PlateTrack] = []
        for tid in list(self._tracks):
            if tid not in matched_track_ids and tid not in {t.track_id for t in det_to_track.values()}:
                track = self._tracks[tid]
                track.missed_frames += 1
                if track.missed_frames > self._cfg.max_missed_frames:
                    expired.append(self._tracks.pop(tid))

        ordered_det_tracks = [det_to_track[idx] for idx in range(len(detections))]
        return ordered_det_tracks, expired
