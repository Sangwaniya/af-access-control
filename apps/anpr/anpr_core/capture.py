"""Resilient video capture thread with bounded latest-frame buffer and stream health checks."""

from __future__ import annotations

import logging
import os
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

import cv2
import numpy as np

from anpr_core.config import CameraConfig
from anpr_core.logging_setup import sanitize_url

if TYPE_CHECKING:
    from anpr_core.preroll import GopPacketRingBuffer, PreRollBuffer

LOGGER = logging.getLogger(__name__)


class VideoCaptureLike(Protocol):
    """Protocol abstracting cv2.VideoCapture for testing."""

    def isOpened(self) -> bool:  # noqa: N802
        """Return True if capture handle is open."""

    def read(self) -> tuple[bool, np.ndarray | None]:
        """Read next frame."""

    def release(self) -> None:
        """Release capture resources."""

    def set(self, prop_id: int, value: float) -> bool:
        """Set a capture property."""

    def get(self, prop_id: int) -> float:
        """Get a capture property."""


@dataclass(frozen=True)
class CapturedFrame:
    """Single captured video frame with monotonic and UTC timestamps."""

    frame: np.ndarray
    frame_index: int
    monotonic_ts: float
    utc_ts: datetime
    width: int
    height: int
    resolution_changed: bool = False
    is_substream: bool = False


