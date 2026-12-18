"""Stream source abstraction, URL/SSRF validation, credential redaction, and connection diagnostics."""

from __future__ import annotations

import ipaddress
import re
import socket
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote, urlparse, urlunparse

import cv2
import numpy as np


class CameraStatus(str, Enum):
    """Per-camera operational lifecycle state."""

    CONNECTING = "CONNECTING"
    ONLINE = "ONLINE"
    DEGRADED = "DEGRADED"
    OFFLINE = "OFFLINE"
    AUTH_FAILED = "AUTH_FAILED"
    BAD_URL = "BAD_URL"
    UNSUPPORTED_CODEC = "UNSUPPORTED_CODEC"
    DISABLED = "DISABLED"


ALLOWED_NETWORK_SCHEMES = frozenset({"rtsp", "rtsps", "http", "https"})
GENERIC_FFMPEG_SCHEMES = frozenset({"hls", "udp", "srt", "rtmp"})
FORBIDDEN_SCHEMES = frozenset({"file", "concat", "pipe", "data", "javascript", "vbscript", "gopher"})

_CRED_URL_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+)@")


@dataclass
class CameraSourceSpec:
    """Validated per-camera source and stream configuration."""

    id: str
    name: str
    source_type: Literal["rtsp", "rtsps", "onvif", "http_mjpeg", "usb", "file", "ffmpeg"] = "rtsp"
    main_url: str = ""
    sub_url: str = ""
    transport: Literal["tcp", "udp", "auto"] = "tcp"
    expected_codec: Literal["auto", "h264", "h265"] = "auto"
    connect_timeout_sec: float = 5.0
    read_timeout_sec: float = 5.0
    fps_cap: float = 15.0
    inference_width: int = 1280
    inference_height: int = 720
    hw_decode: Literal["auto", "off"] = "auto"
    username: str = ""
    password: str = ""
    enabled: bool = True
    allow_private_ranges: bool = False
    allow_generic_ffmpeg: bool = False


@dataclass
class CameraTelemetry:
    """Live per-camera runtime health and stream telemetry."""

    camera_id: str
    status: CameraStatus = CameraStatus.OFFLINE
    fps: float = 0.0
    resolution: str = "0x0"
    codec: str = "unknown"
    bitrate_kbps: float = 0.0
    latency_ms: float = 0.0
    last_frame_utc: str = ""
    uptime_sec: float = 0.0
    reconnect_count: int = 0
    last_error: str = ""
    fix_hint: str = ""


@dataclass
class DiagnosticStep:
    """Single step in Test Connection diagnostics."""

    step: str
    ok: bool
    detail: str
    fix_hint: str = ""


@dataclass
class ConnectionTestResult:
    """Structured result of POST /cameras/test."""

    ok: bool
    status: CameraStatus
    steps: list[DiagnosticStep] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    advisor_warnings: list[str] = field(default_factory=list)
    plain_rtsp_warning: str = ""


def redact_url(url: str) -> str:
    """Mask embedded username/password in any URL for safe logging and UI display."""
    if not url:
        return ""
    return _CRED_URL_RE.sub(r"\1***:***@", str(url))


def build_authenticated_url(base_url: str, username: str = "", password: str = "") -> str:
    """Inject URL-encoded credentials (@ : / # ? safe) into a stream URL."""
    if not username and not password:
        return base_url
    parsed = urlparse(base_url)
    host_port = parsed.hostname or ""
    if ":" in host_port and not host_port.startswith("["):
        host_port = f"[{host_port}]"
    if parsed.port:
        host_port = f"{host_port}:{parsed.port}"
    u_enc = quote(unquote(username), safe="")
    p_enc = quote(unquote(password), safe="")
    auth = f"{u_enc}:{p_enc}@" if password else f"{u_enc}@"
    return urlunparse(
        (parsed.scheme, f"{auth}{host_port}", parsed.path, parsed.params, parsed.query, parsed.fragment)
    )


def ffmpeg_protocol_whitelist(allow_generic_ffmpeg: bool = False) -> str:
    """Return strict FFmpeg protocol_whitelist string blocking file/concat/pipe/data."""
    base = "rtsp,rtsps,rtp,udp,tcp,http,https,tls"
    if allow_generic_ffmpeg:
        return f"{base},srt,rtmp,hls"
    return base


