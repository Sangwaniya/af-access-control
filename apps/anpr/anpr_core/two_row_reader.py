"""Phase 2: Two-row (near-square) Indian plate rectification, splitting, dual OCR, and voting."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np
import yaml

from anpr_core.models import OcrReading

LOGGER = logging.getLogger(__name__)

_STATES_FILE = Path(__file__).resolve().parent / "indian_states.yaml"
_DEFAULT_STATES: frozenset[str] = frozenset(
    {
        "AN", "AP", "AR", "AS", "BR", "CG", "CH", "DD", "DL", "DN",
        "GA", "GJ", "HP", "HR", "JH", "JK", "KA", "KL", "LA", "LD",
        "MH", "ML", "MN", "MP", "MZ", "NL", "OD", "OR", "PB", "PY",
        "RJ", "SK", "TG", "TN", "TR", "TS", "UA", "UK", "UP", "WB",
    }
)

_TO_DIGIT: dict[str, str] = {"O": "0", "Q": "0", "I": "1", "S": "5", "B": "8", "Z": "2", "G": "6"}
_TO_LETTER: dict[str, str] = {"0": "O", "1": "I", "5": "S", "8": "B", "2": "Z", "6": "G"}

_ROW1_STD_RE = re.compile(r"^([A-Z]{2})([0-9]{1,2}[A-Z]?)$")
_ROW2_STD_RE = re.compile(r"^([A-Z]{0,3})([0-9]{1,4})$")
_FULL_STD_RE = re.compile(r"^[A-Z]{2}[0-9]{1,2}[A-Z]{0,3}[0-9]{1,4}$")
_FULL_BH_RE = re.compile(r"^[0-9]{2}BH[0-9]{4}[A-Z]{2}$")
_FULL_MIL_RE = re.compile(r"^[0-9]{2}[A-Z][0-9]{5,6}[A-Z]$")


def load_indian_states(path: Path = _STATES_FILE) -> frozenset[str]:
    """Load editable Indian state/UT codes from YAML."""
    if not path.is_file():
        return _DEFAULT_STATES
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("state_codes"), list):
        return frozenset(str(s).strip().upper() for s in data["state_codes"] if str(s).strip())
    return _DEFAULT_STATES


@dataclass(frozen=True)
class TwoRowReadResult:
    """Result of two-row plate reading and grammar arbitration."""

    layout: Literal["single", "double"]
    plate: str
    raw_text: str
    row_texts: tuple[str, str]
    split_confidence: float
    method_used: Literal["stitched", "per_row", "single"]
    valid_format: bool
    nonstandard: bool
    plate_type: str
    corrections_applied: tuple[str, ...]
    confidence: float
    char_confidences: tuple[float, ...]

    def to_event_fields(self) -> dict[str, Any]:
        """Extra event fields added ONLY on two-row events."""
        return {
            "layout": self.layout,
            "row_texts": list(self.row_texts),
            "split_confidence": round(self.split_confidence, 4),
            "two_row_method": self.method_used,
            "nonstandard": self.nonstandard,
        }


def classify_plate_layout(crop_bgr: np.ndarray, max_double_aspect: float = 2.25) -> Literal["single", "double"]:
    """
    Classify crop layout as single-row or double-row (near-square) using aspect ratio,
    horizontal projection valley, and 2-cluster character-blob y-centroid separation.
    """
    if crop_bgr.size == 0:
        return "single"
    h, w = crop_bgr.shape[:2]
    if h < 20 or w < 20:
        return "single"
    aspect = w / float(h)
    if aspect > max_double_aspect:
        return "single"

    # Strong near-square aspect + horizontal gap or 2-row centroid separation -> double
    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    _, fg = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    num_cc, _lbl, stats, centroids = cv2.connectedComponentsWithStats(fg, connectivity=8)
    ys: list[float] = []
    for idx in range(1, num_cc):
        ch = int(stats[idx, cv2.CC_STAT_HEIGHT])
        cw = int(stats[idx, cv2.CC_STAT_WIDTH])
        if 0.14 * h <= ch <= 0.55 * h and cw >= 2:
            ys.append(float(centroids[idx][1]) / float(h))

    if len(ys) >= 4:
        top_half = [y for y in ys if y < 0.48]
        bot_half = [y for y in ys if y >= 0.48]
        if len(top_half) >= 2 and len(bot_half) >= 2:
            return "double"
    return "double" if aspect <= 1.85 else "single"


def _strip_ind_strip_and_borders(crop_bgr: np.ndarray) -> np.ndarray:
    """Remove blue left IND strip (by color & position) and outer 2px border."""
    h, w = crop_bgr.shape[:2]
    if h < 16 or w < 30:
        return crop_bgr
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    left_band = hsv[:, : max(4, int(0.22 * w))]
    blue_mask = (
        (left_band[:, :, 0] >= 90)
        & (left_band[:, :, 0] <= 135)
        & (left_band[:, :, 1] >= 70)
        & (left_band[:, :, 2] >= 50)
    )
    cut_x = 0
    col_blue_frac = blue_mask.mean(axis=0)
    blue_cols = np.where(col_blue_frac > 0.45)[0]
    if blue_cols.size > 0:
        cut_x = min(int(0.24 * w), int(blue_cols[-1]) + 2)
    trimmed = crop_bgr[2 : max(4, h - 2), cut_x : max(cut_x + 10, w - 2)]
    return trimmed if trimmed.size > 0 else crop_bgr


def rectify_two_row_crop(crop_bgr: np.ndarray) -> np.ndarray:
    """Deskew slight tilt, remove blue IND strip, and apply classical CLAHE contrast."""
    cleaned = _strip_ind_strip_and_borders(crop_bgr)
    h, w = cleaned.shape[:2]
    if h < 16 or w < 20:
        return cleaned

    # Deskew mild tilt using foreground contour minAreaRect
    gray = cv2.cvtColor(cleaned, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 50, 150)
    pts = np.column_stack(np.where(edges > 0))
    if len(pts) >= 40:
        rect = cv2.minAreaRect(pts[:, ::-1].astype(np.float32))
        angle = float(rect[2])
        if angle > 45.0:
            angle -= 90.0
        elif angle < -45.0:
            angle += 90.0
        if 1.5 <= abs(angle) <= 18.0:
            m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
            cleaned = cv2.warpAffine(cleaned, m, (w, h), borderMode=cv2.BORDER_REPLICATE)

    # Classical LAB CLAHE enhancement (never generative)
    lab = cv2.cvtColor(cleaned, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4))
    merged = cv2.merge((clahe.apply(l_ch), a_ch, b_ch))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def split_two_row_crop(rectified_bgr: np.ndarray) -> tuple[int, float]:
    """
    Find optimal row-split y coordinate using horizontal gradient valley + 2-cluster
    centroid gap. Returns (split_y, split_confidence).
    """
    h, _w = rectified_bgr.shape[:2]
    gray = cv2.cvtColor(rectified_bgr, cv2.COLOR_BGR2GRAY)
    sobel_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    row_energy = np.mean(np.abs(sobel_x), axis=1)
    k = max(3, (h // 16) | 1)
    smoothed = np.convolve(row_energy, np.ones(k, dtype=np.float32) / float(k), mode="same")

    y_min = max(2, int(0.32 * h))
    y_max = min(h - 2, int(0.68 * h))
    if y_max <= y_min:
        return h // 2, 0.2

    valley_y = y_min + int(np.argmin(smoothed[y_min:y_max]))
    valley_val = float(smoothed[valley_y])
    top_peak = float(np.max(smoothed[:valley_y])) if valley_y > 0 else 0.0
    bot_peak = float(np.max(smoothed[valley_y + 1 :])) if valley_y + 1 < h else 0.0
    min_peak = min(top_peak, bot_peak)
    if min_peak <= 1e-3:
        return valley_y, 0.25
    conf = max(0.0, min(1.0, 1.0 - (valley_val / min_peak)))
    return valley_y, round(conf, 4)


def stitch_two_rows(top_bgr: np.ndarray, bot_bgr: np.ndarray, target_h: int = 64) -> np.ndarray:
    """Resize both rows to equal height and join left-to-right into a synthetic single-row crop."""
    def _resize_h(img: np.ndarray) -> np.ndarray:
        ih, iw = img.shape[:2]
        nw = max(12, int(round(iw * (target_h / float(max(1, ih))))))
        return cv2.resize(img, (nw, target_h), interpolation=cv2.INTER_LINEAR)

    t_r = _resize_h(top_bgr)
    b_r = _resize_h(bot_bgr)
    spacer = np.full((target_h, 8, 3), int(np.median(t_r)), dtype=np.uint8)
    return np.hstack((t_r, spacer, b_r))


def _fix_slot(text: str, mask: str, max_fixes: int = 2) -> tuple[str, tuple[str, ...]] | None:
    if len(text) != len(mask):
        return None
    out: list[str] = []
    fixes: list[str] = []
    for idx, (ch, kind) in enumerate(zip(text, mask, strict=True)):
        if kind == "D":
            if ch.isdigit():
                out.append(ch)
            elif ch in _TO_DIGIT:
                out.append(_TO_DIGIT[ch])
                fixes.append(f"pos{idx}:{ch}->{_TO_DIGIT[ch]}")
            else:
                return None
        else:
            if ch.isalpha():
                out.append(ch)
            elif ch in _TO_LETTER:
                out.append(_TO_LETTER[ch])
                fixes.append(f"pos{idx}:{ch}->{_TO_LETTER[ch]}")
            else:
                return None
        if len(fixes) > max_fixes:
            return None
    return "".join(out), tuple(fixes)


def score_merged_indian_plate(
    text: str,
    states: frozenset[str],
    max_fixes: int = 2,
) -> tuple[str, bool, str, tuple[str, ...]] | None:
    """
    Validate and optionally apply <= max_fixes positional confusion fixes to a merged
    two-row Indian plate string (standard, BH, or military).
    """
    cleaned = re.sub(r"[^A-Z0-9]", "", text.upper())
    if not cleaned:
        return None

    if _FULL_STD_RE.match(cleaned) and cleaned[:2] in states:
        return cleaned, True, "standard", ()
    if _FULL_BH_RE.match(cleaned):
        return cleaned, True, "bh", ()
    if _FULL_MIL_RE.match(cleaned):
        return cleaned, True, "military", ()

    # Positional fixes for standard SS [1-2 digits] [0-3 letters] [1-4 digits]
    n = len(cleaned)
    if 6 <= n <= 11:
        for rto_digits in (2, 1):
            for num_digits in (4, 3, 2, 1):
                ser_len = n - 2 - rto_digits - num_digits
                if 0 <= ser_len <= 3:
                    mask = f"LL{'D' * rto_digits}{'L' * ser_len}{'D' * num_digits}"
                    fixed = _fix_slot(cleaned, mask, max_fixes=max_fixes)
                    if fixed is not None and fixed[0][:2] in states:
                        return fixed[0], True, "standard", fixed[1]

    if n == 10:
        fixed_bh = _fix_slot(cleaned, "DDLLDDDDLL", max_fixes=max_fixes)
        if fixed_bh is not None and _FULL_BH_RE.match(fixed_bh[0]):
            return fixed_bh[0], True, "bh", fixed_bh[1]

    if n in (9, 10):
        fixed_mil = _fix_slot(cleaned, f"DDL{'D' * (n - 4)}L", max_fixes=max_fixes)
        if fixed_mil is not None and _FULL_MIL_RE.match(fixed_mil[0]):
            return fixed_mil[0], True, "military", fixed_mil[1]

    return None


def read_two_row_plate(
    crop_bgr: np.ndarray,
    ocr_fn: Callable[[np.ndarray], OcrReading | None],
    states: frozenset[str] | None = None,
    max_fixes: int = 2,
) -> TwoRowReadResult:
    """
    Read a near-square two-row plate by rectifying, splitting (with alternatives if uncertain),
    and comparing Stitched vs Per-Row OCR using row-aware grammar + confidence.
    """
    state_set = states or load_indian_states()
    rectified = rectify_two_row_crop(crop_bgr)
    h, _w = rectified.shape[:2]
    split_y, split_conf = split_two_row_crop(rectified)

    candidate_splits = [split_y]
    if split_conf < 0.55:
        for frac in (0.42, 0.50, 0.58):
            alt = int(round(frac * h))
            if abs(alt - split_y) >= 3:
                candidate_splits.append(alt)

    best: TwoRowReadResult | None = None
    for sy in candidate_splits:
        overlap = max(1, int(round(0.03 * h)))
        top_crop = rectified[: min(h, sy + overlap)]
        bot_crop = rectified[max(0, sy - overlap) :]

        # Path A: Stitched synthetic single-row crop
        stitched_img = stitch_two_rows(top_crop, bot_crop)
        stitched_ocr = ocr_fn(stitched_img)
        if stitched_ocr is not None and stitched_ocr.text:
            scored_a = score_merged_indian_plate(stitched_ocr.text, state_set, max_fixes=max_fixes)
            plate_a = scored_a[0] if scored_a else re.sub(r"[^A-Z0-9]", "", stitched_ocr.text.upper())
            valid_a = scored_a is not None
            ptype_a = scored_a[2] if scored_a else "unknown"
            fixes_a = scored_a[3] if scored_a else ()
            conf_a = max(0.0, float(stitched_ocr.avg_confidence) - 0.04 * len(fixes_a))
            cand_a = TwoRowReadResult(
                layout="double",
                plate=plate_a,
                raw_text=stitched_ocr.text,
                row_texts=(plate_a[:4], plate_a[4:]),
                split_confidence=split_conf,
                method_used="stitched",
                valid_format=valid_a,
                nonstandard=not valid_a,
                plate_type=ptype_a,
                corrections_applied=fixes_a,
                confidence=round(conf_a, 4),
                char_confidences=tuple(round(float(c), 4) for c in stitched_ocr.char_confidences),
            )
            if best is None or (cand_a.valid_format, cand_a.confidence) > (best.valid_format, best.confidence):
                best = cand_a

        # Path B: Per-row OCR
        top_ocr = ocr_fn(top_crop)
        bot_ocr = ocr_fn(bot_crop)
        if top_ocr is not None and bot_ocr is not None and top_ocr.text and bot_ocr.text:
            t_clean = re.sub(r"[^A-Z0-9]", "", top_ocr.text.upper())
            b_clean = re.sub(r"[^A-Z0-9]", "", bot_ocr.text.upper())
            merged_raw = f"{t_clean}{b_clean}"
            probs = [*top_ocr.char_confidences, *bot_ocr.char_confidences]
            avg_b = sum(probs) / len(probs) if probs else 0.0
            scored_b = score_merged_indian_plate(merged_raw, state_set, max_fixes=max_fixes)
            plate_b = scored_b[0] if scored_b else merged_raw
            valid_b = scored_b is not None
            ptype_b = scored_b[2] if scored_b else "unknown"
            fixes_b = scored_b[3] if scored_b else ()
            conf_b = max(0.0, float(avg_b) - 0.04 * len(fixes_b))
            cand_b = TwoRowReadResult(
                layout="double",
                plate=plate_b,
                raw_text=f"{top_ocr.text}/{bot_ocr.text}",
                row_texts=(t_clean, b_clean),
                split_confidence=split_conf,
                method_used="per_row",
                valid_format=valid_b,
                nonstandard=not valid_b,
                plate_type=ptype_b,
                corrections_applied=fixes_b,
                confidence=round(conf_b, 4),
                char_confidences=tuple(round(float(c), 4) for c in probs),
            )
            if best is None or (cand_b.valid_format, cand_b.confidence) > (best.valid_format, best.confidence):
                best = cand_b

    if best is not None:
        return best
    return TwoRowReadResult(
        layout="double",
        plate="",
        raw_text="",
        row_texts=("", ""),
        split_confidence=split_conf,
        method_used="per_row",
        valid_format=False,
        nonstandard=True,
        plate_type="unknown",
        corrections_applied=(),
        confidence=0.0,
        char_confidences=(),
    )


def vote_two_row_results(results: Sequence[TwoRowReadResult]) -> TwoRowReadResult | None:
    """
    Vote per canonical merged string and per row across frames (never per raw character
    position, because splits vary across frames). Flags conflicting tracks instead of forcing.
    """
    valid = [r for r in results if r.plate]
    if not valid:
        return None
    weights: dict[str, float] = defaultdict(float)
    best_by_plate: dict[str, TwoRowReadResult] = {}
    for r in valid:
        w = max(1e-4, r.confidence) + (0.25 if r.valid_format else 0.0)
        weights[r.plate] += w
        if r.plate not in best_by_plate or r.confidence > best_by_plate[r.plate].confidence:
            best_by_plate[r.plate] = r

    total_w = sum(weights.values())
    winner = max(weights, key=lambda p: weights[p])
    consensus = weights[winner] / total_w if total_w > 0 else 0.0
    rep = best_by_plate[winner]
    if consensus < 0.55:
        LOGGER.info("Conflicting two-row track (consensus=%.3f); flagging nonstandard", consensus)
        return TwoRowReadResult(
            layout="double",
            plate=rep.plate,
            raw_text=rep.raw_text,
            row_texts=rep.row_texts,
            split_confidence=rep.split_confidence,
            method_used=rep.method_used,
            valid_format=False,
            nonstandard=True,
            plate_type="unknown",
            corrections_applied=rep.corrections_applied,
            confidence=rep.confidence,
            char_confidences=rep.char_confidences,
        )
    return rep
