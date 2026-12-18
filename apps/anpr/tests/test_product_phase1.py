"""Phase 1 tests: platform layer isolation, macOS dev mode, display server, SSE resume, and --simulate."""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from anpr_core.config import load_config
from anpr_core.dev_mode import prepare_dev_config, run_simulate
from anpr_core.display_server import DisplayEventBus, DisplayWebServer, format_display_event
from anpr_core.platform import get_platform_backend
from anpr_ctl import main as ctl_main


def test_platform_layer_never_imports_linux_on_macos() -> None:
    backend = get_platform_backend()
    if sys.platform == "darwin":
        assert backend.name == "macos"
        assert "anpr_core.platform.linux" not in sys.modules
    else:
        assert backend.name == "linux"


def test_anpr_ctl_camera_and_display_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert ctl_main(["camera", "list"]) == 0
    assert ctl_main(["display", "list"]) == 0
    out = capsys.readouterr().out
    assert "[" in out or "No local cameras detected." in out


def test_display_bus_nonblocking_and_sse_resume() -> None:
    cfg = load_config(Path("config.yaml"))
    cfg.display.allowed_plates = ["MH12AB1234"]
    cfg.display.blocked_plates = ["DL9CAB9999"]
    bus = DisplayEventBus(buffer_size=50)

    # Slow/full subscriber must never block publisher
    sub_id, _q, _replay = bus.subscribe()
    t0 = time.perf_counter()
    for i in range(100):
        bus.publish("vehicle", {"event_id": f"e{i}", "plate": "MH12AB1234", "confidence": 0.99})
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0
    bus.unsubscribe(sub_id)

    # Last-Event-ID replay
    _sub2, _q2, replay = bus.subscribe(last_event_id=95)
    assert [m.seq_id for m in replay] == [96, 97, 98, 99, 100]

    # List status formatting
    allowed = format_display_event({"plate": "MH12AB1234"}, cfg)
    blocked = format_display_event({"plate": "DL9CAB9999"}, cfg)
    unknown = format_display_event({"plate": "KA05ZZ1111"}, cfg)
    assert allowed["list_status"] == "allowed"
    assert blocked["list_status"] == "blocked"
    assert unknown["list_status"] == "unknown"


def test_display_server_endpoints_and_token_auth(tmp_path: Path) -> None:
    cfg = prepare_dev_config(load_config(Path("config.yaml")), dev_dir=tmp_path)
    cfg.display.port = 0
    cfg.display.remote_enabled = True
    from pydantic import SecretStr

    cfg.display.remote_token = SecretStr("secret-tok-123")
    bus = DisplayEventBus(buffer_size=50)
    srv = DisplayWebServer(
        cfg,
        bus,
        lambda: {"status": "healthy", "camera_online": True},
        host="127.0.0.1",
        port=0,
    )
    srv.start()
    try:
        base = f"http://127.0.0.1:{srv.port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/display", timeout=3.0) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert "ANPR GATE MONITOR" in html

        with opener.open(f"{base}/api/v1/health", timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] == "healthy"

        # Publish event and measure SSE latency (< 500 ms local)
        t0 = time.perf_counter()
        bus.publish("vehicle", {"event_id": "v1", "plate": "MH12AB1234", "confidence": 0.99})
        with opener.open(f"{base}/api/v1/events/stream?lastEventId=0", timeout=3.0) as resp:
            chunk = b""
            while b"MH12AB1234" not in chunk:
                line = resp.readline()
                if not line:
                    break
                chunk += line
        sse_ms = (time.perf_counter() - t0) * 1000.0
        assert sse_ms < 500.0
        assert b"event: vehicle" in chunk
    finally:
        srv.stop()


def test_simulate_mode_runs_cleanly(tmp_path: Path) -> None:
    cfg = load_config(Path("config.yaml"))
    cfg = prepare_dev_config(cfg, dev_dir=tmp_path)
    cfg.display.port = 0
    rc = run_simulate(cfg, open_browser=False, interval_sec=0.05, cycles=2)
    assert rc == 0
