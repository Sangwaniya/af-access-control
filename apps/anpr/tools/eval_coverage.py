"""Evaluate Phase 0-4 plate coverage improvements vs baseline on a labelled folder."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

import cv2

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from anpr_core.config import PlateCoverageConfig, load_config  # noqa: E402
from anpr_core.coverage_detect import recover_missed_plates  # noqa: E402
from anpr_core.models import AlprEngine  # noqa: E402
from anpr_core.preprocess import compute_laplacian_variance, crop_with_padding, recognize_plate_crop  # noqa: E402
from anpr_core.two_row_reader import classify_plate_layout, read_two_row_plate  # noqa: E402
from anpr_core.validator import normalize_and_validate, strip_plate_text  # noqa: E402


def evaluate_coverage(folder: Path, config_path: Path | None = None) -> dict[str, object]:
    """Compare baseline (off) vs coverage (on) recall and exact-match accuracy per category."""
    cfg = load_config(config_path)
    engine = AlprEngine.from_config(cfg.models)
    labels_path = folder / "labels.csv"
    if not labels_path.is_file():
        raise FileNotFoundError(f"Expected labels.csv in {folder}")

    cov_on = PlateCoverageConfig(mode="on", timeout_ms=1500.0)
    stats: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "base_ok": 0, "cov_ok": 0, "cov_det": 0})

    with labels_path.open("r", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            fname = row["filename"]
            gt = strip_plate_text(row["plate"])
            vtype = row.get("vehicle_type", "unknown") or "unknown"
            img = cv2.imread(str(folder / fname))
            if img is None:
                continue

            stats[vtype]["total"] += 1
            fh, fw = img.shape[:2]

            # Baseline (off)
            dets_base = engine.detect(img)
            if dets_base:
                bb = dets_base[0].bounding_box.clamp(fw, fh).xyxy
                crop, _ = crop_with_padding(img, bb, cfg.pipeline.crop_pad_x_ratio, cfg.pipeline.crop_pad_y_ratio)
                ocr = recognize_plate_crop(crop, compute_laplacian_variance(crop), cfg.pipeline, engine.recognize)
                if ocr and normalize_and_validate(ocr.text, cfg.validation).plate == gt:
                    stats[vtype]["base_ok"] += 1

            # Coverage (on)
            dets_cov = dets_base
            if not dets_cov:
                dets_cov = [r.detection for r in recover_missed_plates(img, engine.detect, cov_on)]
            if dets_cov:
                stats[vtype]["cov_det"] += 1
                bb = dets_cov[0].bounding_box.clamp(fw, fh).xyxy
                crop, _ = crop_with_padding(img, bb, cfg.pipeline.crop_pad_x_ratio, cfg.pipeline.crop_pad_y_ratio)
                if classify_plate_layout(crop) == "double":
                    r2 = read_two_row_plate(crop, engine.recognize)
                    if r2.plate == gt:
                        stats[vtype]["cov_ok"] += 1
                else:
                    lap_v = compute_laplacian_variance(crop)
                    ocr = recognize_plate_crop(crop, lap_v, cfg.pipeline, engine.recognize)
                    if ocr and normalize_and_validate(ocr.text, cfg.validation).plate == gt:
                        stats[vtype]["cov_ok"] += 1

    return {"folder": str(folder), "per_category": dict(stats)}


def main() -> int:
    """CLI entrypoint for coverage evaluation."""
    parser = argparse.ArgumentParser(description="Evaluate baseline vs coverage accuracy.")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    res = evaluate_coverage(args.folder, args.config)
    sys.stdout.write(json.dumps(res, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
