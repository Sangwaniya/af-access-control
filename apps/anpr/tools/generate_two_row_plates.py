"""Synthetic Indian two-row plate generator for Phase 4 dedicated two-row OCR training."""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from pathlib import Path

import cv2
import numpy as np

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from anpr_core.two_row_reader import load_indian_states  # noqa: E402

LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"


def generate_two_row_sample(
    rng: random.Random,
    states: list[str],
) -> tuple[np.ndarray, str, dict[str, str]]:
    """Render one synthetic Indian two-row plate with realistic HSRP strip and augmentations."""
    st = rng.choice(states)
    rto = f"{rng.randint(1, 99):02d}"
    ser = "".join(rng.choice(LETTERS) for _ in range(rng.choice([1, 2])))
    num = f"{rng.randint(1, 9999):04d}"
    top = f"{st}{rto}"
    bot = f"{ser}{num}"
    label = f"{top}{bot}"

    bg_kind = rng.choices(["white", "yellow", "green", "black"], weights=[0.55, 0.20, 0.15, 0.10], k=1)[0]
    bg_map = {
        "white": (240, 242, 245),
        "yellow": (10, 210, 245),
        "green": (40, 165, 60),
        "black": (20, 22, 26),
    }
    bg = bg_map[bg_kind]
    fg = (240, 242, 245) if bg_kind in ("green", "black") else (15, 15, 15)

    w, h = 192, 128
    img = np.full((h, w, 3), bg, dtype=np.uint8)
    cv2.rectangle(img, (2, 2), (w - 3, h - 3), fg, 2)

    # HSRP IND strip + hologram
    sw = int(w * 0.14)
    cv2.rectangle(img, (3, 3), (sw, h - 4), (170, 60, 20), cv2.FILLED)
    cv2.circle(img, (sw // 2, int(h * 0.30)), 5, (215, 215, 215), 1)

    font = rng.choice([cv2.FONT_HERSHEY_SIMPLEX, cv2.FONT_HERSHEY_DUPLEX])
    cv2.putText(img, top, (sw + 10, int(h * 0.43)), font, 1.2, fg, 3, cv2.LINE_AA)
    cv2.putText(img, bot, (sw + 6, int(h * 0.87)), font, 1.15, fg, 3, cv2.LINE_AA)

    # Perspective & rotation
    angle = rng.uniform(-10.0, 10.0)
    rot_m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    img = np.asarray(cv2.warpAffine(img, rot_m, (w, h), borderMode=cv2.BORDER_REPLICATE), dtype=np.uint8)

    if rng.random() < 0.4:
        k = rng.choice([3, 5])
        img = np.asarray(cv2.GaussianBlur(img, (k, k), rng.uniform(0.3, 1.0)), dtype=np.uint8)

    return img, label, {"bg": bg_kind}


def generate_two_row_dataset(out_dir: Path, count: int = 100, seed: int = 42) -> dict[str, object]:
    """Generate synthetic two-row dataset + fast-plate-ocr compatible annotations.csv."""
    out_dir.mkdir(parents=True, exist_ok=True)
    img_dir = out_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    states = sorted(load_indian_states())

    rows: list[tuple[str, str]] = []
    for i in range(count):
        img, label, _meta = generate_two_row_sample(rng, states)
        rel = f"images/tworow_{i:05d}.jpg"
        cv2.imwrite(str(out_dir / rel), img)
        rows.append((rel, label))

    csv_path = out_dir / "annotations.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["image_path", "plate_text"])
        writer.writerows(rows)

    summary = {"count": count, "csv_path": str(csv_path)}
    (out_dir / "manifest.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    """CLI entrypoint for synthetic two-row dataset generation."""
    parser = argparse.ArgumentParser(description="Generate synthetic Indian two-row plate dataset.")
    parser.add_argument("--output-dir", type=Path, default=Path("data/synthetic_two_row"))
    parser.add_argument("--count", type=int, default=200)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    res = generate_two_row_dataset(args.output_dir, count=args.count, seed=args.seed)
    sys.stdout.write(json.dumps(res, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
