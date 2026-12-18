"""Phase 1: Bike and small-plate detection recall (two-stage zoom, tiling, filtering, recovery)."""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np
from open_image_models.detection.core.base import BoundingBox, DetectionResult

from anpr_core.config import PlateCoverageConfig

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class RecoveredDetection:
    """Recovered plate detection with vehicle-relative metadata."""

    detection: DetectionResult
    source_stage: Literal["vehicle_zoom", "tile_zoom", "buffer_recovery"]
    side: Literal["front", "rear", "unknown"] = "unknown"
    partial_plate: bool = False


def is_plausible_plate_box(
    bbox: tuple[int, int, int, int],
    frame_w: int,
    frame_h: int,
    cfg: PlateCoverageConfig,
) -> bool:
    """
    Reject obvious false plates (stickers, billboards, roof text) by pixel size,
    aspect ratio, and vertical position.
    """
    x1, y1, x2, y2 = bbox
    bw = x2 - x1
    bh = y2 - y1
    if bw < 28 or bh < 14:
        return False
    if bw > int(0.85 * frame_w) or bh > int(0.65 * frame_h):
        return False
    aspect = bw / float(max(1, bh))
    if aspect < cfg.min_aspect_ratio or aspect > cfg.max_aspect_ratio:
        return False
    # Reject detections in the top 10% sky/header band of road/gate frames
    cy = (y1 + y2) / 2.0
    if cy < 0.08 * frame_h:
        return False
    return True


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(1, (ax2 - ax1) * (ay2 - ay1))
    area_b = max(1, (bx2 - bx1) * (by2 - by1))
    return inter / float(area_a + area_b - inter)


def _generate_zoom_tiles(
    frame_w: int,
    frame_h: int,
    overlap: float = 0.20,
) -> list[tuple[int, int, int, int]]:
    """
    Generate overlapping ROI tiles:
    1. Central lower vehicle zone first (where bike/auto rear plates appear),
    2. 2x2 overlapping grid across the frame.
    """
    tiles: list[tuple[int, int, int, int]] = [
        (int(0.20 * frame_w), int(0.25 * frame_h), int(0.80 * frame_w), int(0.88 * frame_h)),
    ]
    step_x = int(frame_w * (0.5 - overlap / 2.0))
    step_y = int(frame_h * (0.5 - overlap / 2.0))
    tile_w = int(frame_w * (0.5 + overlap / 2.0))
    tile_h = int(frame_h * (0.5 + overlap / 2.0))
    for gy in (0, step_y):
        for gx in (0, step_x):
            x1 = max(0, min(frame_w - tile_w, gx))
            y1 = max(0, min(frame_h - tile_h, gy))
            tiles.append((x1, y1, min(frame_w, x1 + tile_w), min(frame_h, y1 + tile_h)))
    return tiles


