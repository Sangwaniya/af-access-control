"""Capacity benchmark tool: estimates max concurrent cameras at configured resolution & FPS."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import psutil

from anpr_core.config import load_config
from anpr_core.models import AlprEngine


def run_capacity_benchmark(
    config_path: Path = Path("config.yaml"),
    counts: tuple[int, ...] = (1, 2, 4),
    frames_per_cam: int = 8,
) -> dict[str, object]:
    """Measure throughput and per-frame latency across N simulated cameras."""
    cfg = load_config(config_path if config_path.is_file() else None)
    engine = AlprEngine.from_config(cfg.models)
    frame = np.full((720, 1280, 3), 180, dtype=np.uint8)
    proc = psutil.Process()
    results: list[dict[str, object]] = []

    for n_cams in counts:
        t0 = time.monotonic()
        total_frames = n_cams * frames_per_cam
        for _ in range(total_frames):
            engine.detect(frame)
        elapsed = max(0.001, time.monotonic() - t0)
        total_fps = total_frames / elapsed
        per_cam_fps = total_fps / n_cams
        rss_mb = proc.memory_info().rss / (1024 * 1024)
        results.append(
            {
                "cameras": n_cams,
                "total_fps": round(total_fps, 2),
                "per_cam_fps": round(per_cam_fps, 2),
                "avg_ms_per_frame": round((elapsed / total_frames) * 1000.0, 2),
                "rss_mb": round(rss_mb, 1),
                "meets_10fps_target": per_cam_fps >= 10.0,
            }
        )

    rec_max = max((int(r["cameras"]) for r in results if r["meets_10fps_target"]), default=1)  # type: ignore[call-overload]
    return {"recommended_max_cameras": rec_max, "results": results}


def main() -> int:
    """CLI entrypoint for multi-camera capacity benchmark."""
    parser = argparse.ArgumentParser(description="Benchmark multi-camera ANPR capacity.")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--frames", type=int, default=8)
    args = parser.parse_args()
    report = run_capacity_benchmark(args.config, frames_per_cam=args.frames)
    print(json.dumps(report, indent=2))  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
