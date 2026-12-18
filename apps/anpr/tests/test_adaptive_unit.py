"""Unit tests for AdaptiveConfig, state machine transitions, hysteresis, suppression, and PreRollBuffer."""

from __future__ import annotations

from datetime import datetime, timezone

import cv2
import numpy as np
import pytest

from anpr_core.adaptive import AdaptiveState, AdaptiveStateMachine
from anpr_core.capture import CapturedFrame
from anpr_core.config import AdaptiveConfig, ConfigError, load_config
from anpr_core.motion import MotionGate
from anpr_core.preroll import GopPacketRingBuffer, PreRollBuffer


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> float:
        self.now += delta
        return self.now


def _blank_frame(luma: int = 80, w: int = 640, h: int = 360) -> np.ndarray:
    return np.full((h, w, 3), luma, dtype=np.uint8)


def _moving_car_frame(x: int, luma_bg: int = 80, w: int = 640, h: int = 360) -> np.ndarray:
    img = _blank_frame(luma_bg, w, h)
    cv2.rectangle(img, (x, 120), (x + 150, 230), (235, 235, 235), -1)
    return img


def test_default_power_mode_is_always_on_and_roi_validation() -> None:
    cfg = load_config(environ={})
    assert cfg.power_mode == "always_on"

    # ignore_polygons completely wiping out roi_polygon must fail fast.
    with pytest.raises(ConfigError, match="completely covers"):
        load_config(
            cli_overrides={
                "adaptive": {
                    "roi_polygon": [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]],
                    "ignore_polygons": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]],
                }
            },
            environ={},
        )


def test_state_machine_transitions_noise_rejection_and_hangover() -> None:
    clock = FakeClock(1000.0)
    cfg = AdaptiveConfig(
        motion_method="frame_diff",
        min_motion_area_pct=1.5,
        wake_confirm_frames=2,
        hangover_sec=3.0,
        cooldown_hysteresis_ratio=0.7,
        min_active_sec=0.5,
        probe_on_startup=False,
        probe_interval_sec=0.0,
    )
    sm = AdaptiveStateMachine(cfg, clock=clock)
    assert sm.state == AdaptiveState.IDLE

    # Prime background model with 2 empty frames.
    sm.step(_blank_frame(), active_tracks=0, now_monotonic=clock.advance(0.2))
    sm.step(_blank_frame(), active_tracks=0, now_monotonic=clock.advance(0.2))
    assert sm.state == AdaptiveState.IDLE

    # Single-frame spike -> IDLE -> WAKING, then disappears -> WAKING -> IDLE (rejected).
    d1, _ = sm.step(_moving_car_frame(100), active_tracks=0, now_monotonic=clock.advance(0.2))
    assert d1.state == AdaptiveState.WAKING
    d2, _ = sm.step(_blank_frame(), active_tracks=0, now_monotonic=clock.advance(0.2))
    assert d2.state == AdaptiveState.IDLE
    assert d2.reason == "wake_noise_rejected"

    # Two consecutive motion frames -> IDLE -> WAKING -> ACTIVE!
    sm.step(_blank_frame(), active_tracks=0, now_monotonic=clock.advance(0.2))
    d3, _ = sm.step(_moving_car_frame(120), active_tracks=0, now_monotonic=clock.advance(0.2))
    assert d3.state == AdaptiveState.WAKING
    d4, _ = sm.step(_moving_car_frame(180), active_tracks=0, now_monotonic=clock.advance(0.2))
    assert d4.state == AdaptiveState.ACTIVE
    assert d4.just_woke_to_active is True

    # Stay ACTIVE while active_tracks > 0.
    d5, _ = sm.step(_blank_frame(), active_tracks=1, now_monotonic=clock.advance(0.6))
    assert d5.state == AdaptiveState.ACTIVE

    # No active tracks -> ACTIVE -> COOLDOWN.
    d6, _ = sm.step(_blank_frame(), active_tracks=0, now_monotonic=clock.advance(0.2))
    assert d6.state == AdaptiveState.COOLDOWN

    # Hysteresis motion during COOLDOWN returns directly to ACTIVE without dropping to IDLE!
    d7, _ = sm.step(_moving_car_frame(260), active_tracks=0, now_monotonic=clock.advance(0.5))
    assert d7.state == AdaptiveState.ACTIVE
    assert d7.reason == "cooldown_hysteresis_motion"

    # Drain tracks and hold past min_active_sec & hangover_sec -> returns to IDLE.
    clock.advance(0.6)
    d8, _ = sm.step(_blank_frame(), active_tracks=0, now_monotonic=clock.advance(0.2))
    assert d8.state == AdaptiveState.COOLDOWN
    clock.advance(3.1)
    d9, _ = sm.step(_blank_frame(), active_tracks=0, now_monotonic=clock.advance(0.1))
    assert d9.state == AdaptiveState.IDLE
    assert d9.reason == "hangover_expired"


