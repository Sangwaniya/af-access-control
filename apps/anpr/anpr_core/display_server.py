"""Non-blocking event bus, local REST/SSE API, and read-only display server."""

from __future__ import annotations

import json
import logging
import queue
import socket
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np
import yaml

from anpr_core.config import AnprConfig

LOGGER = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@dataclass(frozen=True)
class BusMessage:
    """Sequenced SSE message stored in the bounded replay buffer."""

    seq_id: int
    event_type: str
    data: dict[str, Any]


class LiveFrameHub:
    """
    Non-blocking latest-frame slot for 24/7 MJPEG live streaming.
    Old unencoded frames are dropped immediately; JPEG encoding is cached per frame seq.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._latest_bgr: np.ndarray | None = None
        self._latest_ts = 0.0
        self._overlays: tuple[Any, ...] = ()
        self._fps = 0.0
        self._latency_ms = 0.0
        self._status_label = ""
        self._cached_seq = -1
        self._cached_jpeg: bytes | None = None
        self._placeholder_jpeg = self._build_placeholder_jpeg("CAMERA RECONNECTING / STANDBY")

    @staticmethod
    def _build_placeholder_jpeg(message: str) -> bytes:
        canvas = np.full((540, 960, 3), 18, dtype=np.uint8)
        cv2.rectangle(canvas, (20, 20), (940, 520), (45, 55, 75), 2)
        (tw, _th), _ = cv2.getTextSize(message, cv2.FONT_HERSHEY_SIMPLEX, 1.0, 2)
        cv2.putText(
            canvas,
            message,
            (max(30, (960 - tw) // 2), 275),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (180, 195, 220),
            2,
            cv2.LINE_AA,
        )
        ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        return buf.tobytes() if ok else b""

    def publish_frame(
        self,
        frame_bgr: np.ndarray,
        overlays: Sequence[Any] = (),
        fps: float = 0.0,
        latency_ms: float = 0.0,
        status_label: str = "",
    ) -> int:
        """Overwrite the latest frame slot without blocking."""
        with self._lock:
            self._seq += 1
            self._latest_bgr = frame_bgr
            self._latest_ts = time.monotonic()
            self._overlays = tuple(overlays)
            self._fps = fps
            self._latency_ms = latency_ms
            self._status_label = status_label
            return self._seq

    def clear(self) -> None:
        """Clear latest frame so viewers immediately see placeholder."""
        with self._lock:
            self._latest_bgr = None
            self._latest_ts = 0.0
            self._cached_seq = -1
            self._cached_jpeg = None

    def encode_latest_jpeg(
        self,
        quality: int = 75,
        overlay: bool = True,
        stale_after_sec: float = 3.0,
    ) -> tuple[int, bytes]:
        """Return (seq, jpeg_bytes), returning placeholder if camera is disconnected/stale."""
        with self._lock:
            if self._latest_bgr is None or (time.monotonic() - self._latest_ts) > stale_after_sec:
                return 0, self._placeholder_jpeg
            if self._cached_seq == self._seq and self._cached_jpeg is not None:
                return self._cached_seq, self._cached_jpeg
            frame = self._latest_bgr.copy() if overlay and self._overlays else self._latest_bgr
            seq = self._seq
            overlays = self._overlays
            fps = self._fps
            latency_ms = self._latency_ms
            status_label = self._status_label

        if overlay:
            if frame is self._latest_bgr:
                frame = frame.copy()
            for box in overlays:
                x1, y1, x2, y2 = box.bbox
                color = (36, 220, 64) if getattr(box, "valid_format", False) else (0, 190, 255)
                cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
                label = f"T{box.track_id} {box.label} {box.confidence * 100:.0f}%"
                (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
                ty = max(th + 8, y1 - 6)
                cv2.rectangle(frame, (x1, ty - th - 6), (x1 + tw + 8, ty + 4), (0, 0, 0), cv2.FILLED)
                cv2.putText(frame, label, (x1 + 4, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2, cv2.LINE_AA)
            prefix = f"{status_label} | " if status_label else "LIVE | "
            hud = f"{prefix}FPS: {fps:.1f} | Lat: {latency_ms:.0f}ms"
            cv2.rectangle(frame, (8, 8), (8 + len(hud) * 10 + 16, 34), (0, 0, 0), cv2.FILLED)
            cv2.putText(frame, hud, (14, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2, cv2.LINE_AA)

        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
        jpeg_bytes = buf.tobytes() if ok else self._placeholder_jpeg
        with self._lock:
            if seq == self._seq:
                self._cached_seq = seq
                self._cached_jpeg = jpeg_bytes
        return seq, jpeg_bytes


class DisplayEventBus:
    """
    Lock-protected bounded event bus with non-blocking subscriber queues.
    If any display/SSE client is slow or disconnected, events are dropped from that
    subscriber queue rather than blocking the ANPR engine.
    """

    def __init__(self, buffer_size: int = 200) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._history: deque[BusMessage] = deque(maxlen=max(10, buffer_size))
        self._subscribers: dict[int, queue.Queue[BusMessage]] = {}
        self._next_sub_id = 1

    def publish(self, event_type: str, data: dict[str, Any]) -> int:
        """Publish an event without ever blocking."""
        with self._lock:
            self._seq += 1
            msg = BusMessage(seq_id=self._seq, event_type=event_type, data=dict(data))
            if event_type == "vehicle":
                self._history.append(msg)
            subs = list(self._subscribers.values())

        for q in subs:
            try:
                q.put_nowait(msg)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(msg)
                except (queue.Empty, queue.Full):
                    pass
        return msg.seq_id

    def subscribe(self, last_event_id: int | None = None) -> tuple[int, queue.Queue[BusMessage], list[BusMessage]]:
        """Register a subscriber and return missed buffered messages since last_event_id."""
        q: queue.Queue[BusMessage] = queue.Queue(maxsize=64)
        with self._lock:
            sub_id = self._next_sub_id
            self._next_sub_id += 1
            self._subscribers[sub_id] = q
            replay = [m for m in self._history if last_event_id is None or m.seq_id > last_event_id]
        return sub_id, q, replay

    def unsubscribe(self, sub_id: int) -> None:
        """Remove a subscriber queue."""
        with self._lock:
            self._subscribers.pop(sub_id, None)

    def recent_events(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return up to `limit` most recent buffered vehicle events."""
        with self._lock:
            return [m.data for m in list(self._history)[-max(1, limit) :]]


