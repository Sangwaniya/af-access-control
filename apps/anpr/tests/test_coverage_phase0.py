"""Phase 0 tests: single-row golden baseline regression and diagnose tool."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import cv2
import numpy as np

from anpr_core.config import load_config
from anpr_core.diagnose import diagnose_folder
from anpr_core.models import AlprEngine
from anpr_core.preprocess import compute_laplacian_variance, crop_with_padding, recognize_plate_crop
from anpr_core.runner import make_synthetic_plate_frame
from anpr_core.validator import normalize_and_validate


def test_single_row_golden_baseline_unchanged() -> None:
    cfg = load_config(Path("config.yaml"))
    assert cfg.plate_coverage.mode == "off"

    baseline = json.loads(Path("tests/golden_baseline/single_row_baseline.json").read_text(encoding="utf-8"))
    for item in baseline["string_results"]:
        val = normalize_and_validate(item["input"], cfg.validation)
        assert val.raw_text == item["raw_text"]
        assert val.plate == item["plate"]
        assert val.valid_format == item["valid_format"]
        assert val.plate_type == item["plate_type"]
        assert val.fixes_applied == item["fixes_applied"]

    engine = AlprEngine.from_config(cfg.models)
    for item in baseline["image_results"]:
        img = make_synthetic_plate_frame(item["gt"])
        dets = engine.detect(img)
        assert len(dets) == item["detections"]
        if dets:
            bb = dets[0].bounding_box.clamp(img.shape[1], img.shape[0]).xyxy
            crop, _ = crop_with_padding(img, bb, 0.06, 0.08)
        else:
            crop = img[420:488, 500:780]
        lap = compute_laplacian_variance(crop)
        ocr = recognize_plate_crop(crop, lap, cfg.pipeline, engine.recognize)
        assert ocr is not None
        val = normalize_and_validate(ocr.text, cfg.validation)
        assert val.plate == item["plate"]
        assert val.valid_format == item["valid_format"]
        assert round(float(ocr.avg_confidence), 6) == item["ocr_confidence"]


def test_diagnose_folder_creates_csv_and_html(tmp_path: Path) -> None:
    cfg = load_config(Path("config.yaml"))
    sample_dir = tmp_path / "samples"
    sample_dir.mkdir()

    # 1. Plate-less blank frame -> plate_not_detected
    cv2.imwrite(str(sample_dir / "MH12AB1234_blank.jpg"), np.full((360, 640, 3), 50, dtype=np.uint8))
    # 2. Synthetic single-row car frame
    cv2.imwrite(str(sample_dir / "DL1CAB1234_car.jpg"), make_synthetic_plate_frame("DL1CAB1234"))

    out_dir = tmp_path / "diag_out"
    res = diagnose_folder(sample_dir, cfg, out_dir=out_dir)
    assert res["total_samples"] == 2
    assert Path(str(res["csv_path"])).is_file()
    assert Path(str(res["html_path"])).is_file()

    with Path(str(res["csv_path"])).open("r", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    stages = {r["filename"]: r["stage"] for r in rows}
    assert stages["MH12AB1234_blank.jpg"] == "plate_not_detected"
    assert "Failure-Stage Histogram" in Path(str(res["html_path"])).read_text(encoding="utf-8")