def test_global_change_suppression_on_ir_cut_or_exposure_jump() -> None:
    clock = FakeClock(500.0)
    cfg = AdaptiveConfig(
        motion_method="mog2",
        global_luma_jump_thresh=18.0,
        global_suppress_sec=1.0,
        probe_on_startup=False,
    )
    gate = MotionGate(cfg)

    for _ in range(5):
        gate.evaluate(_blank_frame(40), clock.advance(0.2))

    # Sudden global brightness jump (+90 luma, IR cut switch / AE jump).
    jump_res = gate.evaluate(_blank_frame(130), clock.advance(0.2))
    assert jump_res.global_jump_detected is True
    assert jump_res.suppressed is True

    # Remains suppressed during the 1.0 s window even if residual background ghosts exist.
    still_suppressed = gate.evaluate(_blank_frame(130), clock.advance(0.5))
    assert still_suppressed.suppressed is True

    # After 1.0 s window expires, background already adapted -> no false trigger.
    after = gate.evaluate(_blank_frame(130), clock.advance(0.7))
    assert after.suppressed is False
    assert after.motion_area_pct < cfg.min_motion_area_pct


def test_preroll_ring_buffer_time_and_byte_bounds() -> None:
    buf = PreRollBuffer(pre_roll_sec=2.0, max_buffer_mb=0.5, compression="none")
    # Each 320x240 BGR frame is 230,400 bytes (~0.22 MB); max_buffer_mb=0.5 fits max 2 full-res frames.
    for i in range(6):
        frame = np.full((240, 320, 3), i * 20, dtype=np.uint8)
        gray = np.full((60, 80), i * 20, dtype=np.uint8)
        cap = CapturedFrame(
            frame=frame,
            frame_index=i + 1,
            monotonic_ts=10.0 + i * 0.2,
            utc_ts=datetime.now(timezone.utc),
            width=320,
            height=240,
        )
        buf.push(cap, downscaled_gray=gray)
        assert buf.current_bytes <= buf.max_bytes

    drained = buf.drain_full_res(11.0)
    # Only the newest frames fitting within max_buffer_mb retain full-res payloads.
    assert 1 <= len(drained) <= 2
    assert drained[-1].frame_index == 6
    assert len(buf) == 0

    # JPEG compression mode fits more frames in the same budget and decodes cleanly.
    buf_jpg = PreRollBuffer(pre_roll_sec=2.0, max_buffer_mb=0.5, compression="jpeg")
    for i in range(5):
        frame = _moving_car_frame(i * 40, w=320, h=240)
        buf_jpg.push(
            CapturedFrame(
                frame=frame,
                frame_index=i + 1,
                monotonic_ts=20.0 + i * 0.2,
                utc_ts=datetime.now(timezone.utc),
                width=320,
                height=240,
            )
        )
    drained_jpg = buf_jpg.drain_full_res(20.8)
    assert len(drained_jpg) == 5
    assert [f.frame_index for f in drained_jpg] == [1, 2, 3, 4, 5]

    # GOP packet buffer respects GOP boundaries and max_buffer_mb.
    class FakePkt:
        def __init__(self, size: int, is_keyframe: bool) -> None:
            self.size = size
            self.is_keyframe = is_keyframe

    gop_buf = GopPacketRingBuffer(pre_roll_sec=2.0, max_buffer_mb=0.01)
    gop_buf.push_packet(FakePkt(4000, True), 1.0)
    gop_buf.push_packet(FakePkt(2000, False), 1.2)
    gop_buf.push_packet(FakePkt(4000, True), 2.5)
    gop_buf.push_packet(FakePkt(2000, False), 2.7)
    pkts = gop_buf.drain_packets()
    assert len(pkts) >= 2
