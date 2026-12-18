"""Phase 0 failure diagnosis tool: stage-by-stage attribution, CSV, and HTML report."""

from __future__ import annotations

import csv
import html
import logging
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cv2
import numpy as np

from anpr_core.config import AnprConfig
from anpr_core.models import AlprEngine
from anpr_core.preprocess import (
    crop_with_padding,
    evaluate_crop_quality,
    find_two_line_split_row,
    recognize_plate_crop,
)
from anpr_core.validator import normalize_and_validate, strip_plate_text

LOGGER = logging.getLogger(__name__)

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}
_VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv"}

FailureStage = Literal[
    "ok",
    "no_vehicle_detected",
    "plate_not_detected",
    "bad_crop",
    "row_split_wrong",
    "ocr_wrong",
    "validator_rejected",
    "voting_wrong",
]


@dataclass(frozen=True)
class DiagnoseRecord:
    """Per-sample stage-by-stage diagnosis output."""

    filename: str
    vehicle_type: str
    ground_truth: str
    stage: FailureStage
    detail: str
    plate_w: int
    plate_h: int
    aspect: float
    lap_var: float
    raw_ocr: str
    predicted_plate: str
    confidence: float
    crop_rel_path: str


def _load_labels_csv(folder: Path) -> dict[str, tuple[str, str]]:
    """Optional labels.csv with columns: filename, plate, vehicle_type."""
    labels_path = folder / "labels.csv"
    mapping: dict[str, tuple[str, str]] = {}
    if not labels_path.is_file():
        return mapping
    with labels_path.open("r", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            fname = str(row.get("filename", "")).strip()
            gt = strip_plate_text(str(row.get("plate", "")))
            vtype = str(row.get("vehicle_type", "unknown")).strip() or "unknown"
            if fname:
                mapping[fname] = (gt, vtype)
    return mapping


def _read_sample_frame(path: Path) -> np.ndarray | None:
    if path.suffix.lower() in _IMAGE_EXTS:
        return cv2.imread(str(path))
    if path.suffix.lower() in _VIDEO_EXTS:
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            return None
        try:
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if total > 2:
                cap.set(cv2.CAP_PROP_POS_FRAMES, total // 2)
            ret, frame = cap.read()
            return frame if ret and frame is not None and frame.size > 0 else None
        finally:
            cap.release()
    return None


def diagnose_folder(
    folder: Path,
    cfg: AnprConfig,
    out_dir: Path | None = None,
    engine: AlprEngine | None = None,
) -> dict[str, object]:
    """
    Run every image/video in `folder` through detector -> crop quality -> row split ->
    OCR -> validator, attributing each failure and writing diagnosis.csv + diagnosis.html.
    """
    if not folder.is_dir():
        raise FileNotFoundError(f"Diagnose folder not found: {folder}")

    report_dir = out_dir or (folder / "diagnose_report")
    crops_dir = report_dir / "crops"
    crops_dir.mkdir(parents=True, exist_ok=True)

    active_engine = engine or AlprEngine.from_config(cfg.models)
    labels = _load_labels_csv(folder)
    samples = sorted(
        p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (_IMAGE_EXTS | _VIDEO_EXTS)
    )

    records: list[DiagnoseRecord] = []
    stage_counts: Counter[str] = Counter()

    for idx, sample in enumerate(samples):
        gt, vtype = labels.get(sample.name, (strip_plate_text(sample.stem.split("_")[0]), "unknown"))
        frame = _read_sample_frame(sample)
        if frame is None or frame.size == 0:
            rec = DiagnoseRecord(
                filename=sample.name,
                vehicle_type=vtype,
                ground_truth=gt,
                stage="no_vehicle_detected",
                detail="unreadable_media",
                plate_w=0,
                plate_h=0,
                aspect=0.0,
                lap_var=0.0,
                raw_ocr="",
                predicted_plate="",
                confidence=0.0,
                crop_rel_path="",
            )
            records.append(rec)
            stage_counts[rec.stage] += 1
            continue

        dets = active_engine.detect(frame)
        if not dets:
            rec = DiagnoseRecord(
                filename=sample.name,
                vehicle_type=vtype,
                ground_truth=gt,
                stage="plate_not_detected",
                detail="detector_returned_0_boxes",
                plate_w=0,
                plate_h=0,
                aspect=0.0,
                lap_var=0.0,
                raw_ocr="",
                predicted_plate="",
                confidence=0.0,
                crop_rel_path="",
            )
            records.append(rec)
            stage_counts[rec.stage] += 1
            continue

        fh, fw = frame.shape[:2]
        best_det = max(dets, key=lambda d: float(d.confidence))
        bb = best_det.bounding_box.clamp(fw, fh).xyxy
        crop, _ = crop_with_padding(frame, bb, cfg.pipeline.crop_pad_x_ratio, cfg.pipeline.crop_pad_y_ratio)
        ch, cw = crop.shape[:2]
        aspect = round(cw / float(max(1, ch)), 3)

        crop_name = f"{idx:04d}_{sample.stem}_crop.jpg"
        cv2.imwrite(str(crops_dir / crop_name), crop)
        crop_rel = f"crops/{crop_name}"

        qual = evaluate_crop_quality(crop, fw, cfg.pipeline)
        if not (qual.passed_size and qual.passed_sharpness):
            rec = DiagnoseRecord(
                filename=sample.name,
                vehicle_type=vtype,
                ground_truth=gt,
                stage="bad_crop",
                detail=qual.reason or "bad_crop",
                plate_w=cw,
                plate_h=ch,
                aspect=aspect,
                lap_var=round(qual.laplacian_var, 2),
                raw_ocr="",
                predicted_plate="",
                confidence=0.0,
                crop_rel_path=crop_rel,
            )
            records.append(rec)
            stage_counts[rec.stage] += 1
            continue

        split_note = ""
        if aspect <= cfg.pipeline.two_line_max_aspect_ratio:
            split_y, clear_valley = find_two_line_split_row(crop)
            split_note = f"split_y={split_y},valley={clear_valley}"
            if not clear_valley:
                rec = DiagnoseRecord(
                    filename=sample.name,
                    vehicle_type=vtype,
                    ground_truth=gt,
                    stage="row_split_wrong",
                    detail=f"uncertain_two_row_valley ({split_note})",
                    plate_w=cw,
                    plate_h=ch,
                    aspect=aspect,
                    lap_var=round(qual.laplacian_var, 2),
                    raw_ocr="",
                    predicted_plate="",
                    confidence=0.0,
                    crop_rel_path=crop_rel,
                )
                records.append(rec)
                stage_counts[rec.stage] += 1
                continue

        ocr = recognize_plate_crop(crop, qual.laplacian_var, cfg.pipeline, active_engine.recognize)
        raw_ocr = ocr.text if ocr else ""
        conf = round(float(ocr.avg_confidence), 4) if ocr else 0.0
        val = normalize_and_validate(raw_ocr, cfg.validation)

        if gt and val.plate == gt:
            stage: FailureStage = "ok"
            detail = split_note or "exact_match"
        elif not gt and val.valid_format:
            stage = "ok"
            detail = "valid_format"
        elif not raw_ocr:
            stage = "ocr_wrong"
            detail = "empty_ocr"
        elif gt and strip_plate_text(raw_ocr) != gt and val.plate != gt:
            stage = "ocr_wrong"
            detail = f"expected={gt} got_raw={raw_ocr}"
        else:
            stage = "validator_rejected"
            detail = f"invalid_format raw={raw_ocr}"

        rec = DiagnoseRecord(
            filename=sample.name,
            vehicle_type=vtype,
            ground_truth=gt,
            stage=stage,
            detail=detail,
            plate_w=cw,
            plate_h=ch,
            aspect=aspect,
            lap_var=round(qual.laplacian_var, 2),
            raw_ocr=raw_ocr,
            predicted_plate=val.plate,
            confidence=conf,
            crop_rel_path=crop_rel,
        )
        records.append(rec)
        stage_counts[rec.stage] += 1

    csv_path = report_dir / "diagnosis.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "filename",
                "vehicle_type",
                "ground_truth",
                "stage",
                "detail",
                "plate_w",
                "plate_h",
                "aspect",
                "lap_var",
                "raw_ocr",
                "predicted_plate",
                "confidence",
                "crop_rel_path",
            ]
        )
        for r in records:
            writer.writerow(
                [
                    r.filename,
                    r.vehicle_type,
                    r.ground_truth,
                    r.stage,
                    r.detail,
                    r.plate_w,
                    r.plate_h,
                    r.aspect,
                    r.lap_var,
                    r.raw_ocr,
                    r.predicted_plate,
                    r.confidence,
                    r.crop_rel_path,
                ]
            )

    html_path = report_dir / "diagnosis.html"
    _write_html_report(html_path, records, stage_counts, len(samples))

    return {
        "total_samples": len(samples),
        "stage_counts": dict(stage_counts),
        "csv_path": str(csv_path),
        "html_path": str(html_path),
    }