def recover_missed_plates(
    frame_bgr: np.ndarray,
    detect_fn: Callable[[np.ndarray], list[DetectionResult]],
    cfg: PlateCoverageConfig,
    vehicle_boxes: list[tuple[int, int, int, int]] | None = None,
) -> list[RecoveredDetection]:
    """
    Run two-stage vehicle/tile zoom recovery ONLY when full-frame detector missed.
    Upscaling small ROIs raises effective plate pixel resolution before running the
    existing plate detector unchanged.
    """
    if cfg.mode == "off" or frame_bgr.size == 0:
        return []

    t0 = time.perf_counter()
    fh, fw = frame_bgr.shape[:2]
    candidates: list[RecoveredDetection] = []

    rois: list[tuple[tuple[int, int, int, int], Literal["vehicle_zoom", "tile_zoom"]]] = []
    if cfg.enable_vehicle_zoom and vehicle_boxes:
        for vx1, vy1, vx2, vy2 in vehicle_boxes:
            vw, vh = vx2 - vx1, vy2 - vy1
            if vw > 20 and vh > 20:
                # Rear/lower region first, then whole vehicle crop
                lower = (
                    max(0, vx1 + int(0.10 * vw)),
                    max(0, vy1 + int(0.38 * vh)),
                    min(fw, vx2 - int(0.10 * vw)),
                    min(fh, vy2),
                )
                rois.append((lower, "vehicle_zoom"))
                rois.append(((max(0, vx1), max(0, vy1), min(fw, vx2), min(fh, vy2)), "vehicle_zoom"))

    if cfg.enable_tile_fallback:
        for tile in _generate_zoom_tiles(fw, fh, overlap=cfg.tile_overlap):
            rois.append((tile, "tile_zoom"))

    seen_boxes: list[tuple[int, int, int, int]] = []
    for (rx1, ry1, rx2, ry2), stage in rois:
        if (time.perf_counter() - t0) * 1000.0 > cfg.timeout_ms:
            LOGGER.debug("Coverage zoom recovery hit timeout_ms=%.1f", cfg.timeout_ms)
            break
        rw, rh = rx2 - rx1, ry2 - ry1
        if rw < 40 or rh < 40:
            continue

        roi_crop = frame_bgr[ry1:ry2, rx1:rx2]
        scale = 1.0
        if rw < 608:
            scale = min(2.5, 608.0 / float(rw))
            roi_input = cv2.resize(
                roi_crop,
                (int(round(rw * scale)), int(round(rh * scale))),
                interpolation=cv2.INTER_LINEAR,
            )
        else:
            roi_input = roi_crop

        dets = detect_fn(roi_input)
        for d in dets:
            bx1 = int(round(d.bounding_box.x1 / scale)) + rx1
            by1 = int(round(d.bounding_box.y1 / scale)) + ry1
            bx2 = int(round(d.bounding_box.x2 / scale)) + rx1
            by2 = int(round(d.bounding_box.y2 / scale)) + ry1
            mapped = (max(0, bx1), max(0, by1), min(fw, bx2), min(fh, by2))

            if cfg.reject_implausible_boxes and not is_plausible_plate_box(mapped, fw, fh, cfg):
                continue
            if any(_iou(mapped, prev) > 0.45 for prev in seen_boxes):
                continue

            seen_boxes.append(mapped)
            re_det = DetectionResult(
                label=d.label,
                confidence=d.confidence,
                bounding_box=BoundingBox(x1=mapped[0], y1=mapped[1], x2=mapped[2], y2=mapped[3]),
            )
            candidates.append(RecoveredDetection(detection=re_det, source_stage=stage))
        if candidates and stage == "vehicle_zoom":
            break

    return candidates


class VehicleRecoveryBuffer:
    """Bounded ring buffer of sharpest frames for plate-less vehicle recovery."""

    def __init__(self, maxlen: int = 8) -> None:
        self._frames: deque[tuple[float, np.ndarray]] = deque(maxlen=max(1, maxlen))

    def push(self, frame_bgr: np.ndarray) -> None:
        """Compute sharpness and retain top frames up to maxlen."""
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        self._frames.append((sharpness, frame_bgr))

    def recover_best(
        self,
        detect_fn: Callable[[np.ndarray], list[DetectionResult]],
        cfg: PlateCoverageConfig,
    ) -> list[RecoveredDetection]:
        """Retry detection on the sharpest buffered frames before emitting NO_PLATE."""
        if not self._frames:
            return []
        ordered = sorted(self._frames, key=lambda item: item[0], reverse=True)
        for _sharp, frame in ordered[:3]:
            found = recover_missed_plates(frame, detect_fn, cfg)
            if found:
                return [
                    RecoveredDetection(
                        detection=r.detection,
                        source_stage="buffer_recovery",
                        side=r.side,
                        partial_plate=r.partial_plate,
                    )
                    for r in found
                ]
        return []


def check_partial_occlusion(crop_bgr: np.ndarray, text: str) -> bool:
    """Flag partial/occluded plates (never guess missing characters)."""
    cleaned = "".join(ch for ch in text.upper() if ch.isalnum())
    if len(cleaned) < 6:
        return True
    if crop_bgr.size > 0:
        gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
        # Check if left or right 15% edge is completely dark/occluded
        w = gray.shape[1]
        if w >= 20:
            left_std = float(np.std(gray[:, : max(3, int(0.12 * w))]))
            right_std = float(np.std(gray[:, -max(3, int(0.12 * w)) :]))
            if left_std < 4.0 or right_std < 4.0:
                return True
    return False
