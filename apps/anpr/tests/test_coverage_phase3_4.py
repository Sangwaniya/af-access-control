"""Phase 3 & 4 tests: color hints, condition profiles, thresholds, hard-case collector, and synthetic generator."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import yaml

from anpr_core.config import PlateCoverageConfig, load_config
from anpr_core.plate_conditions import (
    classify_plate_color,
    evaluate_category_confidence,
    sanitize_non_hsrp_text,
    save_hard_case,
    select_and_apply_condition_profile,
)
from anpr_core.validator import normalize_and_validate
from tools.generate_two_row_plates import generate_two_row_dataset
from tools.label_hard_cases import export_hard_case_labels


def test_color_hints_and_condition_profiles() -> None:
    white = np.full((60, 140, 3), (230, 230, 230), dtype=np.uint8)
    yellow = np.full((60, 140, 3), (10, 210, 240), dtype=np.uint8)
    green = np.full((60, 140, 3), (40, 165, 50), dtype=np.uint8)
    black = np.full((60, 140, 3), (20, 20, 22), dtype=np.uint8)
    red = np.full((60, 140, 3), (20, 20, 210), dtype=np.uint8)

    assert classify_plate_color(white).color == "white"
    assert classify_plate_color(yellow).plate_type_hint == "commercial"
    assert classify_plate_color(green).plate_type_hint == "ev"
    assert classify_plate_color(black).plate_type_hint == "rental"
    assert classify_plate_color(red).plate_type_hint == "official"

    # Condition profiles (keeping original untouched)
    dark = np.full((60, 140, 3), 25, dtype=np.uint8)
    out_dark, prof_dark = select_and_apply_condition_profile(dark)
    assert prof_dark == "night_low_light"
    assert out_dark.shape == dark.shape

    glare = np.full((60, 140, 3), 252, dtype=np.uint8)
    _, prof_glare = select_and_apply_condition_profile(glare)
    assert prof_glare == "glare"

    # Category thresholds & non-HSRP safety
    cfg = PlateCoverageConfig(mode="on")
    assert evaluate_category_confidence(0.62, "bike", cfg) == "verified"
    assert evaluate_category_confidence(0.62, "car", cfg) == "unverified"
    cleaned, nonstd = sanitize_non_hsrp_text("MH12हिंदी1234")
    assert cleaned == "MH121234"
    assert nonstd is True


def test_hard_case_collector_labeller_and_synthetic_two_row(tmp_path: Path) -> None:
    # 1. Dedicated two-row config validation
    cfg_raw = yaml.safe_load(
        Path("models_cache/ocr/two-row-cct-v1/two_row_plate_config.yaml").read_text(encoding="utf-8")
    )
    assert int(cfg_raw["max_plate_slots"]) >= 12
    assert int(cfg_raw["img_height"]) == 96

    # 2. Hard-case collector + export_hard_case_labels
    rev = tmp_path / "review"
    img = np.zeros((64, 128, 3), dtype=np.uint8)
    p = save_hard_case(img, {"label": "MH12AB1234", "reason": "low_confidence"}, rev)
    assert p is not None and p.is_file()
    assert export_hard_case_labels(rev) == 1
    assert (rev / "annotations.csv").is_file()

    # 3. Synthetic two-row generator
    res = generate_two_row_dataset(tmp_path / "synth2r", count=8, seed=11)
    assert res["count"] == 8
    assert (tmp_path / "synth2r" / "annotations.csv").is_file()

    # 4. Golden single-row baseline regression
    cfg = load_config(Path("config.yaml"))
    baseline = json.loads(Path("tests/golden_baseline/single_row_baseline.json").read_text(encoding="utf-8"))
    for item in baseline["string_results"]:
        val = normalize_and_validate(item["input"], cfg.validation)
        assert val.plate == item["plate"]
