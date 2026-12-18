"""Native macOS app control center + display server + background engine/simulator runner."""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import yaml

from anpr_core.artifacts import ArtifactStore
from anpr_core.config import AnprConfig, load_config
from anpr_core.dev_mode import _make_sim_images, prepare_dev_config
from anpr_core.display_server import (
    STATIC_DIR,
    DisplayEventBus,
    DisplayWebServer,
    format_display_event,
    load_branding_payload,
)
from anpr_core.logging_setup import configure_logging
from anpr_core.models import AlprEngine
from anpr_core.platform import get_platform_backend
from anpr_core.runner import run_self_test
from anpr_core.sinks import SinkDispatcher
from anpr_core.supervisor import LatestDisplaySlot, PipelineSupervisor

LOGGER = logging.getLogger(__name__)


class MacAppController:
    """Manages the DisplayWebServer and start/stop lifecycle of live or simulated ANPR."""

    def __init__(
        self,
        config: AnprConfig,
        display_port: int | None = None,
        config_path: Path | None = None,
    ) -> None:
        self._config_path = config_path or Path("config.yaml")
        self._base_cfg = prepare_dev_config(config)
        self._platform = get_platform_backend()
        self._bus = DisplayEventBus(buffer_size=self._base_cfg.api.sse_buffer_size)
        self._lock = threading.Lock()
        self._mode: str = "stopped"
        self._supervisor: PipelineSupervisor | None = None
        self._sim_stop: threading.Event | None = None
        self._sim_thread: threading.Thread | None = None
        self._bridge_stop: threading.Event | None = None
        self._bridge_thread: threading.Thread | None = None
        self._camera_online = True
        self._gate_id: str = "G2_MAIN"
        self._gate_name: str = "Gate 2 (Main Gate)"
        self._direction: str = "ENTRY"
        self._plate_times: dict[str, dict[str, str]] = {}

        self._display_srv = DisplayWebServer(
            self._base_cfg,
            self._bus,
            self.health_payload,
            port=self._base_cfg.display.port if display_port is None else display_port,
        )
        self._display_srv.start()

    @property
    def display_url(self) -> str:
        """Return local display page URL."""
        return self._display_srv.url

    @property
    def lan_url(self) -> str | None:
        """Return optional LAN display URL."""
        return self._display_srv.lan_url

    def health_payload(self) -> dict[str, Any]:
        """Return current health snapshot for display UI."""
        with self._lock:
            sup = self._supervisor
            mode = self._mode
            cam_ok = self._camera_online
        if sup is not None:
            st = sup.health_snapshot()
            st["camera_online"] = st.get("status") != "unhealthy"
            return st
        return {
            "status": "healthy" if cam_ok else "unhealthy",
            "camera_online": cam_ok,
            "mode": mode,
            "platform": self._platform.name,
        }

    def state_payload(self) -> dict[str, Any]:
        """Return full control center state including cameras and monitors."""
        with self._lock:
            running = self._mode != "stopped"
            mode = self._mode
        return {
            "running": running,
            "mode": mode,
            "platform": self._platform.name,
            "display_url": self.display_url,
            "video_url": f"http://127.0.0.1:{self._display_srv.port}/api/v1/video/stream",
            "lan_url": self.lan_url,
            "allowed_plates": list(self._base_cfg.display.allowed_plates),
            "blocked_plates": list(self._base_cfg.display.blocked_plates),
            "branding": load_branding_payload(self._base_cfg),
            "cameras": [
                {
                    "index": c.index,
                    "name": c.name,
                    "backend": c.backend,
                    "is_continuity_camera": c.is_continuity_camera,
                }
                for c in self._platform.list_cameras()
            ],
            "displays": [
                {
                    "index": d.index,
                    "name": d.name,
                    "resolution": d.resolution,
                    "is_primary": d.is_primary,
                }
                for d in self._platform.list_displays()
            ],
            "health": self.health_payload(),
        }

    def start_mode(self, mode: str, source: str = "0", power_mode: str = "always_on") -> dict[str, Any]:
        """Start either live camera pipeline or simulation loop."""
        self.stop_mode()
        if mode == "simulate":
            stop_ev = threading.Event()
            with self._lock:
                self._sim_stop = stop_ev
                self._mode = "simulate"
                self._camera_online = True
            t = threading.Thread(target=self._run_sim_loop, args=(stop_ev,), name="mac-sim", daemon=True)
            with self._lock:
                self._sim_thread = t
            t.start()
            return {"ok": True, "mode": "simulate", "display_url": self.display_url}

        cfg = self._base_cfg.model_copy(deep=True)
        cfg.camera.source = int(source) if source.strip().isdigit() else source
        cfg.power_mode = "adaptive" if power_mode == "adaptive" else "always_on"
        artifacts = ArtifactStore(cfg.storage, cfg.privacy)

        def _publish(payload: dict[str, Any]) -> None:
            payload.setdefault("gate_id", self._gate_id)
            payload.setdefault("gate_name", self._gate_name)
            payload.setdefault("direction", self._direction)
            plate_key = str(payload.get("plate") or "").strip().upper()
            ts_str = str(payload.get("ts_utc") or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
            with self._lock:
                rec = self._plate_times.setdefault(plate_key, {})
                if self._direction == "EXIT":
                    rec["exit_time"] = ts_str
                else:
                    rec["entry_time"] = ts_str
                entry_t = rec.get("entry_time")
                exit_t = rec.get("exit_time")
            if entry_t:
                payload["entry_time"] = entry_t
            if exit_t:
                payload["exit_time"] = exit_t
            try:
                formatted = format_display_event(payload, cfg)
                LOGGER.info(
                    "Detected plate %s at %s (%s) [%s] entry_time=%s exit_time=%s -> status=%s",
                    formatted.get("plate") or plate_key,
                    self._gate_id,
                    self._gate_name,
                    self._direction,
                    entry_t or "-",
                    exit_t or "-",
                    formatted.get("list_status", "UNKNOWN"),
                )
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("Registry lookup during publish failed: %s", exc)
            self._bus.publish("vehicle", payload)

        dispatcher = SinkDispatcher(cfg, artifacts, on_event=_publish)
        engine = AlprEngine.from_config(cfg.models)
        display_slot = LatestDisplaySlot()
        sup = PipelineSupervisor(config=cfg, engine=engine, dispatcher=dispatcher, display_slot=display_slot)
        sup.start()

        bridge_stop = threading.Event()

        def _bridge() -> None:
            interval = 1.0 / max(1.0, cfg.display.stream_fps)
            while not bridge_stop.is_set():
                snap = display_slot.pop()
                if snap is not None:
                    self._display_srv.frame_hub.publish_frame(
                        snap.frame_bgr,
                        overlays=snap.overlays,
                        fps=snap.fps,
                        latency_ms=snap.latency_ms,
                    )
                bridge_stop.wait(interval)

        bridge_t = threading.Thread(target=_bridge, name="mac-frame-bridge", daemon=True)
        bridge_t.start()

        with self._lock:
            self._supervisor = sup
            self._bridge_stop = bridge_stop
            self._bridge_thread = bridge_t
            self._mode = "live"
        return {"ok": True, "mode": "live", "source": source, "display_url": self.display_url}

    def stop_mode(self) -> dict[str, Any]:
        """Stop active live supervisor or simulator cleanly."""
        with self._lock:
            sup = self._supervisor
            sim_stop = self._sim_stop
            sim_t = self._sim_thread
            b_stop = self._bridge_stop
            b_t = self._bridge_thread
            self._supervisor = None
            self._sim_stop = None
            self._sim_thread = None
            self._bridge_stop = None
            self._bridge_thread = None
            self._mode = "stopped"

        if b_stop is not None:
            b_stop.set()
        if b_t is not None:
            b_t.join(timeout=1.5)
        if sim_stop is not None:
            sim_stop.set()
        if sim_t is not None:
            sim_t.join(timeout=2.0)
        if sup is not None:
            sup.shutdown()
        self._display_srv.frame_hub.clear()
        return {"ok": True, "mode": "stopped"}

    def update_lists(self, allowed: list[str], blocked: list[str]) -> dict[str, Any]:
        """Update allowlist/blocklist in memory and persist to config.yaml if present."""
        clean_allowed = [p.strip().upper() for p in allowed if p.strip()]
        clean_blocked = [p.strip().upper() for p in blocked if p.strip()]
        self._base_cfg.display.allowed_plates = clean_allowed
        self._base_cfg.display.blocked_plates = clean_blocked
        self._display_srv.update_config(self._base_cfg)

        if self._config_path.is_file():
            raw = yaml.safe_load(self._config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                disp = raw.setdefault("display", {})
                if isinstance(disp, dict):
                    disp["allowed_plates"] = clean_allowed
                    disp["blocked_plates"] = clean_blocked
                    self._config_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
        return {"ok": True, "allowed_plates": clean_allowed, "blocked_plates": clean_blocked}

    def recent_events(self, limit: int = 15) -> list[dict[str, Any]]:
        """Return recent events formatted with current allow/block status."""
        return [format_display_event(ev, self._base_cfg) for ev in reversed(self._bus.recent_events(limit))]

    def open_display(self, fullscreen: bool = False, screen: int = 0) -> dict[str, Any]:
        """Open the display page in browser / fullscreen on target screen."""
        opened = self._platform.open_display_browser(self.display_url, fullscreen=fullscreen, screen_index=screen)
        return {"ok": opened, "url": self.display_url, "fullscreen": fullscreen, "screen": screen}

    def set_gate(self, gate_id: str, gate_name: str, direction: str = "ENTRY") -> dict[str, Any]:
        """Set active station gate and direction (ENTRY/EXIT) for logging and display."""
        clean_dir = "EXIT" if direction.strip().upper() == "EXIT" else "ENTRY"
        with self._lock:
            self._gate_id = gate_id.strip() or "G2_MAIN"
            self._gate_name = gate_name.strip() or self._gate_id
            self._direction = clean_dir
        LOGGER.info("Active gate set to %s (%s) [%s]", self._gate_id, self._gate_name, self._direction)
        return {"ok": True, "gate_id": self._gate_id, "gate_name": self._gate_name, "direction": self._direction}

    def _run_sim_loop(self, stop_ev: threading.Event) -> None:
        artifacts = ArtifactStore(self._base_cfg.storage, self._base_cfg.privacy)
        scenarios: list[tuple[str, list[tuple[str, str, float, bool]]]] = [
            ("allowed", [("MH12AB1234", "standard", 0.99, False)]),
            ("blocked", [("DL9CAB9999", "standard", 0.97, False)]),
            ("unknown", [("GJ05XY4411", "standard", 0.78, True)]),
            (
                "multi",
                [
                    ("MH12AB1234", "standard", 0.99, False),
                    ("KA01AB1234", "standard", 0.96, False),
                    ("22BH6517AA", "bh", 0.95, False),
                ],
            ),
            ("degraded", []),
        ]
        idx = 0
        while not stop_ev.is_set():
            name, plates = scenarios[idx % len(scenarios)]
            if name == "degraded":
                with self._lock:
                    self._camera_online = False
                self._display_srv.frame_hub.clear()
                self._bus.publish("health", self.health_payload())
            else:
                with self._lock:
                    self._camera_online = True
                self._bus.publish("health", self.health_payload())
                for plate, ptype, conf, low_conf in plates:
                    now = datetime.now(timezone.utc)
                    ev_id = uuid.uuid4().hex
                    crop, scene = _make_sim_images(plate)
                    self._display_srv.frame_hub.publish_frame(scene, fps=12.0, latency_ms=18.0)
                    crop_path, snap_path = artifacts.save_event_images(ev_id, now, crop, scene)
                    payload: dict[str, Any] = {
                        "event_id": ev_id,
                        "ts_utc": now.isoformat().replace("+00:00", "Z"),
                        "camera_id": self._base_cfg.camera.camera_id,
                        "plate": plate,
                        "raw_text": plate,
                        "confidence": conf,
                        "valid_format": not low_conf,
                        "plate_type": ptype,
                        "track_id": idx + 1,
                        "frames_used": 3,
                        "bbox": [360, 330, 600, 392],
                        "crop_path": crop_path,
                        "snapshot_path": snap_path,
                    }
                    if low_conf:
                        payload["low_confidence"] = True
                    self._bus.publish("vehicle", payload)
            idx += 1
            stop_ev.wait(4.0)

    def close(self) -> None:
        """Stop running mode and shutdown display server."""
        self.stop_mode()
        self._display_srv.stop()


class MacControlServer:
    """HTTP control server serving / (control.html) and /api/control/*."""

    def __init__(self, controller: MacAppController, host: str = "127.0.0.1", port: int = 8795) -> None:
        self._ctrl = controller
        self._server = self._build_server(host, port)
        self._thread = threading.Thread(target=self._server.serve_forever, name="mac-control-http", daemon=True)

    @property
    def port(self) -> int:
        """Bound control HTTP port."""
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        """Control center URL."""
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> None:
        """Start control HTTP server."""
        self._thread.start()

    def stop(self) -> None:
        """Shutdown control HTTP server."""
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

    def _build_server(self, host: str, port: int) -> ThreadingHTTPServer:
        ctrl = self._ctrl

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, ctype: str, body: bytes) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path in ("/", "/ui", "/ui/"):
                    ui_html = (STATIC_DIR / "ui" / "index.html").read_bytes()
                    self._send(HTTPStatus.OK, "text/html; charset=utf-8", ui_html)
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
                        self._send(HTTPStatus.OK, ctype, u_target.read_bytes())
                        return
                if path in ("/app", "/control"):
                    html_bytes = (STATIC_DIR / "app.html").read_bytes()
                    self._send(HTTPStatus.OK, "text/html; charset=utf-8", html_bytes)
                    return
                if path == "/legacy":
                    html_bytes = (STATIC_DIR / "control.html").read_bytes()
                    self._send(HTTPStatus.OK, "text/html; charset=utf-8", html_bytes)
                    return
                if path == "/login":
                    self._send(HTTPStatus.OK, "text/html; charset=utf-8", (STATIC_DIR / "login.html").read_bytes())
                    return
                if path == "/static/themes.css":
                    self._send(HTTPStatus.OK, "text/css; charset=utf-8", (STATIC_DIR / "themes.css").read_bytes())
                    return
                if path == "/static/scene3d.js":
                    self._send(
                        HTTPStatus.OK,
                        "application/javascript; charset=utf-8",
                        (STATIC_DIR / "scene3d.js").read_bytes(),
                    )
                    return
                if path == "/static/vendor/three.min.js":
                    self._send(
                        HTTPStatus.OK,
                        "application/javascript; charset=utf-8",
                        (STATIC_DIR / "vendor" / "three.min.js").read_bytes(),
                    )
                    return
                if path in ("/static/favicon.svg", "/favicon.ico"):
                    self._send(HTTPStatus.OK, "image/svg+xml", (STATIC_DIR / "favicon.svg").read_bytes())
                    return
                if path.startswith("/static/fonts/"):
                    f_target = (STATIC_DIR / "fonts" / Path(path).name).resolve()
                    f_base = (STATIC_DIR / "fonts").resolve()
                    if f_base in f_target.parents and f_target.is_file():
                        self._send(HTTPStatus.OK, "font/ttf", f_target.read_bytes())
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
                        self._send(HTTPStatus.OK, ctype, b_target.read_bytes())
                        return
                if path == "/api/v1/branding":
                    b_body = json.dumps(ctrl.state_payload()["branding"]).encode()
                    self._send(HTTPStatus.OK, "application/json", b_body)
                    return
                if path == "/api/v1/vehicle-lookup":
                    from urllib.parse import parse_qs, urlparse

                    from anpr_core.vehicle_lookup import lookup_vehicle, summarize_vehicle_record

                    q = parse_qs(urlparse(self.path).query)
                    plate_q = q.get("plate", [""])[0].strip().upper()
                    if not plate_q:
                        self._send(HTTPStatus.BAD_REQUEST, "application/json", b'{"error":"plate required"}')
                        return
                    raw_v = lookup_vehicle(plate_q, ctrl._base_cfg.vehicle_lookup)
                    if raw_v is None:
                        res_v: dict[str, Any] = {"plate": plate_q, "found": False, "api_unavailable": True}
                    else:
                        res_v = {"plate": plate_q, **summarize_vehicle_record(raw_v)}
                    self._send(HTTPStatus.OK, "application/json", json.dumps(res_v).encode())
                    return
                if path == "/api/control/state":
                    self._send(HTTPStatus.OK, "application/json", json.dumps(ctrl.state_payload()).encode())
                    return
                if path == "/api/control/events":
                    self._send(
                        HTTPStatus.OK,
                        "application/json",
                        json.dumps({"events": ctrl.recent_events()}).encode(),
                    )
                    return
                err_bytes = (STATIC_DIR / "error.html").read_bytes()
                self._send(HTTPStatus.NOT_FOUND, "text/html; charset=utf-8", err_bytes)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                data = json.loads(raw.decode("utf-8")) if raw else {}

                if self.path == "/api/control/start":
                    res = ctrl.start_mode(
                        mode=str(data.get("mode", "simulate")),
                        source=str(data.get("source", "0")),
                        power_mode=str(data.get("power_mode", "always_on")),
                    )
                    self._send(HTTPStatus.OK, "application/json", json.dumps(res).encode())
                    return
                if self.path == "/api/control/stop":
                    self._send(HTTPStatus.OK, "application/json", json.dumps(ctrl.stop_mode()).encode())
                    return
                if self.path == "/api/control/open-display":
                    res = ctrl.open_display(
                        fullscreen=bool(data.get("fullscreen", False)),
                        screen=int(data.get("screen", 0)),
                    )
                    self._send(HTTPStatus.OK, "application/json", json.dumps(res).encode())
                    return
                if self.path == "/api/control/lists":
                    allowed = list(data.get("allowed_plates", []))
                    blocked = list(data.get("blocked_plates", []))
                    res = ctrl.update_lists(allowed, blocked)
                    self._send(HTTPStatus.OK, "application/json", json.dumps(res).encode())
                    return
                if self.path == "/api/control/gate":
                    res = ctrl.set_gate(
                        gate_id=str(data.get("gate_id", "G2_MAIN")),
                        gate_name=str(data.get("gate_name", "Gate 2 (Main Gate)")),
                        direction=str(data.get("direction", "ENTRY")),
                    )
                    self._send(HTTPStatus.OK, "application/json", json.dumps(res).encode())
                    return
                if self.path == "/api/control/self-test":
                    rc = run_self_test(ctrl._base_cfg)
                    self._send(HTTPStatus.OK, "application/json", json.dumps({"exit_code": rc}).encode())
                    return
                self._send(HTTPStatus.NOT_FOUND, "application/json", b'{"error":"not_found"}')

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        ThreadingHTTPServer.allow_reuse_address = True
        return ThreadingHTTPServer((host, port), Handler)


def main() -> int:
    """Entrypoint for the native macOS ANPR.app bundle."""
    import argparse

    parser = argparse.ArgumentParser(description="ANPR Mac Control Center")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    args = parser.parse_args()

    configure_logging(level="INFO")
    cfg_path = args.config if args.config.is_file() else None
    cfg = load_config(cfg_path)
    ctrl = MacAppController(cfg, config_path=args.config)
    srv = MacControlServer(ctrl)
    srv.start()
    LOGGER.info("ANPR Mac Control Center: %s | Display: %s", srv.url, ctrl.display_url)
    get_platform_backend().open_display_browser(srv.url, fullscreen=False, screen_index=0)

    stop_ev = threading.Event()

    def _on_sig(_signum: int, _frame: object) -> None:
        stop_ev.set()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)
    try:
        while not stop_ev.is_set():
            time.sleep(0.5)
    finally:
        srv.stop()
        ctrl.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
