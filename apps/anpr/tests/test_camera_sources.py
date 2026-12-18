"""Step 1 tests: stream source validation, SSRF/scheme blocking, redaction, and quality advisor."""

from __future__ import annotations

import numpy as np

from anpr_core.sources import (
    CameraStatus,
    assess_stream_quality,
    build_authenticated_url,
    classify_stream_error,
    ffmpeg_protocol_whitelist,
    is_corrupt_or_flat_frame,
    redact_url,
    validate_stream_url,
)


def test_url_allowlist_and_ssrf_blocking() -> None:
    assert validate_stream_url("rtsp://192.168.1.50:554/Streaming/Channels/101")[0] is True
    assert validate_stream_url("rtsps://cam.example.com:322/live")[0] is True

    for bad in (
        "file:///etc/passwd",
        "concat:/etc/passwd",
        "pipe:0",
        "data:text/plain,abc",
        "rtsp://127.0.0.1:554/live",
        "http://localhost:8080/video",
        "http://169.254.169.254/latest/meta-data/",
        "rtsp://192.168.1.50/live\r\nInjected: 1",
    ):
        ok, _ = validate_stream_url(bad)
        assert not ok, f"Expected blocked URL: {bad}"

    assert validate_stream_url("rtsp://127.0.0.1:8554/cam1", allow_loopback_or_link_local=True)[0] is True
    wl = ffmpeg_protocol_whitelist()
    assert "file" not in wl and "concat" not in wl and "pipe" not in wl


def test_credential_encoding_and_redaction() -> None:
    built = build_authenticated_url("rtsp://192.168.1.20:554/h264", "admin", "p@ss:w/o#rd?")
    assert "admin:p%40ss%3Aw%2Fo%23rd%3F@192.168.1.20:554/h264" == built[len("rtsp://") :]
    redacted = redact_url(built)
    assert "p%40ss" not in redacted and "admin" not in redacted
    assert redacted == "rtsp://***:***@192.168.1.20:554/h264"


def test_corrupt_frame_error_classification_and_advisor() -> None:
    gray = np.full((240, 320, 3), 128, dtype=np.uint8)
    green = np.zeros((240, 320, 3), dtype=np.uint8)
    green[:, :, 1] = 200
    good = np.random.default_rng(42).integers(0, 255, size=(240, 320, 3), dtype=np.uint8)
    assert is_corrupt_or_flat_frame(gray) is True
    assert is_corrupt_or_flat_frame(green) is True
    assert is_corrupt_or_flat_frame(good) is False

    assert classify_stream_error("HTTP 401 Unauthorized")[0] == CameraStatus.AUTH_FAILED
    assert classify_stream_error("RTSP 404 Not Found")[0] == CameraStatus.BAD_URL
    assert classify_stream_error("Unsupported HEVC codec")[0] == CameraStatus.UNSUPPORTED_CODEC
    assert classify_stream_error("Connection timed out")[0] == CameraStatus.OFFLINE

    warns = assess_stream_quality(
        fps=6.0, width=320, height=240, codec="h265+", bitrate_kbps=250.0, keyframe_interval_sec=6.0
    )
    assert len(warns) == 5