def _is_loopback_or_link_local(host: str) -> bool:
    low = host.strip().lower().rstrip(".")
    if low in ("localhost", "ip6-localhost", "metadata.google.internal", "metadata"):
        return True
    try:
        ip = ipaddress.ip_address(low)
        return ip.is_loopback or ip.is_link_local or ip.is_unspecified
    except ValueError:
        pass
    try:
        for info in socket.getaddrinfo(low, None):
            ip_str = str(info[4][0]).split("%")[0]
            ip = ipaddress.ip_address(ip_str)
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                return True
    except OSError:
        return False
    return False


def validate_stream_url(
    url: str,
    *,
    allow_generic_ffmpeg: bool = False,
    allow_loopback_or_link_local: bool = False,
) -> tuple[bool, str]:
    """Validate scheme allowlist, control characters, and SSRF loopback/metadata targets."""
    raw = str(url or "").strip()
    if not raw:
        return False, "Stream URL is empty"
    if any(ch in raw for ch in ("\r", "\n", "\x00")):
        return False, "URL contains forbidden control characters"

    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme in FORBIDDEN_SCHEMES:
        return False, f"Forbidden URL scheme: {scheme}://"
    allowed = set(ALLOWED_NETWORK_SCHEMES)
    if allow_generic_ffmpeg:
        allowed.update(GENERIC_FFMPEG_SCHEMES)
    if scheme not in allowed:
        return False, f"Unsupported URL scheme {scheme!r}; allowed: {sorted(allowed)}"

    host = parsed.hostname
    if not host:
        return False, "URL is missing a valid hostname or IP"

    if not allow_loopback_or_link_local and _is_loopback_or_link_local(host):
        return False, f"Blocked loopback or link-local/metadata target host: {host}"

    return True, ""


def is_corrupt_or_flat_frame(frame: np.ndarray | None) -> bool:
    """Detect corrupt, solid gray, or solid green frames from packet loss."""
    if frame is None or frame.size == 0 or frame.ndim < 2:
        return True
    h, w = frame.shape[:2]
    if h < 16 or w < 16:
        return True
    sample = frame[::8, ::8]
    if float(np.std(sample)) < 2.0:
        return True
    if sample.ndim == 3 and sample.shape[2] >= 3:
        b_mean, g_mean, r_mean = (float(sample[:, :, i].mean()) for i in range(3))
        if g_mean > 140.0 and b_mean < 40.0 and r_mean < 40.0 and float(np.std(sample[:, :, 1])) < 5.0:
            return True
    return False


def classify_stream_error(err_text: str) -> tuple[CameraStatus, str]:
    """Map raw capture/RTSP error text to CameraStatus and a plain-language fix hint."""
    low = err_text.lower()
    if "401" in low or "unauthorized" in low or "auth" in low:
        return CameraStatus.AUTH_FAILED, "401 Unauthorized: wrong username or password."
    if "403" in low or "forbidden" in low:
        return CameraStatus.AUTH_FAILED, "403 Forbidden: camera user lacks stream permission."
    if "404" in low or "not found" in low or "stream not found" in low:
        return CameraStatus.BAD_URL, "404 Not Found: wrong RTSP path or channel number."
    if "codec" in low or "unsupported" in low or "decoder" in low:
        return CameraStatus.UNSUPPORTED_CODEC, "Unsupported codec: switch camera stream to H.264."
    if "cert" in low or "tls" in low or "ssl" in low:
        return CameraStatus.DEGRADED, "RTSPS TLS certificate error: check camera CA/cert."
    if "timed out" in low or "timeout" in low or "refused" in low or "unreachable" in low:
        return CameraStatus.OFFLINE, "Connection timed out/refused: check camera IP, port, and firewall."
    return CameraStatus.OFFLINE, "Stream offline or unreachable: check power, cable, and URL."


