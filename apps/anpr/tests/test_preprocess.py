"""Tests for crop padding, sharpness gate, enhancement, and two-line plate splitting."""

from __future__ import annotations

import cv2
import numpy as np

from anpr_core.config import PipelineConfig
from anpr_core.models import OcrReading
from anpr_core.preprocess import (
    crop_with_padding,
    enhance_plate_crop,
    evaluate_crop_quality,
    find_two_line_split_row,
    recognize_plate_crop,
)
from tests.conftest import make_sharp_plate_crop


def test_crop_with_padding_clamps_to_frame_bounds() -> None:
    frame = np.zeros((100, 200, 3), dtype=np.uint8)
    crop, box = crop_with_padding(frame, (2, 2, 102, 42), pad_x_ratio=0.1, pad_y_ratio=0.2)
    assert box == (0, 0, 112, 50)
    assert crop.shape == (50, 112, 3)


def test_quality_gate_rejects_blur_and_small_crops() -> None:
    cfg = PipelineConfig(min_plate_width_px=80, min_plate_height_px=20, min_laplacian_var=40.0)
    sharp = make_sharp_plate_crop("MH12AB1234", width=240, height=64)
    q_sharp = evaluate_crop_quality(sharp, frame_width=1280, cfg=cfg)
    assert q_sharp.passed_size is True
    assert q_sharp.passed_sharpness is True

    blurry = cv2.GaussianBlur(sharp, (25, 25), 9.0)
    q_blur = evaluate_crop_quality(blurry, frame_width=1280, cfg=cfg)
    assert q_blur.passed_size is True
    assert q_blur.passed_sharpness is False
    assert q_blur.reason == "motion_blur"

    tiny = np.zeros((15, 50, 3), dtype=np.uint8)
    q_tiny = evaluate_crop_quality(tiny, frame_width=1280, cfg=cfg)
    assert q_tiny.passed_size is False
    assert q_tiny.reason == "too_small"


def test_enhance_upscales_and_brightens_low_quality_crop() -> None:
    cfg = PipelineConfig(
        enhance_mode="auto",
        upscale_below_width_px=160,
        upscale_target_width_px=220,
    )
    dim_small = np.full((32, 96, 3), 25, dtype=np.uint8)
    cv2.putText(dim_small, "MH12", (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (55, 55, 55), 2)
    enhanced = enhance_plate_crop(dim_small, lap_var=20.0, cfg=cfg)
    assert enhanced.shape[1] == 220
    assert float(np.mean(enhanced)) > float(np.mean(dim_small))


def test_two_line_split_and_merge_ocr() -> None:
    # Build synthetic two-line Indian plate (aspect ratio ~1.5).
    plate = np.full((120, 180, 3), 240, dtype=np.uint8)
    cv2.putText(plate, "MH12", (28, 45), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (15, 15, 15), 3)
    cv2.putText(plate, "AB1234", (12, 102), cv2.FONT_HERSHEY_SIMPLEX, 1.05, (15, 15, 15), 3)

    split_y, has_valley = find_two_line_split_row(plate)
    assert has_valley is True
    assert 42 <= split_y <= 78

    calls: list[int] = []

    def fake_ocr(img: np.ndarray) -> OcrReading | None:
        calls.append(img.shape[0])
        if len(calls) == 1:
            return OcrReading(text="MH12", char_confidences=[0.95, 0.94, 0.93, 0.92], avg_confidence=0.935)
        return OcrReading(text="AB1234", char_confidences=[0.91] * 6, avg_confidence=0.91)

    cfg = PipelineConfig(enhance_mode="off", two_line_split_enabled=True, two_line_max_aspect_ratio=2.2)
    res = recognize_plate_crop(plate, lap_var=200.0, cfg=cfg, ocr_fn=fake_ocr)
    assert res is not None
    assert res.text == "MH12AB1234"
    assert len(res.char_confidences) == 10
    assert len(calls) == 2