class LatestFrameBuffer:
    """
    Thread-safe capacity-1 buffer that keeps only the latest frame.

    Never builds a backlog: putting a new frame overwrites any unread frame and
    increments the dropped-frame counter.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._latest: CapturedFrame | None = None
        self._eof = False
        self._dropped_frames = 0

    def put(self, item: CapturedFrame) -> None:
        """Store the latest frame, dropping any previous unconsumed frame."""
        with self._cond:
            if self._latest is not None:
                self._dropped_frames += 1
            self._latest = item
            self._cond.notify_all()

    def get(self, timeout_sec: float = 0.25) -> CapturedFrame | None:
        """Wait up to timeout_sec for a frame and consume it, or return None."""
        with self._cond:
            if self._latest is None and not self._eof:
                self._cond.wait(timeout=timeout_sec)
            item = self._latest
            self._latest = None
            return item

    def mark_eof(self) -> None:
        """Signal that no more frames will be produced."""
        with self._cond:
            self._eof = True
            self._cond.notify_all()

    def reset_eof(self) -> None:
        """Reset EOF flag (used if capture thread is restarted)."""
        with self._cond:
            self._eof = False

    @property
    def is_eof(self) -> bool:
        """Return True when capture has permanently reached end-of-stream and buffer is empty."""
        with self._lock:
            return self._eof and self._latest is None

    @property
    def depth(self) -> int:
        """Return current queue depth (0 or 1)."""
        with self._lock:
            return 1 if self._latest is not None else 0

    @property
    def dropped_frames(self) -> int:
        """Total frames dropped due to slower downstream inference."""
        with self._lock:
            return self._dropped_frames


def is_rtsp_source(source: str | int) -> bool:
    """Return True if the source string represents an RTSP/network stream."""
    return isinstance(source, str) and source.lower().startswith(("rtsp://", "rtsps://", "http://", "https://"))


def is_file_source(source: str | int) -> bool:
    """Return True if the source represents a local video file rather than live device/stream."""
    return isinstance(source, str) and not is_rtsp_source(source)


def default_capture_factory(
    source: str | int,
    cfg: CameraConfig,
    hwaccel: bool = False,
) -> VideoCaptureLike:
    """Open cv2.VideoCapture with RTSP TCP transport, timeouts, and optional HW decode."""
    params: list[int] = []
    if hwaccel:
        hw_prop = getattr(cv2, "CAP_PROP_HW_ACCELERATION", None)
        hw_any = getattr(cv2, "VIDEO_ACCELERATION_ANY", None)
        if isinstance(hw_prop, int) and isinstance(hw_any, int):
            params.extend([hw_prop, hw_any])

    if is_rtsp_source(source):
        assert isinstance(source, str)
        timeout_us = int(cfg.read_timeout_ms * 1000)
        open_timeout_us = int(cfg.open_timeout_ms * 1000)
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
            f"rtsp_transport;{cfg.rtsp_transport}|stimeout;{open_timeout_us}|rw_timeout;{timeout_us}"
        )
        cap = (
            cv2.VideoCapture(source, cv2.CAP_FFMPEG, params)
            if params
            else cv2.VideoCapture(source, cv2.CAP_FFMPEG)
        )
    elif isinstance(source, int):
        cap = cv2.VideoCapture(source)
    else:
        cap = (
            cv2.VideoCapture(source, cv2.CAP_FFMPEG, params)
            if params
            else cv2.VideoCapture(source, cv2.CAP_FFMPEG)
        )

    if cap.isOpened():
        for prop_name, val in (
            ("CAP_PROP_BUFFERSIZE", float(cfg.buffer_size)),
            ("CAP_PROP_OPEN_TIMEOUT_MSEC", float(cfg.open_timeout_ms)),
            ("CAP_PROP_READ_TIMEOUT_MSEC", float(cfg.read_timeout_ms)),
        ):
            prop_id = getattr(cv2, prop_name, None)
            if isinstance(prop_id, int):
                try:
                    cap.set(prop_id, val)
                except cv2.error:
                    pass
    return cap


def compute_backoff_delay(
    attempt: int,
    initial_sec: float,
    max_sec: float,
    multiplier: float,
    rng: random.Random | None = None,
) -> float:
    """Compute exponential backoff delay with equal jitter to prevent thundering herd."""
    exp_delay = min(max_sec, initial_sec * (multiplier ** max(0, attempt)))
    rand = rng or random
    return rand.uniform(0.5 * exp_delay, exp_delay)


def _is_valid_frame(frame: np.ndarray | None) -> bool:
    """Verify frame is a non-empty 3-channel (or 4-channel) uint8-like BGR image."""
    if frame is None or not isinstance(frame, np.ndarray):
        return False
    if frame.size == 0 or frame.ndim != 3:
        return False
    h, w, c = frame.shape
    return h >= 8 and w >= 8 and c in (3, 4)


def _frame_fingerprint(frame: np.ndarray) -> np.ndarray:
    """Compute small downsampled grayscale thumbnail for frozen/black frame checks."""
    small = cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA)
    if small.shape[2] == 4:
        return cv2.cvtColor(small, cv2.COLOR_BGRA2GRAY)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)


@dataclass
class CaptureMetrics:
    """Observable capture thread counters and health indicators."""

    frames_read: int = 0
    corrupt_frames: int = 0
    reconnects: int = 0
    resolution_changes: int = 0
    frozen_reconnects: int = 0
    stall_reconnects: int = 0
    black_frame_active: bool = False
    connected: bool = False
    last_frame_monotonic: float = 0.0
    last_error: str | None = None


class CaptureThread(threading.Thread):
    """
    Continuously reads frames into a LatestFrameBuffer, handling RTSP drops,
    corrupt/frozen/black frames, resolution changes, and exponential backoff reconnects.
    """

    def __init__(
        self,
        config: CameraConfig,
        frame_buffer: LatestFrameBuffer,
        stop_event: threading.Event,
        pause_event: threading.Event | None = None,
        capture_factory: Callable[[str | int, CameraConfig], VideoCaptureLike] = default_capture_factory,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
        is_active_fn: Callable[[], bool] | None = None,
        idle_decode_mode: Literal["auto", "substream", "keyframe_only", "hwaccel", "skip_infer"] = "skip_infer",
        idle_fps: float = 6.0,
        preroll_buffer: PreRollBuffer | None = None,
    ) -> None:
        super().__init__(name="capture-worker", daemon=True)
        self._cfg = config
        self._buffer = frame_buffer
        self._stop_event = stop_event
        self._pause_event = pause_event
        self._capture_factory = capture_factory
        self._clock = clock
        self._sleep = sleep_fn
        self._is_active_fn = is_active_fn
        self._idle_decode_mode = idle_decode_mode
        self._idle_fps = max(0.5, idle_fps)
        self._preroll = preroll_buffer
        self._metrics_lock = threading.Lock()
        self.metrics = CaptureMetrics(last_frame_monotonic=clock())
        self.fatal_error: BaseException | None = None
        self._gop_buffer: GopPacketRingBuffer | None = None
        self._pyav_codec_name: str = "h264"
        self._pyav_extradata: bytes | None = None
        self._sub_cap: VideoCaptureLike | None = None

    def set_idle_fps(self, idle_fps: float) -> None:
        """Hot-reload target IDLE sampling rate."""
        self._idle_fps = max(0.5, idle_fps)

    def _effective_decode_mode(self, source: str | int) -> str:
        if self._is_active_fn is None:
            return "always_on"
        mode = self._idle_decode_mode
        if mode == "auto":
            if self._cfg.substream_source is not None:
                return "substream"
            return "skip_infer"
        if mode == "substream" and self._cfg.substream_source is None:
            return "skip_infer"
        if mode == "keyframe_only" and isinstance(source, int):
            return "skip_infer"
        return mode

    def drain_pyav_preroll(self) -> list[CapturedFrame]:
        """Decode any GOP-buffered PyAV packets upon wake in keyframe_only mode."""
        if self._gop_buffer is None:
            return []
        packets = self._gop_buffer.drain_packets()
        if not packets:
            return []
        try:
            import av

            codec = av.CodecContext.create(self._pyav_codec_name, "r")
            if self._pyav_extradata:
                codec.extradata = self._pyav_extradata
            frames: list[CapturedFrame] = []
            idx = 0
            for pkt in packets:
                for vf in codec.decode(pkt):
                    if not isinstance(vf, av.VideoFrame):
                        continue
                    bgr = vf.to_ndarray(format="bgr24")
                    idx += 1
                    frames.append(
                        CapturedFrame(
                            frame=bgr,
                            frame_index=idx,
                            monotonic_ts=self._clock(),
                            utc_ts=datetime.now(timezone.utc),
                            width=bgr.shape[1],
                            height=bgr.shape[0],
                        )
                    )
            return frames
        except Exception as exc:
            LOGGER.debug("PyAV pre-roll GOP decode skipped: %s", exc)
            return []

    def snapshot_metrics(self) -> CaptureMetrics:
        """Return a shallow copy of current capture metrics safely."""
        with self._metrics_lock:
            return CaptureMetrics(**vars(self.metrics))

    def _safe_source_label(self) -> str:
        src = self._cfg.source
        return sanitize_url(str(src)) if src is not None else "<none>"

    def _update_metrics(self, **kwargs: object) -> None:
        with self._metrics_lock:
            for key, val in kwargs.items():
                setattr(self.metrics, key, val)

    def _inc_metric(self, name: str, delta: int = 1) -> None:
        with self._metrics_lock:
            setattr(self.metrics, name, getattr(self.metrics, name) + delta)

    def _open_with_backoff(self, source: str | int) -> VideoCaptureLike | None:
        attempt = 0
        while not self._stop_event.is_set():
            try:
                cap = self._capture_factory(source, self._cfg)
                if cap is not None and cap.isOpened():
                    self._update_metrics(connected=True, last_error=None)
                    if attempt > 0:
                        LOGGER.info(
                            "Stream reconnected after %d attempt(s): %s",
                            attempt,
                            self._safe_source_label(),
                        )
                    return cap
                if cap is not None:
                    cap.release()
                err_msg = f"Failed to open capture source: {self._safe_source_label()}"
            except Exception as exc:
                err_msg = f"Capture open exception on {self._safe_source_label()}: {exc}"

            self._update_metrics(connected=False, last_error=err_msg)
            delay = compute_backoff_delay(
                attempt=attempt,
                initial_sec=self._cfg.reconnect_initial_delay_sec,
                max_sec=self._cfg.reconnect_max_delay_sec,
                multiplier=self._cfg.reconnect_multiplier,
            )
            LOGGER.warning("%s; retrying in %.2fs (attempt=%d)", err_msg, delay, attempt + 1)
            attempt += 1
            self._inc_metric("reconnects")
            self._stop_event.wait(timeout=delay)
        return None

    def run(self) -> None:
        """Capture loop running until stop_event is set or non-looping file reaches EOF."""
        try:
            self._run_loop()
        except BaseException as exc:
            self.fatal_error = exc
            self._update_metrics(connected=False, last_error=str(exc))
            LOGGER.exception("CaptureThread crashed unexpectedly: %s", exc)

    def _run_loop(self) -> None:
        source = self._cfg.source
        if source is None:
            raise ValueError("camera.source is not configured")

        if is_file_source(source) and not Path(str(source)).is_file():
            raise FileNotFoundError(f"Video file source does not exist: {source}")

        file_mode = is_file_source(source)
        decode_mode = self._effective_decode_mode(source)
        if decode_mode == "keyframe_only":
            self._run_pyav_keyframe_loop(source, file_mode)
            return

        cap: VideoCaptureLike | None = None
        sub_cap: VideoCaptureLike | None = None
        frame_index = 0
        last_shape: tuple[int, int] | None = None
        last_sub_shape: tuple[int, int] | None = None
        prev_fp: np.ndarray | None = None
        frozen_since: float | None = None
        black_since: float | None = None
        consecutive_failures = 0
        last_good_ts = self._clock()
        last_file_frame_ts = self._clock()
        last_idle_emit_ts = 0.0
        file_fps = 0.0

        try:
            while not self._stop_event.is_set():
                if self._pause_event is not None and self._pause_event.is_set():
                    self._sleep(0.05)
                    # Keep timestamps fresh while paused so pause does not look like a stall/freeze.
                    now = self._clock()
                    last_good_ts = now
                    frozen_since = None
                    self._update_metrics(last_frame_monotonic=now)
                    continue

                if cap is None:
                    cap = self._open_with_backoff(source)
                    if cap is None:
                        break
                    if decode_mode == "substream" and self._cfg.substream_source is not None and sub_cap is None:
                        try:
                            sub_cap = self._capture_factory(self._cfg.substream_source, self._cfg)
                            if not sub_cap.isOpened():
                                sub_cap.release()
                                sub_cap = None
                        except Exception as exc:
                            LOGGER.warning("Substream open failed (%s); falling back to main stream", exc)
                            sub_cap = None
                    last_good_ts = self._clock()
                    frozen_since = None
                    black_since = None
                    prev_fp = None
                    consecutive_failures = 0
                    if file_mode and self._cfg.file_realtime_pacing:
                        fps_prop = cap.get(cv2.CAP_PROP_FPS)
                        file_fps = fps_prop if 1.0 <= fps_prop <= 120.0 else 25.0
                        last_file_frame_ts = self._clock()

                if file_mode and self._cfg.file_realtime_pacing and file_fps > 0:
                    target_interval = 1.0 / file_fps
                    elapsed = self._clock() - last_file_frame_ts
                    if elapsed < target_interval:
                        self._sleep(min(0.05, target_interval - elapsed))
                    last_file_frame_ts = self._clock()

                in_active = self._is_active_fn() if self._is_active_fn is not None else True
                used_substream = False
                if not in_active and decode_mode == "substream" and sub_cap is not None:
                    # Keep main stream connection drained while decoding low-res sub-stream in IDLE.
                    grab_fn = getattr(cap, "grab", None)
                    main_ok = bool(grab_fn()) if callable(grab_fn) else True
                    sub_ret, sub_frame = sub_cap.read()
                    if not main_ok and file_mode:
                        ret, frame = False, None
                    elif sub_ret and _is_valid_frame(sub_frame):
                        ret, frame = True, sub_frame
                        used_substream = True
                    else:
                        ret, frame = cap.read()
                elif not in_active and decode_mode == "hwaccel":
                    now_chk = self._clock()
                    idle_interval = 1.0 / self._idle_fps
                    grab_fn = getattr(cap, "grab", None)
                    if (now_chk - last_idle_emit_ts) < idle_interval and not file_mode and callable(grab_fn):
                        ret = bool(grab_fn())
                        if not ret:
                            frame = None
                        else:
                            self._sleep(0.01)
                            continue
                    else:
                        ret, frame = cap.read()
                else:
                    ret, frame = cap.read()
                now = self._clock()

                if not ret or not _is_valid_frame(frame):
                    if file_mode:
                        # End of file reached cleanly.
                        cap.release()
                        cap = None
                        if sub_cap is not None:
                            sub_cap.release()
                            sub_cap = None
                        if self._cfg.file_loop:
                            LOGGER.info("Video file reached EOF; looping: %s", self._safe_source_label())
                            continue
                        LOGGER.info("Video file reached EOF: %s", self._safe_source_label())
                        self._buffer.mark_eof()
                        break

                    if ret and frame is not None:
                        self._inc_metric("corrupt_frames")
                    consecutive_failures += 1
                    stalled = (now - last_good_ts) >= self._cfg.stall_timeout_sec
                    if stalled or consecutive_failures >= 5:
                        reason = "stalled" if stalled else f"{consecutive_failures} read failures"
                        LOGGER.warning("Stream %s (%s); reconnecting", self._safe_source_label(), reason)
                        if stalled:
                            self._inc_metric("stall_reconnects")
                        self._inc_metric("reconnects")
                        self._update_metrics(connected=False, last_error=f"stream {reason}")
                        cap.release()
                        cap = None
                        if sub_cap is not None:
                            sub_cap.release()
                            sub_cap = None
                        prev_fp = None
                        frozen_since = None
                        black_since = None
                        self._stop_event.wait(
                            timeout=compute_backoff_delay(
                                attempt=0,
                                initial_sec=self._cfg.reconnect_initial_delay_sec,
                                max_sec=self._cfg.reconnect_max_delay_sec,
                                multiplier=self._cfg.reconnect_multiplier,
                            )
                        )
                    else:
                        self._sleep(0.02)
                    continue

                assert frame is not None
                if frame.shape[2] == 4:
                    frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)

                consecutive_failures = 0
                last_good_ts = now
                self._inc_metric("frames_read")
                self._update_metrics(last_frame_monotonic=now, connected=True, last_error=None)

                h, w = frame.shape[:2]
                if used_substream:
                    res_changed = False
                    if last_sub_shape is not None and last_sub_shape != (h, w):
                        prev_fp = None
                        frozen_since = None
                    last_sub_shape = (h, w)
                else:
                    res_changed = last_shape is not None and last_shape != (h, w)
                    if res_changed:
                        self._inc_metric("resolution_changes")
                        LOGGER.warning(
                            "Stream resolution changed on %s: %s -> %s",
                            self._safe_source_label(),
                            last_shape,
                            (h, w),
                        )
                        prev_fp = None
                        frozen_since = None
                    last_shape = (h, w)

                fp = _frame_fingerprint(frame)
                mean_luma = float(np.mean(fp))
                std_luma = float(np.std(fp))

                # Black / covered camera detection.
                if (
                    self._cfg.black_frame_timeout_sec > 0
                    and mean_luma < self._cfg.black_frame_luma_threshold
                    and std_luma < self._cfg.black_frame_std_threshold
                ):
                    if black_since is None:
                        black_since = now
                    elif (now - black_since) >= self._cfg.black_frame_timeout_sec:
                        if not self.snapshot_metrics().black_frame_active:
                            LOGGER.warning(
                                "Black/covered frame persisted for >= %.1fs on %s",
                                self._cfg.black_frame_timeout_sec,
                                self._safe_source_label(),
                            )
                        self._update_metrics(black_frame_active=True)
                else:
                    black_since = None
                    if self.snapshot_metrics().black_frame_active:
                        self._update_metrics(black_frame_active=False)

                # Frozen encoder frame detection (live streams only).
                if not file_mode and self._cfg.frozen_timeout_sec > 0 and prev_fp is not None:
                    diff = float(np.mean(np.abs(fp.astype(np.int16) - prev_fp.astype(np.int16))))
                    if diff <= self._cfg.frozen_diff_threshold:
                        if frozen_since is None:
                            frozen_since = now
                        elif (now - frozen_since) >= self._cfg.frozen_timeout_sec:
                            LOGGER.warning(
                                "Frozen frame detected for %.1fs on %s (MAE=%.3f); reconnecting",
                                now - frozen_since,
                                self._safe_source_label(),
                                diff,
                            )
                            self._inc_metric("frozen_reconnects")
                            self._inc_metric("reconnects")
                            self._update_metrics(connected=False, last_error="frozen stream")
                            cap.release()
                            cap = None
                            prev_fp = None
                            frozen_since = None
                            continue
                    else:
                        frozen_since = None
                prev_fp = fp

                frame_index += 1
                last_idle_emit_ts = now
                captured = CapturedFrame(
                    frame=frame,
                    frame_index=frame_index,
                    monotonic_ts=now,
                    utc_ts=datetime.now(timezone.utc),
                    width=w,
                    height=h,
                    resolution_changed=res_changed,
                    is_substream=used_substream,
                )
                if self._preroll is not None and not in_active:
                    self._preroll.push(captured)
                self._buffer.put(captured)
        finally:
            if sub_cap is not None:
                sub_cap.release()
            if cap is not None:
                cap.release()
            self._update_metrics(connected=False)

    def _run_pyav_keyframe_loop(self, source: str | int, file_mode: bool) -> None:
        """Option B: decode keyframes only (skip_frame=NONKEY) in IDLE using PyAV."""
        import av

        from anpr_core.preroll import GopPacketRingBuffer

        self._gop_buffer = GopPacketRingBuffer(pre_roll_sec=2.5, max_buffer_mb=16.0)
        attempt = 0
        frame_index = 0
        last_shape: tuple[int, int] | None = None

        while not self._stop_event.is_set():
            container: Any = None
            try:
                opts: dict[str, str] = {}
                if is_rtsp_source(source):
                    opts = {
                        "rtsp_transport": self._cfg.rtsp_transport,
                        "stimeout": str(int(self._cfg.open_timeout_ms * 1000)),
                    }
                container = av.open(str(source), options=opts)
                stream = container.streams.video[0]
                self._pyav_codec_name = str(stream.codec_context.name or "h264")
                extra = stream.codec_context.extradata
                self._pyav_extradata = bytes(extra) if extra else None
                self._update_metrics(connected=True, last_error=None)
                attempt = 0

                for pkt in container.demux(stream):
                    if self._stop_event.is_set():
                        break
                    if self._pause_event is not None and self._pause_event.is_set():
                        self._sleep(0.05)
                        continue
                    now = self._clock()
                    in_active = self._is_active_fn() if self._is_active_fn is not None else True
                    stream.codec_context.skip_frame = "DEFAULT" if in_active else "NONKEY"
                    if not in_active and pkt.dts is not None:
                        self._gop_buffer.push_packet(pkt, now)

                    for vf in pkt.decode():
                        bgr = vf.to_ndarray(format="bgr24")
                        h, w = bgr.shape[:2]
                        res_changed = last_shape is not None and last_shape != (h, w)
                        last_shape = (h, w)
                        frame_index += 1
                        self._inc_metric("frames_read")
                        self._update_metrics(last_frame_monotonic=now, connected=True, last_error=None)
                        captured = CapturedFrame(
                            frame=bgr,
                            frame_index=frame_index,
                            monotonic_ts=now,
                            utc_ts=datetime.now(timezone.utc),
                            width=w,
                            height=h,
                            resolution_changed=res_changed,
                        )
                        if self._preroll is not None and not in_active:
                            self._preroll.push(captured)
                        self._buffer.put(captured)

                if file_mode:
                    if self._cfg.file_loop:
                        continue
                    self._buffer.mark_eof()
                    break
            except Exception as exc:
                self._update_metrics(connected=False, last_error=str(exc))
                if file_mode and not Path(str(source)).is_file():
                    raise FileNotFoundError(f"Video file not found: {source}") from exc
                delay = compute_backoff_delay(
                    attempt=attempt,
                    initial_sec=self._cfg.reconnect_initial_delay_sec,
                    max_sec=self._cfg.reconnect_max_delay_sec,
                    multiplier=self._cfg.reconnect_multiplier,
                )
                LOGGER.warning("PyAV stream error (%s); reconnecting in %.2fs", exc, delay)
                attempt += 1
                self._inc_metric("reconnects")
                self._stop_event.wait(timeout=delay)
            finally:
                if container is not None:
                    try:
                        container.close()
                    except Exception:
                        pass