def assess_stream_quality(
    *,
    fps: float,
    width: int,
    height: int,
    codec: str,
    bitrate_kbps: float = 0.0,
    keyframe_interval_sec: float = 0.0,
) -> list[str]:
    """Return Stream Quality Advisor warnings for ANPR suitability."""
    warnings: list[str] = []
    c_low = codec.lower()
    if "265" in c_low or "hevc" in c_low or "smart" in c_low:
        warnings.append("H.265/smart-codec detected: prefer H.264 CBR to avoid motion blur & decode artifacts.")
    if 0 < fps < 10.0:
        warnings.append(f"Low frame rate ({fps:.1f} fps < 10 fps): fast vehicles may be missed.")
    if 0 < bitrate_kbps < 500.0:
        warnings.append(f"Low bitrate ({bitrate_kbps:.0f} kbps < 500 kbps): increase bitrate for sharp plates.")
    if keyframe_interval_sec > 4.0:
        warnings.append(
            f"Long keyframe interval ({keyframe_interval_sec:.1f}s > 4s): set I-frame interval to 1-2s."
        )
    if 0 < width < 640 or 0 < height < 480:
        warnings.append(f"Low resolution ({width}x{height}): plates should be at least 120 px wide.")
    return warnings


def _default_port_for_scheme(scheme: str) -> int:
    return {"rtsps": 322, "https": 443, "http": 80}.get(scheme, 554)


