"""Tests for IoU + centroid fallback tracker, track expiration, and static-plate check."""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np

from anpr_core.config import TrackerConfig
from anpr_core.tracker import CropSample, DetectionInput, PlateTracker


def test_iou_and_fast_vehicle_centroid_fallback_tracking() -> None:
    cfg = TrackerConfig(iou_threshold=0.3, centroid_max_distance_ratio=0.2, max_missed_frames=2)
    tracker = PlateTracker(cfg)

    # Frame 1: two plates
    det1 = [DetectionInput((100, 100, 220, 140), 0.9), DetectionInput((700, 300, 820, 340), 0.85)]
    tracks1, exp1 = tracker.update(det1, 1280, 720, now_monotonic=1.0)
    assert [t.track_id for t in tracks1] == [1, 2]
    assert exp1 == []

    # Frame 2: track 1 shifts horizontally past IoU=0 (fast car), track 2 overlaps via IoU
    det2 = [DetectionInput((250, 102, 370, 142), 0.91), DetectionInput((710, 302, 830, 342), 0.88)]
    tracks2, exp2 = tracker.update(det2, 1280, 720, now_monotonic=1.1)
    assert [t.track_id for t in tracks2] == [1, 2]
    assert exp2 == []

    # Missing detections for max_missed_frames + 1 expires tracks.
    for step in range(3):
        _, expired = tracker.update([], 1280, 720, now_monotonic=2.0 + step)
    assert {t.track_id for t in expired} == {1, 2}
    assert tracker.active_count == 0


def test_static_plate_detection_and_top_k_crop_bounding() -> None:
    cfg = TrackerConfig(
        static_plate_check_enabled=True,
        static_duration_sec=5.0,
        static_max_displacement_px=6.0,
    )
    tracker = PlateTracker(cfg)
    det = [DetectionInput((100, 100, 260, 150), 0.95)]
    tracks, _ = tracker.update(det, 1280, 720, now_monotonic=10.0)
    track = tracks[0]

    # Add 6 crop samples with varying sharpness; only top_k=3 should remain.
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    for idx, sharp in enumerate([12.0, 80.0, 45.0, 120.0, 95.0, 200.0]):
        sample = CropSample(
            crop_bgr=np.zeros((40, 120, 3), dtype=np.uint8),
            bbox=(100, 100, 260, 150),
            det_confidence=0.95,
            sharpness=sharp,
            frame_index=idx,
            utc_ts=datetime.now(timezone.utc),
            monotonic_ts=10.0 + idx,
        )
        track.add_crop_sample(sample, frame, top_k=3, passed_sharpness=True)

    assert [s.sharpness for s in track.top_crops] == [200.0, 120.0, 95.0]

    # Still stationary after 6s -> flagged static!
    tracker.update([DetectionInput((102, 101, 262, 151), 0.95)], 1280, 720, now_monotonic=16.0)
    assert track.static_flagged is True
