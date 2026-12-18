"""Export labelled hard cases from review_dir into annotations.csv for OCR fine-tuning."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path


def export_hard_case_labels(review_dir: Path, out_csv: Path | None = None) -> int:
    """Collect all hard-case JSON files that have a non-empty 'label' field into CSV."""
    if not review_dir.is_dir():
        return 0
    target_csv = out_csv or (review_dir / "annotations.csv")
    rows: list[tuple[str, str]] = []
    for meta_file in sorted(review_dir.glob("*.json")):
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        label = str(data.get("label", "")).strip().upper()
        img_name = str(data.get("image_file", "")).strip()
        if label and img_name and (review_dir / img_name).is_file():
            rows.append((img_name, label))

    with target_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["image_path", "plate_text"])
        writer.writerows(rows)
    return len(rows)


def main() -> int:
    """CLI entrypoint for hard-case label export."""
    parser = argparse.ArgumentParser(description="Export labelled hard cases to CSV.")
    parser.add_argument("--review-dir", type=Path, default=Path("data/coverage_review"))
    parser.add_argument("--out-csv", type=Path, default=None)
    args = parser.parse_args()
    count = export_hard_case_labels(args.review_dir, args.out_csv)
    sys.stdout.write(json.dumps({"exported_labels": count}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
