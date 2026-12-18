"""Phase 3: Plate color hints, condition preprocessing, category thresholds, and hard cases."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np

from anpr_core.config import PlateCoverageConfig

LOGGER = logging.getLogger(__name__)

PlateColor = Literal["white", "yellow", "green", "black", "red", "other"]
PlateCategoryHint = Literal["private", "commercial", "ev", "rental", "official", "unknown"]
ConditionProfile = Literal["normal", "night_low_light", "glare", "blur_or_mud"]


@dataclass(frozen=True)
class PlateColorHint:
    """Supporting color signal and category hint (never used as a hard gate)."""

    color: PlateColor
    plate_type_hint: PlateCategoryHint


def classify_plate_color(crop_bgr: np.ndarray) -> PlateColorHint:
    """Classify plate background color (white, yellow, green, black, red) as a supporting hint."""
    if crop_bgr.size == 0:
        return PlateColorHint("other", "unknown")

    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    h_med = float(np.median(hsv[:, :, 0]))
    s_med = float(np.median(hsv[:, :, 1]))
    v_med = float(np.median(hsv[:, :, 2]))

    if v_med < 70.0 and s_med < 70.0:
        return PlateColorHint("black", "rental")
    if s_med < 45.0 and v_med >= 135.0:
        return PlateColorHint("white", "private")
    if 15.0 <= h_med <= 38.0 and s_med >= 70.0 and v_med >= 90.0:
        return PlateColorHint("yellow", "commercial")
    if 40.0 <= h_med <= 85.0 and s_med >= 60.0 and v_med >= 65.0:
        return PlateColorHint("green", "ev")
    if (h_med <= 12.0 or h_med >= 165.0) and s_med >= 75.0 and v_med >= 75.0:
        return PlateColorHint("red", "official")
    return PlateColorHint("other", "unknown")


def select_and_apply_condition_profile(crop_bgr: np.ndarray) -> tuple[np.ndarray, ConditionProfile]:
    """
    Choose a classical preprocessing profile from crop statistics (always keeping original
    untouched). Never uses generative models that could invent characters.
    """
    if crop_bgr.size == 0:
        return crop_bgr, "normal"

    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    mean_v = float(np.mean(gray))
    std_v = float(np.std(gray))
    glare_frac = float(np.mean(gray >= 245))
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())

    if glare_frac > 0.22:
        compressed = np.clip(crop_bgr.astype(np.float32) * 0.85, 0, 235).astype(np.uint8)
        lab = cv2.cvtColor(compressed, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(4, 4))
        out = cv2.cvtColor(cv2.merge((clahe.apply(l_ch), a_ch, b_ch)), cv2.COLOR_LAB2BGR)
        LOGGER.debug("Applied glare profile (glare_frac=%.2f)", glare_frac)
        return out, "glare"

    if mean_v < 75.0 or std_v < 24.0:
        inv_gamma = 1.0 / 0.65
        table = np.array([((i / 255.0) ** inv_gamma) * 255 for i in range(256)], dtype=np.uint8)
        lifted = cv2.LUT(crop_bgr, table)
        lab = cv2.cvtColor(lifted, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(4, 4))
        out = cv2.cvtColor(cv2.merge((clahe.apply(l_ch), a_ch, b_ch)), cv2.COLOR_LAB2BGR)
        LOGGER.debug("Applied night_low_light profile (mean_v=%.1f, std_v=%.1f)", mean_v, std_v)
        return out, "night_low_light"

    if lap_var < 90.0:
        blurred = cv2.GaussianBlur(crop_bgr, (0, 0), 1.2)
        sharpened = cv2.addWeighted(crop_bgr, 1.35, blurred, -0.35, 0)
        denoised = cv2.bilateralFilter(sharpened, 5, 35, 35)
        LOGGER.debug("Applied blur_or_mud profile (lap_var=%.1f)", lap_var)
        return denoised, "blur_or_mud"

    return crop_bgr, "normal"


def evaluate_category_confidence(
    confidence: float,
    category: str,
    cfg: PlateCoverageConfig,
) -> Literal["verified", "unverified"]:
    """
    Compare OCR confidence against per-category threshold.
    Unverified reads are stored for review and blocked from gate/relay triggers.
    """
    thresh = cfg.category_thresholds.get(category, cfg.category_thresholds.get("car", 0.70))
    return "verified" if confidence >= thresh else "unverified"


def sanitize_non_hsrp_text(raw_text: str) -> tuple[str, bool]:
    """
    Safely handle non-HSRP or regional-script OCR strings without crashing.
    Returns (ascii_alnum_text, is_nonstandard).
    """
    if not raw_text:
        return "", True
    has_non_ascii = any(ord(ch) > 127 for ch in raw_text)
    cleaned = "".join(ch for ch in raw_text.upper() if ch.isascii() and ch.isalnum())
    return cleaned, (has_non_ascii or len(cleaned) < 6)


def save_hard_case(
    crop_bgr: np.ndarray,
    metadata: dict[str, Any],
    review_dir: Path,
) -> Path | None:
    """Save ambiguous, low-confidence, or NO_PLATE crop + JSON metadata for training."""
    if crop_bgr.size == 0:
        return None
    review_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    stem = f"{now.strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
    img_path = review_dir / f"{stem}.jpg"
    meta_path = review_dir / f"{stem}.json"
    if not cv2.imwrite(str(img_path), crop_bgr):
        return None
    payload = {
        "ts_utc": now.isoformat().replace("+00:00", "Z"),
        "image_file": img_path.name,
        "label": str(metadata.get("label", "")),
        **metadata,
    }
    meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return img_path
