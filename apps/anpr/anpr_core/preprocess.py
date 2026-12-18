"""Plate crop extraction, sharpness gating, quality enhancement, and two-line splitting."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np

from anpr_core.config import PipelineConfig
from anpr_core.models import OcrReading


@dataclass(frozen=True)
class CropQuality:
    """Measured dimensions and sharpness metadata for a cropped plate."""

    width: int
    height: int
    laplacian_var: float
    passed_size: bool
    passed_sharpness: bool
    reason: str | None = None


def crop_with_padding(
    frame: np.ndarray,
    bbox: tuple[int, int, int, int],
    pad_x_ratio: float,
    pad_y_ratio: float,
) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """
    Crop a detection bounding box with configurable relative padding, clamped to frame bounds.
    """
    fh, fw = frame.shape[:2]
    x1, y1, x2, y2 = bbox
    w = max(0, x2 - x1)
    h = max(0, y2 - y1)
    pad_x = int(round(w * pad_x_ratio))
    pad_y = int(round(h * pad_y_ratio))

    cx1 = max(0, min(fw, x1 - pad_x))
    cy1 = max(0, min(fh, y1 - pad_y))
    cx2 = max(0, min(fw, x2 + pad_x))
    cy2 = max(0, min(fh, y2 + pad_y))

    if cx2 <= cx1 or cy2 <= cy1:
        return np.empty((0, 0, 3), dtype=frame.dtype), (cx1, cy1, cx2, cy2)
    return frame[cy1:cy2, cx1:cx2].copy(), (cx1, cy1, cx2, cy2)


def compute_laplacian_variance(crop_bgr: np.ndarray) -> float:
    """Measure edge sharpness using the variance of the Laplacian."""
    if crop_bgr.size == 0:
        return 0.0
    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY) if crop_bgr.ndim == 3 else crop_bgr
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def evaluate_crop_quality(
    crop_bgr: np.ndarray,
    frame_width: int,
    cfg: PipelineConfig,
) -> CropQuality:
    """Check whether a plate crop meets size and sharpness thresholds."""
    if crop_bgr.size == 0 or crop_bgr.ndim < 2:
        return CropQuality(0, 0, 0.0, False, False, "empty_crop")

    h, w = crop_bgr.shape[:2]
    if w < cfg.min_plate_width_px or h < cfg.min_plate_height_px:
        return CropQuality(w, h, 0.0, False, False, "too_small")
    if frame_width > 0 and w > int(frame_width * cfg.max_plate_width_ratio):
        return CropQuality(w, h, 0.0, False, False, "too_large")

    lap_var = compute_laplacian_variance(crop_bgr)
    passed_sharpness = lap_var >= cfg.min_laplacian_var
    reason = None if passed_sharpness else "motion_blur"
    return CropQuality(w, h, lap_var, True, passed_sharpness, reason)


def enhance_plate_crop(crop_bgr: np.ndarray, lap_var: float, cfg: PipelineConfig) -> np.ndarray:
    """
    Enhance low-resolution, low-contrast, dim, or slightly soft crops via
    bicubic upscaling, LAB-space CLAHE, and edge-preserving bilateral denoising.
    """
    if cfg.enhance_mode == "off" or crop_bgr.size == 0:
        return crop_bgr

    h, w = crop_bgr.shape[:2]
    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY) if crop_bgr.ndim == 3 else crop_bgr
    mean_luma = float(np.mean(gray))
    std_luma = float(np.std(gray))

    needs_enhance = cfg.enhance_mode == "always" or (
        w < cfg.upscale_below_width_px
        or std_luma < cfg.low_contrast_std_thresh
        or mean_luma < cfg.low_brightness_mean_thresh
        or lap_var < cfg.enhance_below_laplacian_var
    )
    if not needs_enhance:
        return crop_bgr

    out = crop_bgr
    if w < cfg.upscale_target_width_px and w > 0:
        scale = cfg.upscale_target_width_px / float(w)
        new_w = cfg.upscale_target_width_px
        new_h = max(1, int(round(h * scale)))
        out = cv2.resize(out, (new_w, new_h), interpolation=cv2.INTER_CUBIC)

    if out.ndim == 3 and out.shape[2] == 3:
        lab = cv2.cvtColor(out, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4))
        l_eq = clahe.apply(l_ch)
        out = cv2.cvtColor(cv2.merge((l_eq, a_ch, b_ch)), cv2.COLOR_LAB2BGR)

    out = cv2.bilateralFilter(out, d=5, sigmaColor=30, sigmaSpace=30)
    return out


def find_two_line_split_row(crop_bgr: np.ndarray) -> tuple[int, bool]:
    """
    Locate the horizontal inter-line energy valley of a two-line plate using
    horizontal gradient (|Sobel_x|) row energy.

    Returns (split_row_y, has_clear_valley).
    """
    h, w = crop_bgr.shape[:2]
    if h < 16 or w < 16:
        return h // 2, False

    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY) if crop_bgr.ndim == 3 else crop_bgr
    sobel_x = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    # Ignore left/right 8% plate borders/rivets when profiling character strokes.
    x_start = int(w * 0.08)
    x_end = max(x_start + 1, int(w * 0.92))
    row_energy = np.mean(sobel_x[:, x_start:x_end], axis=1)

    k = max(3, (h // 18) | 1)
    kernel = np.ones(k, dtype=np.float32) / float(k)
    smoothed = np.convolve(row_energy, kernel, mode="same")

    y_min = max(1, int(h * 0.30))
    y_max = min(h - 1, int(h * 0.70))
    if y_max <= y_min:
        return h // 2, False

    mid_slice = smoothed[y_min:y_max]
    valley_rel = int(np.argmin(mid_slice))
    split_y = y_min + valley_rel
    valley_val = float(smoothed[split_y])

    top_peak = float(np.max(smoothed[:split_y])) if split_y > 0 else 0.0
    bottom_peak = float(np.max(smoothed[split_y + 1 :])) if split_y + 1 < h else 0.0
    min_peak = min(top_peak, bottom_peak)
    has_clear_valley = min_peak > 1e-3 and valley_val <= 0.75 * min_peak
    return split_y, has_clear_valley


def recognize_plate_crop(
    crop_bgr: np.ndarray,
    lap_var: float,
    cfg: PipelineConfig,
    ocr_fn: Callable[[np.ndarray], OcrReading | None],
) -> OcrReading | None:
    """
    Preprocess a crop (if degraded), handle two-line splitting/merging, and run OCR.
    """
    prepared = enhance_plate_crop(crop_bgr, lap_var, cfg)
    h, w = prepared.shape[:2]
    if h == 0 or w == 0:
        return None

    aspect = w / float(h)
    if (
        cfg.two_line_split_enabled
        and aspect <= cfg.two_line_max_aspect_ratio
        and h >= cfg.two_line_min_height_px
    ):
        split_y, clear_valley = find_two_line_split_row(prepared)
        if clear_valley:
            overlap = max(1, int(round(0.03 * h)))
            top_crop = prepared[: min(h, split_y + overlap)]
            bot_crop = prepared[max(0, split_y - overlap) :]
            top_res = ocr_fn(top_crop)
            bot_res = ocr_fn(bot_crop)
            if top_res is not None and bot_res is not None and top_res.text and bot_res.text:
                merged_text = f"{top_res.text}{bot_res.text}"
                merged_probs = [*top_res.char_confidences, *bot_res.char_confidences]
                avg = sum(merged_probs) / len(merged_probs)
                merged = OcrReading(text=merged_text, char_confidences=merged_probs, avg_confidence=avg)

                # Guard borderline aspect ratios (e.g. tilted single-line plates) against split regressions.
                if aspect >= 1.75:
                    single = ocr_fn(prepared)
                    if single is not None and single.avg_confidence > merged.avg_confidence + 0.08:
                        return single
                return merged

    return ocr_fn(prepared)