def get_lan_ip() -> str:
    """Best-effort local LAN IPv4 address for phone/remote display URLs."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            return str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"


def load_branding_payload(cfg: AnprConfig) -> dict[str, Any]:
    """Load branding.yaml, assets.lock.json, and theme/tokens.json for UI rendering."""
    raw: dict[str, Any] = {}
    bpath = cfg.display.branding_file
    if bpath.is_file():
        loaded = yaml.safe_load(bpath.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded

    lock_assets: dict[str, Any] = {}
    lock_path = cfg.branding.assets_lock_file
    if lock_path.is_file():
        try:
            lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
            if isinstance(lock_data, dict) and isinstance(lock_data.get("assets"), dict):
                lock_assets = lock_data["assets"]
        except (OSError, json.JSONDecodeError):
            pass

    tokens_data: dict[str, Any] = {}
    tokens_path = cfg.branding.tokens_file
    if tokens_path.is_file():
        try:
            loaded_tokens = json.loads(tokens_path.read_text(encoding="utf-8"))
            if isinstance(loaded_tokens, dict):
                tokens_data = loaded_tokens
        except (OSError, json.JSONDecodeError):
            pass

    logos_cfg = raw.get("logos", {}) if isinstance(raw.get("logos"), dict) else {}
    resolved_logos: dict[str, str | None] = {}
    resolved_assets: dict[str, dict[str, Any]] = {}
    has_dev_assets = False
    branding_root = Path("branding").resolve()

    for key in ("iaf_crest", "iaf_roundel", "iaf_ensign", "iaf_wordmark", "station_crest"):
        rel = str(logos_cfg.get(key, "") or "").strip()
        p = Path(rel) if rel else None
        lock_entry = lock_assets.get(key, {}) if isinstance(lock_assets.get(key), dict) else {}
        is_official = bool(lock_entry.get("official", False))
        contains_motto = bool(lock_entry.get("contains_motto", False))
        url: str | None = None
        if p is not None and p.is_file():
            rp = p.resolve()
            if branding_root in rp.parents:
                url = "/branding/" + rp.relative_to(branding_root).as_posix()
            else:
                url = f"/branding/{p.name}"
            if not is_official:
                has_dev_assets = True
        resolved_logos[key] = url
        resolved_assets[key] = {
            "url": url,
            "official": is_official,
            "contains_motto": contains_motto,
            "missing": url is None,
            "min_height_px": cfg.branding.crest_min_height_px,
        }

    bg_rel = str(raw.get("idle_background_image", "") or "").strip()
    bg_p = Path(bg_rel) if bg_rel else None
    bg_url: str | None = None
    if bg_p is not None and bg_p.is_file():
        rbg = bg_p.resolve()
        bg_url = (
            "/branding/" + rbg.relative_to(branding_root).as_posix()
            if branding_root in rbg.parents
            else f"/branding/{bg_p.name}"
        )

    return {
        "theme": cfg.display.theme,
        "motion": cfg.display.motion,
        "ui_motion": cfg.ui.motion,
        "max_3d_fps": cfg.ui.max_3d_fps,
        "max_dpr": cfg.ui.max_dpr,
        "fps_downgrade_threshold": cfg.ui.fps_downgrade_threshold,
        "idle_animation": cfg.display.idle_animation,
        "bilingual_hi": cfg.display.bilingual_hi,
        "station_name": str(raw.get("station_name", "AIR FORCE STATION SULUR")),
        "unit_name": str(raw.get("unit_name", "AFS SULUR")),
        "gate_name": str(raw.get("gate_name", "MAIN GATE")),
        "motto_enabled": bool(raw.get("motto_enabled", True)),
        "motto_text": str(raw.get("motto_text", "नभः स्पृशं दीप्तम्")),
        "banner_text": str(raw.get("banner_text", "")),
        "crest_min_height_px": cfg.branding.crest_min_height_px,
        "has_dev_assets": has_dev_assets,
        "logos": resolved_logos,
        "assets": resolved_assets,
        "tokens": tokens_data,
        "idle_background_url": bg_url,
        "image_credits": list(raw.get("image_credits", [])) if isinstance(raw.get("image_credits"), list) else [],
    }


def format_display_event(raw_payload: dict[str, Any], cfg: AnprConfig, is_remote: bool = False) -> dict[str, Any]:
    """Apply list status (allowed/blocked/unknown) and display policy to an emitted event."""
    out = dict(raw_payload)
    plate = str(out.get("plate", "") or "")
    upper_plate = plate.upper()

    if upper_plate in {p.upper() for p in cfg.display.blocked_plates}:
        out["list_status"] = "blocked"
        out["label"] = "BLOCKED"
    elif upper_plate in {p.upper() for p in cfg.display.allowed_plates}:
        out["list_status"] = "allowed"
        out["label"] = "ALLOWED"
    elif out.get("low_confidence"):
        out["list_status"] = "unknown"
        out["label"] = "LOW CONFIDENCE"
    else:
        out["list_status"] = "unknown"
        out["label"] = "UNKNOWN / VISITOR"

    if cfg.vehicle_lookup.enabled and upper_plate and "vehicle_info" not in out:
        from anpr_core.vehicle_lookup import apply_vehicle_info_to_event, submit_anpr_event

        v_info, _ = submit_anpr_event(
            upper_plate,
            cfg.vehicle_lookup,
            gate_id=str(out.get("gate_id") or cfg.vehicle_lookup.gate_id),
            camera_id=str(out.get("camera_id") or cfg.camera.camera_id),
            direction=str(out.get("direction") or cfg.camera.direction),
            lane_type=str(out.get("lane_type") or cfg.camera.lane_type),
            ocr_confidence=float(out.get("confidence", 1.0) or 1.0),
        )
        if v_info is not None:
            apply_vehicle_info_to_event(out, v_info)
    elif isinstance(out.get("vehicle_info"), dict):
        from anpr_core.vehicle_lookup import apply_vehicle_info_to_event

        apply_vehicle_info_to_event(out, dict(out["vehicle_info"]))

    out["display_plate"] = str(out.get("display_plate") or plate or "---")
    out["hold_sec"] = cfg.display.event_hold_sec
    out["queue_policy"] = cfg.display.queue_policy
    out["beep_on_blocked"] = cfg.display.beep_on_blocked
    out["direction"] = str(out.get("direction") or cfg.camera.direction or "ENTRY")
    out["lane"] = str(out.get("lane") or out.get("camera_id") or cfg.camera.camera_id)

    if str(out.get("plate_type", "")).upper() == "DEFENCE":
        policy = cfg.display.defence_policy
        if is_remote and not cfg.display.remote_allow_defence:
            policy = "hide"
        if policy == "hide":
            out["hidden"] = True
        elif policy == "mask":
            out["plate"] = "DEFENCE VEHICLE"
            out["display_plate"] = "DEFENCE VEHICLE"
            out["crop_path"] = None
            out["snapshot_path"] = None

    crop_p = out.get("crop_path")
    if isinstance(crop_p, str) and crop_p:
        p = Path(crop_p)
        out["crop_url"] = f"/api/v1/artifacts/crops/{p.parent.name}/{p.name}"
    snap_p = out.get("snapshot_path")
    if isinstance(snap_p, str) and snap_p:
        p = Path(snap_p)
        out["snapshot_url"] = f"/api/v1/artifacts/snapshots/{p.parent.name}/{p.name}"
    return out


class DisplayWebServer:
    """Threaded HTTP server serving the offline display UI, REST endpoints, and SSE stream."""

    def __init__(
        self,
        config: AnprConfig,
        bus: DisplayEventBus,
        health_fn: Callable[[], dict[str, Any]],
        host: str | None = None,
        port: int | None = None,
        frame_hub: LiveFrameHub | None = None,
        extra_frame_hubs: dict[str, LiveFrameHub] | None = None,
        live_cameras_fn: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self._cfg = config
        self._bus = bus
        self._health_fn = health_fn
        self._frame_hub = frame_hub or LiveFrameHub()
        self._extra_frame_hubs: dict[str, LiveFrameHub] = dict(extra_frame_hubs or {})
        self._live_cameras_fn = live_cameras_fn
        self._camera_router: Any = None
        self._camera_manager: Any = None
        self._init_camera_management(config)
        bind_host = host or (
            "0.0.0.0"
            if config.display.remote_enabled and config.display.host == "127.0.0.1"
            else config.display.host
        )
        bind_port = config.display.port if port is None else port
        self._server = self._build_server(bind_host, bind_port)
        self._thread = threading.Thread(target=self._server.serve_forever, name="display-http", daemon=True)

    @property
    def frame_hub(self) -> LiveFrameHub:
        """Return the live MJPEG frame hub."""
        return self._frame_hub

    def _init_camera_management(self, config: AnprConfig) -> None:
        from anpr_core.camera_api import CameraApiRouter
        from anpr_core.camera_manager import CameraManager
        from anpr_core.camera_store import CameraStore, SecretStore
        from anpr_core.onvif import onvif_discover_for_api

        db_path = config.resolved_sqlite_path()
        key_dir = db_path.parent.parent / "keys"
        secrets = SecretStore(key_dir / ".camera.key", key_dir / "camera_secrets.json")
        store = CameraStore(db_path, secrets)
        store.migrate_legacy_camera(config)
        mgr = CameraManager(store)
        self._camera_manager = mgr

        def _on_change(action: str, cam_id: str) -> None:
            if action == "delete":
                mgr.remove_camera(cam_id)
            elif cam_id == "*":
                mgr.sync_all()
            else:
                mgr.reload_camera(cam_id)

        self._camera_router = CameraApiRouter(
            store,
            on_change=_on_change,
            status_provider=mgr.status_for,
            discover_fn=onvif_discover_for_api,
        )

    def update_config(self, new_config: AnprConfig) -> None:
        """Hot-update display configuration (e.g. allowlist/blocklist edits)."""
        self._cfg = new_config

    @property
    def port(self) -> int:
        """Bound HTTP port."""
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        """Local URL for the display page."""
        host_raw = self._server.server_address[0]
        host = host_raw.decode() if isinstance(host_raw, bytes) else str(host_raw)
        show_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
        return f"http://{show_host}:{self.port}/display"

    @property
    def lan_url(self) -> str | None:
        """LAN URL with token (if remote_enabled) for phone/tablet browsers."""
        if not self._cfg.display.remote_enabled:
            return None
        ip = get_lan_ip()
        tok = self._cfg.display.remote_token.get_secret_value() if self._cfg.display.remote_token else ""
        suffix = f"?token={tok}" if tok else ""
        return f"http://{ip}:{self.port}/display{suffix}"

    def start(self) -> None:
        """Start the display HTTP server thread."""
        self._thread.start()

    def stop(self) -> None:
        """Shutdown the display HTTP server."""
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

    def _build_server(self, host: str, port: int) -> ThreadingHTTPServer:
        srv_ref = self
        bus = self._bus
        health_fn = self._health_fn
        frame_hub = self._frame_hub

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _check_auth(self, query: dict[str, list[str]]) -> bool:
                cfg = srv_ref._cfg
                if not cfg.display.remote_enabled or cfg.display.remote_token is None:
                    return True
                client_ip = self.client_address[0]
                if client_ip in ("127.0.0.1", "::1"):
                    return True
                expected = cfg.display.remote_token.get_secret_value()
                auth_hdr = self.headers.get("Authorization", "")
                if auth_hdr == f"Bearer {expected}":
                    return True
                tok_q = query.get("token", [""])[0]
                return tok_q == expected

            def _send_bytes(self, code: int, content_type: str, body: bytes) -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-ANPR-Role, X-ANPR-User")
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self) -> None:  # noqa: N802
                self._send_bytes(HTTPStatus.NO_CONTENT, "text/plain", b"")

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                if not self._check_auth(query):
                    self._send_bytes(HTTPStatus.UNAUTHORIZED, "application/json", b'{"error":"unauthorized"}')
                    return

                path = parsed.path
                cfg = srv_ref._cfg
                is_remote = self.client_address[0] not in ("127.0.0.1", "::1")

                if path in ("/", "/display"):
                    html = (STATIC_DIR / "display.html").read_bytes()
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html)
                    return

                if path in ("/app", "/dashboard"):
                    app_html = (STATIC_DIR / "app.html").read_bytes()
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", app_html)
                    return

                if path == "/ui" or path == "/ui/":
                    ui_index = (STATIC_DIR / "ui" / "index.html").read_bytes()
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", ui_index)
                    return

                if path.startswith("/ui/assets/"):
                    fname = Path(path).name
                    u_base = (STATIC_DIR / "ui" / "assets").resolve()
                    u_target = (u_base / fname).resolve()
                    if u_base in u_target.parents and u_target.is_file():
                        ext = u_target.suffix.lower()
                        ctype = (
                            "application/javascript; charset=utf-8" if ext == ".js" else "text/css; charset=utf-8"
                        )
                        self._send_bytes(HTTPStatus.OK, ctype, u_target.read_bytes())
                        return

                if path == "/api/v1/cameras/live":
                    if srv_ref._live_cameras_fn is not None:
                        cams = srv_ref._live_cameras_fn()
                    else:
                        cams = [
                            {
                                "camera_id": cam.camera_id,
                                "label": cam.label or cam.camera_id,
                                "gate_id": cam.gate_id or cfg.vehicle_lookup.gate_id,
                                "direction": cam.direction,
                                "lane_type": cam.lane_type,
                                "stream_url": (
                                    f"/cameras/{cam.camera_id}/preview.mjpg"
                                    if cam.camera_id in srv_ref._extra_frame_hubs
                                    else "/api/v1/video/stream"
                                ),
                                "snapshot_url": (
                                    f"/cameras/{cam.camera_id}/snapshot"
                                    if cam.camera_id in srv_ref._extra_frame_hubs
                                    else "/api/v1/video/snapshot.jpg"
                                ),
                            }
                            for cam in cfg.resolved_cameras()
                        ]
                    self._send_bytes(HTTPStatus.OK, "application/json", json.dumps({"cameras": cams}).encode())
                    return

                if path == "/cameras-ui":
                    cam_html = (STATIC_DIR / "cameras.html").read_bytes()
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", cam_html)
                    return

                if path.startswith("/cameras/") and path.endswith("/snapshot"):
                    cid = path.strip("/").split("/")[1]
                    hub = srv_ref._extra_frame_hubs.get(cid)
                    overlay = hub is not None and cfg.display.stream_overlay
                    if hub is None:
                        w = srv_ref._camera_manager.get_worker(cid) if srv_ref._camera_manager else None
                        hub = w.frame_hub if w is not None else frame_hub
                    _seq, jpg = hub.encode_latest_jpeg(
                        quality=cfg.display.stream_jpeg_quality,
                        overlay=overlay,
                    )
                    self._send_bytes(HTTPStatus.OK, "image/jpeg", jpg)
                    return

                if path.startswith("/cameras/") and path.endswith("/preview.mjpg"):
                    cid = path.strip("/").split("/")[1]
                    hub = srv_ref._extra_frame_hubs.get(cid)
                    overlay = hub is not None and cfg.display.stream_overlay
                    if hub is None:
                        w = srv_ref._camera_manager.get_worker(cid) if srv_ref._camera_manager else None
                        hub = w.frame_hub if w is not None else frame_hub
                    interval = 1.0 / max(1.0, cfg.display.stream_fps)
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        while True:
                            t0 = time.monotonic()
                            is_live_hub = hub in srv_ref._extra_frame_hubs.values()
                            q_val = cfg.display.stream_jpeg_quality if is_live_hub else 70
                            _seq, jpg = hub.encode_latest_jpeg(quality=q_val, overlay=overlay)
                            part = (
                                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                + str(len(jpg)).encode()
                                + b"\r\n\r\n"
                                + jpg
                                + b"\r\n"
                            )
                            self.wfile.write(part)
                            self.wfile.flush()
                            sleep_s = interval - (time.monotonic() - t0)
                            if sleep_s > 0.002:
                                time.sleep(sleep_s)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    return

                if path == "/cameras" or path.startswith("/cameras/"):
                    hdrs = {k: v for k, v in self.headers.items()}
                    code, body = srv_ref._camera_router.handle("GET", path, None, hdrs)
                    self._send_bytes(HTTPStatus(code), "application/json", json.dumps(body).encode())
                    return

                if path == "/boot":
                    boot_bytes = (STATIC_DIR / "boot.html").read_bytes()
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", boot_bytes)
                    return

                if path == "/wizard":
                    wiz_bytes = (STATIC_DIR / "wizard.html").read_bytes()
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", wiz_bytes)
                    return

                if path == "/api/v1/wizard":
                    from dataclasses import asdict

                    from anpr_core.platform import get_platform_backend

                    be = get_platform_backend()
                    p = be.paths()
                    wiz_payload = {
                        "platform": be.name,
                        "paths": {
                            "config_dir": str(p.config_dir),
                            "data_dir": str(p.data_dir),
                            "log_dir": str(p.log_dir),
                            "auth_file": str(p.auth_file),
                        },
                        "cameras": [asdict(c) for c in be.list_cameras()],
                        "displays": [asdict(d) for d in be.list_displays()],
                    }
                    self._send_bytes(HTTPStatus.OK, "application/json", json.dumps(wiz_payload).encode())
                    return

                if path in ("/static/favicon.svg", "/favicon.ico"):
                    self._send_bytes(HTTPStatus.OK, "image/svg+xml", (STATIC_DIR / "favicon.svg").read_bytes())
                    return

                if path == "/static/display.css":
                    css_bytes = (STATIC_DIR / "display.css").read_bytes()
                    self._send_bytes(HTTPStatus.OK, "text/css; charset=utf-8", css_bytes)
                    return

                if path == "/static/themes.css":
                    self._send_bytes(
                        HTTPStatus.OK,
                        "text/css; charset=utf-8",
                        (STATIC_DIR / "themes.css").read_bytes(),
                    )
                    return

                if path == "/static/scene3d.js":
                    self._send_bytes(
                        HTTPStatus.OK,
                        "application/javascript; charset=utf-8",
                        (STATIC_DIR / "scene3d.js").read_bytes(),
                    )
                    return

                if path == "/static/vendor/three.min.js":
                    self._send_bytes(
                        HTTPStatus.OK,
                        "application/javascript; charset=utf-8",
                        (STATIC_DIR / "vendor" / "three.min.js").read_bytes(),
                    )
                    return

                if path == "/static/strings.json":
                    self._send_bytes(
                        HTTPStatus.OK,
                        "application/json; charset=utf-8",
                        (STATIC_DIR / "strings.json").read_bytes(),
                    )
                    return

                if path.startswith("/static/fonts/"):
                    fname = Path(path).name
                    f_target = (STATIC_DIR / "fonts" / fname).resolve()
                    f_base = (STATIC_DIR / "fonts").resolve()
                    if f_base in f_target.parents and f_target.is_file():
                        self._send_bytes(HTTPStatus.OK, "font/ttf", f_target.read_bytes())
                        return
                    err_bytes = (STATIC_DIR / "error.html").read_bytes()
                    self._send_bytes(HTTPStatus.NOT_FOUND, "text/html; charset=utf-8", err_bytes)
                    return

                if path.startswith("/branding/"):
                    rel_sub = path[len("/branding/") :].lstrip("/")
                    b_base = Path("branding").resolve()
                    b_target = (b_base / rel_sub).resolve()
                    if rel_sub and b_base in b_target.parents and b_target.is_file():
                        ext = b_target.suffix.lower()
                        ctype = (
                            "image/svg+xml"
                            if ext == ".svg"
                            else ("image/webp" if ext == ".webp" else "image/png")
                        )
                        self._send_bytes(HTTPStatus.OK, ctype, b_target.read_bytes())
                        return
                    err_bytes = (STATIC_DIR / "error.html").read_bytes()
                    self._send_bytes(HTTPStatus.NOT_FOUND, "text/html; charset=utf-8", err_bytes)
                    return

                if path == "/api/v1/branding":
                    b_payload = json.dumps(load_branding_payload(cfg), separators=(",", ":")).encode()
                    self._send_bytes(HTTPStatus.OK, "application/json", b_payload)
                    return

                if path == "/api/v1/vehicle-lookup":
                    from anpr_core.vehicle_lookup import lookup_vehicle, summarize_vehicle_record

                    plate_q = query.get("plate", [""])[0].strip().upper()
                    if not plate_q:
                        self._send_bytes(HTTPStatus.BAD_REQUEST, "application/json", b'{"error":"plate required"}')
                        return
                    raw_v = lookup_vehicle(plate_q, cfg.vehicle_lookup)
                    if raw_v is None:
                        res_v: dict[str, Any] = {"plate": plate_q, "found": False, "api_unavailable": True}
                    else:
                        res_v = {"plate": plate_q, **summarize_vehicle_record(raw_v)}
                    self._send_bytes(HTTPStatus.OK, "application/json", json.dumps(res_v).encode())
                    return

                if path == "/static/display.js":
                    self._send_bytes(
                        HTTPStatus.OK,
                        "application/javascript; charset=utf-8",
                        (STATIC_DIR / "display.js").read_bytes(),
                    )
                    return

                if path in ("/api/v1/health", "/health"):
                    payload = json.dumps(health_fn(), separators=(",", ":")).encode("utf-8")
                    self._send_bytes(HTTPStatus.OK, "application/json", payload)
                    return

                if path == "/api/v1/events":
                    limit = int(query.get("limit", ["10"])[0])
                    events = [
                        format_display_event(ev, cfg, is_remote=is_remote)
                        for ev in bus.recent_events(limit)
                    ]
                    body_json = json.dumps({"events": events}).encode()
                    self._send_bytes(HTTPStatus.OK, "application/json", body_json)
                    return

                if path.startswith("/api/v1/artifacts/"):
                    parts = path[len("/api/v1/artifacts/") :].split("/")
                    if len(parts) == 3 and parts[0] in ("crops", "snapshots"):
                        base = (cfg.storage.output_dir / parts[0]).resolve()
                        target = (base / parts[1] / parts[2]).resolve()
                        if base in target.parents and target.is_file():
                            self._send_bytes(HTTPStatus.OK, "image/jpeg", target.read_bytes())
                            return
                    err_bytes = (STATIC_DIR / "error.html").read_bytes()
                    self._send_bytes(HTTPStatus.NOT_FOUND, "text/html; charset=utf-8", err_bytes)
                    return

                if path == "/api/v1/video/snapshot.jpg":
                    _seq, jpg = frame_hub.encode_latest_jpeg(
                        quality=cfg.display.stream_jpeg_quality,
                        overlay=cfg.display.stream_overlay,
                    )
                    self._send_bytes(HTTPStatus.OK, "image/jpeg", jpg)
                    return

                if path == "/api/v1/video/stream":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                    self.send_header("Connection", "close")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    interval = 1.0 / max(1.0, cfg.display.stream_fps)
                    try:
                        while True:
                            t0 = time.monotonic()
                            _seq, jpg = frame_hub.encode_latest_jpeg(
                                quality=cfg.display.stream_jpeg_quality,
                                overlay=cfg.display.stream_overlay,
                            )
                            part = (
                                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                + str(len(jpg)).encode()
                                + b"\r\n\r\n"
                                + jpg
                                + b"\r\n"
                            )
                            self.wfile.write(part)
                            self.wfile.flush()
                            sleep_s = interval - (time.monotonic() - t0)
                            if sleep_s > 0.002:
                                time.sleep(sleep_s)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    return

                if path == "/api/v1/events/stream":
                    last_id_raw = self.headers.get("Last-Event-ID") or query.get("lastEventId", [""])[0]
                    last_id = int(last_id_raw) if last_id_raw.isdigit() else None
                    live_only = query.get("live", [""])[0] == "1" and last_id is None
                    sub_id, sub_q, replay = bus.subscribe(last_id)
                    if live_only:
                        replay = []
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    try:
                        init_health = json.dumps(health_fn(), separators=(",", ":"))
                        self.wfile.write(f"event: health\ndata: {init_health}\n\n".encode())
                        for msg in replay:
                            ev_data = (
                                format_display_event(msg.data, cfg, is_remote=is_remote)
                                if msg.event_type == "vehicle"
                                else msg.data
                            )
                            chunk = f"id: {msg.seq_id}\nevent: {msg.event_type}\ndata: {json.dumps(ev_data)}\n\n"
                            self.wfile.write(chunk.encode("utf-8"))
                        self.wfile.flush()

                        while True:
                            try:
                                msg = sub_q.get(timeout=5.0)
                                ev_data = (
                                    format_display_event(msg.data, cfg, is_remote=is_remote)
                                    if msg.event_type == "vehicle"
                                    else msg.data
                                )
                                payload_str = json.dumps(ev_data)
                                chunk = f"id: {msg.seq_id}\nevent: {msg.event_type}\ndata: {payload_str}\n\n"
                                self.wfile.write(chunk.encode())
                                self.wfile.flush()
                            except queue.Empty:
                                h_json = json.dumps(health_fn(), separators=(",", ":"))
                                self.wfile.write(f"event: health\ndata: {h_json}\n\n".encode())
                                self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        bus.unsubscribe(sub_id)
                    return

                err_bytes = (STATIC_DIR / "error.html").read_bytes()
                self._send_bytes(HTTPStatus.NOT_FOUND, "text/html; charset=utf-8", err_bytes)

            def _handle_camera_write(self, method: str) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                if not (path == "/cameras" or path.startswith("/cameras/")):
                    self._send_bytes(HTTPStatus.NOT_FOUND, "application/json", b'{"error":"not found"}')
                    return
                ln = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(ln) if ln > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    self._send_bytes(HTTPStatus.BAD_REQUEST, "application/json", b'{"error":"invalid json"}')
                    return
                hdrs = {k: v for k, v in self.headers.items()}
                code, resp_body = srv_ref._camera_router.handle(method, path, payload, hdrs)
                self._send_bytes(HTTPStatus(code), "application/json", json.dumps(resp_body).encode())

            def do_POST(self) -> None:  # noqa: N802
                self._handle_camera_write("POST")

            def do_PUT(self) -> None:  # noqa: N802
                self._handle_camera_write("PUT")

            def do_DELETE(self) -> None:  # noqa: N802
                self._handle_camera_write("DELETE")

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        ThreadingHTTPServer.allow_reuse_address = True
        return ThreadingHTTPServer((host, port), Handler)
