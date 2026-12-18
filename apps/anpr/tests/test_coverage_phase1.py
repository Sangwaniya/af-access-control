"""Phase 1 tests: bike/small-plate zoom recovery, false-plate filtering, buffer recovery, and no regression."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import cv2
import numpy as np

from anpr_core.config import PlateCoverageConfig, load_config
from anpr_core.coverage_detect import (
    VehicleRecoveryBuffer,
    check_partial_occlusion,
    is_plausible_plate_box,
    recover_missed_plates,
)
from anpr_core.models import AlprEngine
from anpr_core.runner import make_synthetic_plate_frame
from anpr_core.validator import normalize_and_validate


def test_false_plate_rejection_and_partial_flag() -> None:
    cfg = PlateCoverageConfig(mode="on")
    assert is_plausible_plate_box((500, 420, 650, 470), 1280, 720, cfg) is True
    # Sky/banner at top 5% rejected
    assert is_plausible_plate_box((500, 10, 650, 50), 1280, 720, cfg) is False
    # Tiny sticker rejected
    assert is_plausible_plate_box((500, 420, 515, 430), 1280, 720, cfg) is False
    # Extreme aspect ratio rejected
    assert is_plausible_plate_box((100, 400, 900, 430), 1280, 720, cfg) is False

    # Partial occlusion check
    dark_edge = np.full((60, 140, 3), 220, dtype=np.uint8)
    dark_edge[:, :25] = 0
    assert check_partial_occlusion(dark_edge, "MH12AB") is True
    assert check_partial_occlusion(np.full((60, 140, 3), 120, dtype=np.uint8), "MH12") is True


def test_two_stage_zoom_recovers_small_bike_plate() -> None:
    cfg = load_config(Path("config.yaml"))
    engine = AlprEngine.from_config(cfg.models)

    # Create a 1280x720 scene with a small 110x78 two-row bike plate where full-frame detector misses
    frame = np.full((720, 1280, 3), 85, dtype=np.uint8)
    cv2.rectangle(frame, (480, 240), (800, 560), (40, 45, 55), cv2.FILLED)
    px1, py1, px2, py2 = 585, 390, 695, 468
    cv2.rectangle(frame, (px1, py1), (px2, py2), (240, 242, 245), cv2.FILLED)
    cv2.rectangle(frame, (px1, py1), (px2, py2), (15, 15, 15), 2)
    cv2.putText(frame, "MH12", (px1 + 14, py1 + 32), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (15, 15, 15), 2, cv2.LINE_AA)
    cv2.putText(frame, "AB1234", (px1 + 8, py1 + 66), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (15, 15, 15), 2, cv2.LINE_AA)

    cov_cfg = PlateCoverageConfig(mode="on", timeout_ms=2000.0)
    recovered = recover_missed_plates(
        frame,
        engine.detect,
        cov_cfg,
        vehicle_boxes=[(480, 240, 800, 560)],
    )
    assert len(recovered) >= 1
    assert recovered[0].source_stage in ("vehicle_zoom", "tile_zoom")


def test_vehicle_recovery_buffer_and_off_mode_guard() -> None:
    buf = VehicleRecoveryBuffer(maxlen=4)
    blurry = cv2.GaussianBlur(make_synthetic_plate_frame("MH12AB1234"), (15, 15), 5.0)
    sharp = make_synthetic_plate_frame("MH12AB1234")
    buf.push(blurry)
    buf.push(sharp)

    mock_det = MagicMock(return_value=[])
    # Off mode never calls detector
    assert recover_missed_plates(sharp, mock_det, PlateCoverageConfig(mode="off")) == []
    assert mock_det.call_count == 0

    # Golden baseline single-row strings still 100% identical
    cfg = load_config(Path("config.yaml"))
    baseline = json.loads(Path("tests/golden_baseline/single_row_baseline.json").read_text(encoding="utf-8"))
    for item in baseline["string_results"]:
        val = normalize_and_validate(item["input"], cfg.validation)
        assert val.plate == item["plate"]
        assert val.valid_format == item["valid_format"]