def test_camera_connection(spec: CameraSourceSpec, *, max_duration_sec: float = 6.0) -> ConnectionTestResult:
    """Run step-by-step connection diagnostics with bounded duration and redacted output."""
    steps: list[DiagnosticStep] = []
    plain_warn = ""

    if spec.source_type in ("usb", "file"):
        if spec.source_type == "file":
            p = Path(spec.main_url)
            if not p.is_file():
                steps.append(
                    DiagnosticStep("file_exists", False, f"File not found: {p}", "Check video file path.")
                )
                return ConnectionTestResult(ok=False, status=CameraStatus.BAD_URL, steps=steps)
            steps.append(DiagnosticStep("file_exists", True, f"Video file readable: {p.name}"))
        is_usb_idx = spec.source_type == "usb" and spec.main_url.isdigit()
        src: int | str = int(spec.main_url) if is_usb_idx else spec.main_url
        t0 = time.monotonic()
        cap = cv2.VideoCapture(src)
        if not cap.isOpened():
            steps.append(
                DiagnosticStep("open_capture", False, "Failed to open local source", "Check device permissions.")
            )
            return ConnectionTestResult(ok=False, status=CameraStatus.OFFLINE, steps=steps)
        ok, frame = cap.read()
        latency_ms = (time.monotonic() - t0) * 1000.0
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        cap.release()
        if not ok or frame is None:
            steps.append(DiagnosticStep("first_frame", False, "No frame decoded", "Check camera or file codec."))
            return ConnectionTestResult(ok=False, status=CameraStatus.DEGRADED, steps=steps)
        h, w = frame.shape[:2]
        steps.append(DiagnosticStep("first_frame", True, f"Decoded {w}x{h} in {latency_ms:.0f} ms"))
        advisor = assess_stream_quality(fps=fps or 15.0, width=w, height=h, codec="h264")
        metrics = {
            "width": w,
            "height": h,
            "fps": round(fps, 2),
            "codec": "auto",
            "latency_ms": round(latency_ms, 1),
        }
        return ConnectionTestResult(
            ok=True, status=CameraStatus.ONLINE, steps=steps, metrics=metrics, advisor_warnings=advisor
        )

    ok_url, reason = validate_stream_url(
        spec.main_url,
        allow_generic_ffmpeg=spec.allow_generic_ffmpeg,
        allow_loopback_or_link_local=spec.allow_private_ranges,
    )
    if not ok_url:
        steps.append(DiagnosticStep("url_validation", False, reason, "Use an allowed rtsp/rtsps/http/https URL."))
        return ConnectionTestResult(ok=False, status=CameraStatus.BAD_URL, steps=steps)
    steps.append(DiagnosticStep("url_validation", True, f"Validated {redact_url(spec.main_url)}"))

    parsed = urlparse(spec.main_url)
    host = parsed.hostname or ""
    port = parsed.port or _default_port_for_scheme(parsed.scheme)
    if parsed.scheme == "rtsp" and (spec.password or parsed.password):
        plain_warn = "Plain RTSP sends credentials/video unencrypted; prefer rtsps:// on shared networks."

    try:
        socket.getaddrinfo(host, port)
        steps.append(DiagnosticStep("reachable", True, f"Resolved {host}"))
    except OSError as exc:
        steps.append(DiagnosticStep("reachable", False, f"DNS/host error: {exc}", "Check camera IP/hostname."))
        return ConnectionTestResult(
            ok=False, status=CameraStatus.OFFLINE, steps=steps, plain_rtsp_warning=plain_warn
        )

    t_conn = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=min(spec.connect_timeout_sec, max_duration_sec)):
            steps.append(DiagnosticStep("port_open", True, f"TCP {host}:{port} reachable"))
    except OSError as exc:
        steps.append(
            DiagnosticStep("port_open", False, f"TCP {host}:{port} unreachable: {exc}", "Timeout: check firewall.")
        )
        return ConnectionTestResult(
            ok=False, status=CameraStatus.OFFLINE, steps=steps, plain_rtsp_warning=plain_warn
        )

    auth_url = build_authenticated_url(spec.main_url, spec.username, spec.password)
    if parsed.scheme in ("rtsp", "rtsps"):
        try:
            with socket.create_connection((host, port), timeout=min(spec.connect_timeout_sec, 3.0)) as sock:
                req = f"DESCRIBE {spec.main_url} RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: ANPR-Test/1.0\r\n\r\n"
                sock.sendall(req.encode("ascii", errors="ignore"))
                resp = sock.recv(1024).decode("utf-8", errors="replace")
            first_line = resp.splitlines()[0] if resp else "no response"
            if "404" in first_line:
                steps.append(DiagnosticStep("rtsp_describe", False, first_line, "404: wrong RTSP path/channel."))
                return ConnectionTestResult(
                    ok=False, status=CameraStatus.BAD_URL, steps=steps, plain_rtsp_warning=plain_warn
                )
            if "401" in first_line and not (spec.username or parsed.username):
                steps.append(DiagnosticStep("authentication", False, first_line, "401: credentials required."))
                return ConnectionTestResult(
                    ok=False, status=CameraStatus.AUTH_FAILED, steps=steps, plain_rtsp_warning=plain_warn
                )
            steps.append(DiagnosticStep("rtsp_describe", True, first_line))
        except OSError as exc:
            steps.append(DiagnosticStep("rtsp_describe", False, str(exc), "RTSP handshake failed."))
            return ConnectionTestResult(
                ok=False, status=CameraStatus.OFFLINE, steps=steps, plain_rtsp_warning=plain_warn
            )

    cap = cv2.VideoCapture(auth_url)
    if not cap.isOpened():
        steps.append(
            DiagnosticStep("first_frame", False, "Capture failed to open", "Check 401 auth or 404 stream path.")
        )
        return ConnectionTestResult(
            ok=False, status=CameraStatus.OFFLINE, steps=steps, plain_rtsp_warning=plain_warn
        )
    ok, frame = cap.read()
    latency_ms = (time.monotonic() - t_conn) * 1000.0
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    cap.release()
    if not ok or frame is None:
        steps.append(
            DiagnosticStep("first_frame", False, "Timed out waiting for first frame", "Switch camera to H.264.")
        )
        return ConnectionTestResult(
            ok=False, status=CameraStatus.DEGRADED, steps=steps, plain_rtsp_warning=plain_warn
        )

    h, w = frame.shape[:2]
    steps.append(DiagnosticStep("first_frame", True, f"Decoded {w}x{h} ({latency_ms:.0f} ms)"))
    advisor = assess_stream_quality(fps=fps or 15.0, width=w, height=h, codec=spec.expected_codec)
    metrics = {
        "width": w,
        "height": h,
        "fps": round(fps, 2),
        "codec": spec.expected_codec,
        "latency_ms": round(latency_ms, 1),
    }
    return ConnectionTestResult(
        ok=True,
        status=CameraStatus.ONLINE,
        steps=steps,
        metrics=metrics,
        advisor_warnings=advisor,
        plain_rtsp_warning=plain_warn,
    )
