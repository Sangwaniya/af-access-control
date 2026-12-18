"""Memory- and duration-bounded RAM pre-roll ring buffer for zero-frame-loss wake."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import cv2
import numpy as np

from anpr_core.capture import CapturedFrame


@dataclass
class PreRollEntry:
    """Single buffered pre-roll frame holding downscaled copy and optional full-res payload."""

    frame_bgr: np.ndarray | None
    encoded_jpeg: bytes | None
    downscaled_gray: np.ndarray | None
    frame_index: int
    monotonic_ts: float
    utc_ts: datetime
    width: int
    height: int
    resolution_changed: bool
    byte_size: int


class PreRollBuffer:
    """
    Thread-safe ring buffer holding the last pre_roll_sec of frames capped at max_buffer_mb.

    Keeps downscaled grayscale frames for motion history and full-resolution frames (raw BGR or
    JPEG-compressed) for the most recent frames fitting within max_buffer_mb.
    """

    def __init__(
        self,
        pre_roll_sec: float = 2.0,
        max_buffer_mb: float = 64.0,
        compression: Literal["none", "jpeg"] = "none",
    ) -> None:
        self._lock = threading.Lock()
        self._pre_roll_sec = max(0.0, pre_roll_sec)
        self._max_bytes = max(1024, int(max_buffer_mb * 1024 * 1024))
        self._compression = compression
        self._entries: deque[PreRollEntry] = deque()
        self._total_bytes = 0

    @property
    def current_bytes(self) -> int:
        """Current RAM usage of buffered pre-roll entries in bytes."""
        with self._lock:
            return self._total_bytes

    @property
    def max_bytes(self) -> int:
        """Configured hard byte cap."""
        with self._lock:
            return self._max_bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def update_limits(
        self,
        pre_roll_sec: float,
        max_buffer_mb: float,
        compression: Literal["none", "jpeg"],
    ) -> None:
        """Hot-reload pre-roll bounds safely."""
        with self._lock:
            self._pre_roll_sec = max(0.0, pre_roll_sec)
            self._max_bytes = max(1024, int(max_buffer_mb * 1024 * 1024))
            self._compression = compression
            self._evict_overflow_locked()

    def push(
        self,
        captured: CapturedFrame,
        downscaled_gray: np.ndarray | None = None,
    ) -> None:
        """Append a frame, pruning expired entries and enforcing max_buffer_mb."""
        if self._pre_roll_sec <= 0:
            return

        gray_copy = downscaled_gray.copy() if downscaled_gray is not None else None
        gray_bytes = int(gray_copy.nbytes) if gray_copy is not None else 0

        frame_copy: np.ndarray | None = None
        encoded_jpeg: bytes | None = None
        full_bytes = 0

        if self._compression == "jpeg":
            ok, buf = cv2.imencode(".jpg", captured.frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if ok:
                encoded_jpeg = buf.tobytes()
                full_bytes = len(encoded_jpeg)
        else:
            frame_copy = captured.frame
            full_bytes = int(frame_copy.nbytes)

        entry_bytes = gray_bytes + full_bytes
        if entry_bytes > self._max_bytes:
            # Drop full-res payload if a single raw frame exceeds total buffer budget.
            frame_copy = None
            encoded_jpeg = None
            entry_bytes = gray_bytes
            if entry_bytes > self._max_bytes:
                return

        entry = PreRollEntry(
            frame_bgr=frame_copy,
            encoded_jpeg=encoded_jpeg,
            downscaled_gray=gray_copy,
            frame_index=captured.frame_index,
            monotonic_ts=captured.monotonic_ts,
            utc_ts=captured.utc_ts,
            width=captured.width,
            height=captured.height,
            resolution_changed=captured.resolution_changed,
            byte_size=entry_bytes,
        )

        with self._lock:
            self._prune_expired_locked(captured.monotonic_ts)
            self._entries.append(entry)
            self._total_bytes += entry.byte_size
            self._evict_overflow_locked()

    def drain_full_res(self, now_monotonic: float) -> list[CapturedFrame]:
        """
        Consume and return all buffered full-resolution frames within pre_roll_sec
        in chronological order.
        """
        with self._lock:
            self._prune_expired_locked(now_monotonic)
            entries = list(self._entries)
            self._entries.clear()
            self._total_bytes = 0

        frames: list[CapturedFrame] = []
        for entry in entries:
            frame = entry.frame_bgr
            if frame is None and entry.encoded_jpeg is not None:
                arr = np.frombuffer(entry.encoded_jpeg, dtype=np.uint8)
                decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if decoded is not None and decoded.size > 0:
                    frame = decoded
            if frame is None:
                continue
            frames.append(
                CapturedFrame(
                    frame=frame,
                    frame_index=entry.frame_index,
                    monotonic_ts=entry.monotonic_ts,
                    utc_ts=entry.utc_ts,
                    width=entry.width,
                    height=entry.height,
                    resolution_changed=entry.resolution_changed,
                )
            )
        return frames

    def clear(self) -> None:
        """Drop all buffered frames."""
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0

    def _prune_expired_locked(self, now_monotonic: float) -> None:
        cutoff = now_monotonic - self._pre_roll_sec
        while self._entries and self._entries[0].monotonic_ts < cutoff:
            old = self._entries.popleft()
            self._total_bytes -= old.byte_size

    def _evict_overflow_locked(self) -> None:
        # First shed full-res payloads from oldest entries while preserving downscaled motion copies.
        for entry in self._entries:
            if self._total_bytes <= self._max_bytes:
                break
            if entry.frame_bgr is not None or entry.encoded_jpeg is not None:
                gray_bytes = int(entry.downscaled_gray.nbytes) if entry.downscaled_gray is not None else 0
                freed = entry.byte_size - gray_bytes
                entry.frame_bgr = None
                entry.encoded_jpeg = None
                entry.byte_size = gray_bytes
                self._total_bytes -= max(0, freed)

        while self._entries and self._total_bytes > self._max_bytes:
            old = self._entries.popleft()
            self._total_bytes -= old.byte_size


class GopPacketRingBuffer:
    """
    Bounded compressed packet buffer storing the most recent GOP(s) within max_buffer_bytes
    for Option A/B PyAV paths so waking can decode pre-roll frames without IDLE decode cost.
    """

    def __init__(self, pre_roll_sec: float = 2.0, max_buffer_mb: float = 16.0) -> None:
        self._lock = threading.Lock()
        self._pre_roll_sec = max(0.0, pre_roll_sec)
        self._max_bytes = max(1024, int(max_buffer_mb * 1024 * 1024))
        self._gops: deque[tuple[float, list[Any], int]] = deque()
        self._total_bytes = 0

    def push_packet(self, packet: Any, now_monotonic: float) -> None:
        """Append encoded packet, starting a new GOP group on keyframes."""
        if self._pre_roll_sec <= 0:
            return
        pkt_bytes = int(getattr(packet, "size", 0) or 0)
        is_key = bool(getattr(packet, "is_keyframe", False))

        with self._lock:
            if is_key or not self._gops:
                self._gops.append((now_monotonic, [packet], pkt_bytes))
            else:
                ts0, pkts, sz = self._gops[-1]
                pkts.append(packet)
                self._gops[-1] = (ts0, pkts, sz + pkt_bytes)
            self._total_bytes += pkt_bytes

            cutoff = now_monotonic - self._pre_roll_sec
            while len(self._gops) > 1 and self._gops[1][0] < cutoff:
                _, _, removed_sz = self._gops.popleft()
                self._total_bytes -= removed_sz

            while len(self._gops) > 1 and self._total_bytes > self._max_bytes:
                _, _, removed_sz = self._gops.popleft()
                self._total_bytes -= removed_sz

    def drain_packets(self) -> list[Any]:
        """Return buffered GOP-aligned packets chronologically and clear the buffer."""
        with self._lock:
            packets: list[Any] = []
            for _, pkts, _ in self._gops:
                packets.extend(pkts)
            self._gops.clear()
            self._total_bytes = 0
            return packets
