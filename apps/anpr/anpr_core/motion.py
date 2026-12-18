"""Cheap ROI-masked motion gate with global brightness jump suppression and fail-open safety."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import cv2
import numpy as np

from anpr_core.config import AdaptiveConfig

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class MotionResult:
    """Output from evaluating one frame in the adaptive motion gate."""

    motion_area_pct: float
    global_jump_detected: bool
    suppressed: bool
    downscaled_gray: np.ndarray | None
    fg_mask: np.ndarray | None
    fail_open: bool = False
    error: str | None = None


def build_roi_mask(
    width: int,
    height: int,
    roi_polygon: list[tuple[float, float]] | None,
    ignore_polygons: list[list[tuple[float, float]]],
) -> tuple[np.ndarray, int]:
    """Build a binary uint8 mask (255 inside active ROI, 0 outside or in ignore regions)."""
    mask = np.zeros((height, width), dtype=np.uint8)
    if roi_polygon is None:
        mask[:, :] = 255
    else:
        pts = np.array(
            [[int(round(x * (width - 1))), int(round(y * (height - 1)))] for x, y in roi_polygon],
            dtype=np.int32,
        )
        cv2.fillPoly(mask, [pts], 255)

    for poly in ignore_polygons:
        pts = np.array(
            [[int(round(x * (width - 1))), int(round(y * (height - 1)))] for x, y in poly],
            dtype=np.int32,
        )
        cv2.fillPoly(mask, [pts], 0)

    active_pixels = int(np.count_nonzero(mask))
    if active_pixels == 0:
        # Fail-safe: never leave zero active ROI pixels.
        mask[:, :] = 255
        active_pixels = width * height
    return mask, active_pixels


def compute_roi_bbox(
    frame_width: int,
    frame_height: int,
    roi_polygon: list[tuple[float, float]] | None,
    margin_ratio: float = 0.10,
) -> tuple[int, int, int, int] | None:
    """
    Compute a padded pixel bounding box for active-mode ROI cropping.
    Returns None if no ROI is defined or the padded box covers >= 90% of frame area.
    """
    if roi_polygon is None or frame_width <= 0 or frame_height <= 0:
        return None
    xs = [x for x, _ in roi_polygon]
    ys = [y for _, y in roi_polygon]
    x1 = int(max(0.0, min(xs) - margin_ratio) * frame_width)
    y1 = int(max(0.0, min(ys) - margin_ratio) * frame_height)
    x2 = int(min(1.0, max(xs) + margin_ratio) * frame_width)
    y2 = int(min(1.0, max(ys) + margin_ratio) * frame_height)
    if x2 - x1 < 64 or y2 - y1 < 32:
        return None
    crop_area = (x2 - x1) * (y2 - y1)
    if crop_area >= 0.90 * (frame_width * frame_height):
        return None
    return (x1, y1, x2, y2)


def compute_motion_outside_boxes(
    fg_mask: np.ndarray | None,
    boxes: list[tuple[int, int, int, int]],
    frame_width: int,
    frame_height: int,
) -> float:
    """
    Compute moving-area percentage inside the ROI excluding already-tracked bounding boxes.
    Used in ACTIVE mode to wake steady-track detector throttling when a new vehicle enters.
    """
    if fg_mask is None or fg_mask.size == 0:
        return 0.0
    mh, mw = fg_mask.shape[:2]
    if not boxes:
        return 100.0 * float(np.count_nonzero(fg_mask)) / float(fg_mask.size)

    work = fg_mask.copy()
    sx = mw / float(max(1, frame_width))
    sy = mh / float(max(1, frame_height))
    for x1, y1, x2, y2 in boxes:
        mx1 = max(0, int(x1 * sx) - 2)
        my1 = max(0, int(y1 * sy) - 2)
        mx2 = min(mw, int(x2 * sx) + 2)
        my2 = min(mh, int(y2 * sy) + 2)
        if mx2 > mx1 and my2 > my1:
            work[my1:my2, mx1:mx2] = 0
    return 100.0 * float(np.count_nonzero(work)) / float(work.size)


class MotionGate:
    """
    Low-cost ROI-masked motion detector with adaptive background modeling,
    shadow filtering, morphological speckle suppression, and global-jump suppression.
    """

    def __init__(self, cfg: AdaptiveConfig) -> None:
        self._lock = threading.Lock()
        self._cfg = cfg
        self._mog2 = self._make_mog2(cfg)
        self._bg_float: np.ndarray | None = None
        self._prev_gray: np.ndarray | None = None
        self._prev_mean_luma: float | None = None
        self._suppressed_until_ts: float = 0.0
        self._mask_shape: tuple[int, int] | None = None
        self._roi_mask: np.ndarray | None = None
        self._roi_pixels: int = 1
        self._open_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        self._close_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))

    @staticmethod
    def _make_mog2(cfg: AdaptiveConfig) -> cv2.BackgroundSubtractorMOG2:
        return cv2.createBackgroundSubtractorMOG2(
            history=cfg.mog2_history,
            varThreshold=cfg.mog2_var_threshold,
            detectShadows=cfg.mog2_detect_shadows,
        )

    def update_config(self, new_cfg: AdaptiveConfig) -> None:
        """Thread-safe hot-reload of motion thresholds, method, and ROI/ignore masks."""
        with self._lock:
            rebuild_mog2 = (
                new_cfg.mog2_history != self._cfg.mog2_history
                or new_cfg.mog2_var_threshold != self._cfg.mog2_var_threshold
                or new_cfg.mog2_detect_shadows != self._cfg.mog2_detect_shadows
            )
            self._cfg = new_cfg
            self._mask_shape = None
            self._roi_mask = None
            if rebuild_mog2:
                self._mog2 = self._make_mog2(new_cfg)

    def _ensure_mask(self, width: int, height: int, cfg: AdaptiveConfig) -> tuple[np.ndarray, int]:
        if self._roi_mask is None or self._mask_shape != (height, width):
            self._roi_mask, self._roi_pixels = build_roi_mask(
                width,
                height,
                cfg.roi_polygon,
                cfg.ignore_polygons,
            )
            self._mask_shape = (height, width)
            self._bg_float = None
            self._prev_gray = None
        return self._roi_mask, self._roi_pixels

    def downscale_gray(self, frame_bgr: np.ndarray) -> np.ndarray:
        """Downscale a BGR frame to motion_width_px grayscale with slight noise blur."""
        with self._lock:
            target_w = self._cfg.motion_width_px
        fh, fw = frame_bgr.shape[:2]
        if fw > target_w and fw > 0:
            new_h = max(16, int(round(fh * (target_w / float(fw)))))
            small = cv2.resize(frame_bgr, (target_w, new_h), interpolation=cv2.INTER_AREA)
        else:
            small = frame_bgr
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
        return cv2.GaussianBlur(gray, (5, 5), 0)

    def evaluate(self, frame_bgr: np.ndarray, now_monotonic: float) -> MotionResult:
        """
        Evaluate frame motion inside ROI. Fails open (fail_open=True) on any unexpected error.
        """
        try:
            with self._lock:
                cfg = self._cfg
                gray = self._downscale_gray_locked(frame_bgr, cfg.motion_width_px)
                mh, mw = gray.shape[:2]
                roi_mask, roi_pixels = self._ensure_mask(mw, mh, cfg)

                mean_luma = float(np.mean(gray))
                global_jump = False
                if self._prev_gray is not None and self._prev_mean_luma is not None:
                    luma_delta = abs(mean_luma - self._prev_mean_luma)
                    frame_delta = cv2.absdiff(gray, self._prev_gray)
                    changed_pct = 100.0 * float(np.count_nonzero(frame_delta > 16)) / float(gray.size)
                    if (
                        luma_delta >= cfg.global_luma_jump_thresh
                        or changed_pct >= cfg.global_change_max_area_pct
                    ):
                        global_jump = True
                        if cfg.global_suppress_sec > 0:
                            self._suppressed_until_ts = now_monotonic + cfg.global_suppress_sec
                            LOGGER.info(
                                "Global brightness jump detected (luma_delta=%.1f, changed=%.1f%%); "
                                "suppressing motion triggers for %.2fs",
                                luma_delta,
                                changed_pct,
                                cfg.global_suppress_sec,
                            )

                self._prev_gray = gray
                self._prev_mean_luma = mean_luma
                suppressed = now_monotonic < self._suppressed_until_ts

                # Accelerate background adaptation during global jumps / suppression so ghost masks fade fast.
                if cfg.motion_method == "mog2":
                    lr = 0.5 if (global_jump or suppressed) else cfg.mog2_learning_rate
                    raw_fg = self._mog2.apply(gray, learningRate=lr)
                    fg = np.where(raw_fg >= 200, 255, 0).astype(np.uint8)
                else:
                    if self._bg_float is None or global_jump:
                        self._bg_float = gray.astype(np.float32)
                        fg = np.zeros_like(gray, dtype=np.uint8)
                    else:
                        alpha = 0.5 if suppressed else cfg.frame_diff_alpha
                        bg_u8 = cv2.convertScaleAbs(self._bg_float)
                        diff = cv2.absdiff(gray, bg_u8)
                        _, thresh_fg = cv2.threshold(diff, cfg.frame_diff_threshold, 255, cv2.THRESH_BINARY)
                        fg = np.asarray(thresh_fg, dtype=np.uint8)
                        cv2.accumulateWeighted(gray, self._bg_float, alpha)

                fg_opened = cv2.morphologyEx(fg, cv2.MORPH_OPEN, self._open_kernel)
                fg_closed = cv2.morphologyEx(fg_opened, cv2.MORPH_CLOSE, self._close_kernel)
                fg_roi = cv2.bitwise_and(fg_closed, roi_mask)
                moving_px = int(np.count_nonzero(fg_roi))
                area_pct = 100.0 * float(moving_px) / float(max(1, roi_pixels))

                return MotionResult(
                    motion_area_pct=area_pct,
                    global_jump_detected=global_jump,
                    suppressed=suppressed,
                    downscaled_gray=gray,
                    fg_mask=fg_roi,
                    fail_open=False,
                    error=None,
                )
        except Exception as exc:
            LOGGER.error("MotionGate error (%s); failing open to ACTIVE", exc)
            return MotionResult(
                motion_area_pct=100.0,
                global_jump_detected=False,
                suppressed=False,
                downscaled_gray=None,
                fg_mask=None,
                fail_open=True,
                error=str(exc),
            )

    @staticmethod
    def _downscale_gray_locked(frame_bgr: np.ndarray, target_w: int) -> np.ndarray:
        fh, fw = frame_bgr.shape[:2]
        if fw > target_w and fw > 0:
            new_h = max(16, int(round(fh * (target_w / float(fw)))))
            small = cv2.resize(frame_bgr, (target_w, new_h), interpolation=cv2.INTER_AREA)
        else:
            small = frame_bgr
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
        return cv2.GaussianBlur(gray, (5, 5), 0)
