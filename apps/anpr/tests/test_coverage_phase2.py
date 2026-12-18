"""Phase 2 tests: layout classifier, IND strip removal, two-row split, dual OCR, and voting."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

from anpr_core.config import load_config
from anpr_core.models import AlprEngine
from anpr_core.two_row_reader import (
    TwoRowReadResult,
    classify_plate_layout,
    load_indian_states,
    read_two_row_plate,
    rectify_two_row_crop,
    score_merged_indian_plate,
    split_two_row_crop,
    vote_two_row_results,
)
from anpr_core.validator import normalize_and_validate


def _make_two_row_crop(
    top: str,
    bot: str,
    w: int = 180,
    h: int = 120,
    ind_strip: bool = True,
    tilt: float = 0.0,
) -> np.ndarray:
    img = np.full((h, w, 3), 240, dtype=np.uint8)
    cv2.rectangle(img, (1, 1), (w - 2, h - 2), (15, 15, 15), 2)
    x_off = 8
    if ind_strip:
        sw = int(w * 0.14)
        cv2.rectangle(img, (2, 2), (sw, h - 3), (170, 60, 20), cv2.FILLED)
        x_off = sw + 6
    cv2.putText(img, top, (x_off, int(h * 0.42)), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (15, 15, 15), 3, cv2.LINE_AA)
    cv2.putText(img, bot, (x_off, int(h * 0.86)), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (15, 15, 15), 3, cv2.LINE_AA)
    if tilt != 0.0:
        m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), tilt, 1.0)
        img = np.asarray(cv2.warpAffine(img, m, (w, h), borderValue=(240, 242, 245)), dtype=np.uint8)
    return img


def test_layout_classifier_and_ind_strip_removal() -> None:
    single = np.full((60, 260, 3), 240, dtype=np.uint8)
    assert classify_plate_layout(single) == "single"

    two_row = _make_two_row_crop("MH12", "AB1234", ind_strip=True)
    assert classify_plate_layout(two_row) == "double"

    rectified = rectify_two_row_crop(two_row)
    assert rectified.shape[1] < two_row.shape[1]  # blue IND strip + borders trimmed
    sy, conf = split_two_row_crop(rectified)
    assert int(0.25 * rectified.shape[0]) <= sy <= int(0.75 * rectified.shape[0])
    assert conf > 0.1


def test_row_grammar_states_and_confusion_cap() -> None:
    states = load_indian_states()
    assert "TS" in states and "TG" in states

    res_ok = score_merged_indian_plate("MH12AB1234", states)
    assert res_ok is not None and res_ok[0] == "MH12AB1234" and res_ok[3] == ()

    # Positional confusion fixes (<= 2)
    res_fix = score_merged_indian_plate("MHI2AB1Z34", states, max_fixes=2)
    assert res_fix is not None and res_fix[0] == "MH12AB1234" and len(res_fix[3]) == 2

    # Exceeds max_fixes=2 -> rejected
    assert score_merged_indian_plate("MHIZAB1Z3O", states, max_fixes=2) is None

    # Unknown / garbage -> None (flagged nonstandard, never forced)
    assert score_merged_indian_plate("HELLOBIKE", states) is None


def test_two_row_dual_ocr_and_voting() -> None:
    cfg = load_config(Path("config.yaml"))
    engine = AlprEngine.from_config(cfg.models)

    for top, bot in (("MH12", "AB1234"), ("TS07", "EF5678"), ("DL1C", "AB1234")):
        crop = _make_two_row_crop(top, bot, ind_strip=True, tilt=5.0)
        res = read_two_row_plate(crop, engine.recognize)
        assert res.layout == "double"
        assert res.plate == f"{top}{bot}"
        assert res.valid_format is True

    # Canonical voting across changing split methods
    r1 = TwoRowReadResult(
        "double", "MH12AB1234", "MH12/AB1234", ("MH12", "AB1234"),
        0.8, "per_row", True, False, "standard", (), 0.96, (),
    )
    r2 = TwoRowReadResult(
        "double", "MH12AB1234", "MH12AB1234", ("MH12", "AB1234"),
        0.4, "stitched", True, False, "standard", (), 0.94, (),
    )
    voted = vote_two_row_results([r1, r2])
    assert voted is not None and voted.plate == "MH12AB1234" and voted.valid_format is True

    # Single-row golden baseline regression
    baseline = json.loads(Path("tests/golden_baseline/single_row_baseline.json").read_text(encoding="utf-8"))
    for item in baseline["string_results"]:
        val = normalize_and_validate(item["input"], cfg.validation)
        assert val.plate == item["plate"]