def _write_html_report(
    html_path: Path,
    records: list[DiagnoseRecord],
    stage_counts: Counter[str],
    total: int,
) -> None:
    bars = []
    for stage, count in sorted(stage_counts.items(), key=lambda x: -x[1]):
        pct = (count / max(1, total)) * 100.0
        bars.append(
            f"<tr><td><b>{html.escape(stage)}</b></td><td>{count}</td>"
            f"<td>{pct:.1f}%</td><td><div style='background:#2563eb;height:14px;width:{pct:.0f}%'></div></td></tr>"
        )

    rows = []
    for r in records:
        img_tag = (
            f"<img src='{html.escape(r.crop_rel_path)}' style='max-height:48px'/>"
            if r.crop_rel_path
            else "-"
        )
        rows.append(
            f"<tr><td>{html.escape(r.filename)}</td><td>{html.escape(r.vehicle_type)}</td>"
            f"<td>{html.escape(r.ground_truth)}</td><td><b>{html.escape(r.stage)}</b></td>"
            f"<td>{html.escape(r.detail)}</td><td>{r.plate_w}x{r.plate_h}</td>"
            f"<td>{r.lap_var}</td><td>{html.escape(r.raw_ocr)}</td>"
            f"<td>{html.escape(r.predicted_plate)}</td><td>{img_tag}</td></tr>"
        )

    doc = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>ANPR Phase 0 Diagnosis</title>"
        "<style>body{font-family:sans-serif;padding:20px;background:#0b0f17;color:#f3f6fc}"
        "table{border-collapse:collapse;width:100%;margin-bottom:24px}"
        "th,td{border:1px solid #253047;padding:8px;text-align:left;font-size:13px}"
        "th{background:#141b29}</style></head><body>"
        f"<h1>ANPR Failure Diagnosis ({total} samples)</h1>"
        "<h2>Failure-Stage Histogram</h2>"
        f"<table><tr><th>Stage</th><th>Count</th><th>Share</th><th>Bar</th></tr>{''.join(bars)}</table>"
        "<h2>Per-Sample Breakdown</h2>"
        "<table><tr><th>File</th><th>Vehicle</th><th>GT</th><th>Stage</th><th>Detail</th>"
        "<th>Crop Size</th><th>LapVar</th><th>Raw OCR</th><th>Pred</th><th>Crop</th></tr>"
        f"{''.join(rows)}</table></body></html>"
    )
    html_path.write_text(doc, encoding="utf-8")
