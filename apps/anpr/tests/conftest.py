"""Shared pytest fixtures for ANPR unit and integration tests."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from anpr_core.config import AnprConfig


@pytest.fixture
def tmp_anpr_config(tmp_path: Path) -> AnprConfig:
    """Provide an isolated AnprConfig backed by pytest tmp_path."""
    return AnprConfig.model_validate(
        {
            "camera": {
                "source": "0",
                "camera_id": "test-cam",
                "reconnect_initial_delay_sec": 0.1,
                "reconnect_max_delay_sec": 0.5,
                "stall_timeout_sec": 1.0,
                "frozen_timeout_sec": 0.0,
            },
            "models": {
                "cache_dir": str(tmp_path / "models_cache"),
            },
            "pipeline": {
                "target_fps": 60.0,
                "max_latency_ms": 500.0,
                "min_plate_width_px": 40,
                "min_plate_height_px": 14,
                "min_laplacian_var": 10.0,
            },
            "storage": {
                "output_dir": str(tmp_path / "data"),
                "min_free_disk_mb": 10.0,
                "min_free_disk_percent": 0.1,
            },
            "sinks": {
                "stdout": {"enabled": False},
            },
            "supervisor": {
                "heartbeat_interval_sec": 60.0,
                "watchdog_poll_sec": 0.2,
                "shutdown_timeout_sec": 3.0,
            },
        }
    )


def make_sharp_plate_crop(text: str = "MH12AB1234", width: int = 240, height: int = 64) -> np.ndarray:
    """Render a crisp synthetic BGR plate image suitable for sharpness and OCR tests."""
    img = np.full((height, width, 3), 240, dtype=np.uint8)
    cv2.rectangle(img, (2, 2), (width - 3, height - 3), (25, 25, 25), 2)
    cv2.putText(
        img,
        text,
        (14, int(height * 0.7)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.9,
        (15, 15, 15),
        2,
        cv2.LINE_AA,
    )
    return img
