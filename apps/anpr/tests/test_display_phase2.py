"""Phase 2 tests: display states, queue/replace policy, LAN token auth, SSE reconnect, and screenshots."""

from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from pydantic import SecretStr

from anpr_core.config import load_config
from anpr_core.dev_mode import prepare_dev_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer, format_display_event
from anpr_ctl import main as ctl_main


def test_display_event_formatting_policies() -> None:
    cfg = load_config(Path("config.yaml"))
    cfg.display.allowed_plates = ["MH12AB1234"]
    cfg.display.blocked_plates = ["DL9CAB9999"]
    cfg.display.queue_policy = "queue"
    cfg.display.beep_on_blocked = False

    allowed = format_display_event({"plate": "MH12AB1234", "direction": "EXIT", "lane": "lane-2"}, cfg)
    assert allowed["list_status"] == "allowed"
    assert allowed["label"] == "ALLOWED"
    assert allowed["direction"] == "EXIT"
    assert allowed["lane"] == "lane-2"
    assert allowed["queue_policy"] == "queue"
    assert allowed["beep_on_blocked"] is False

    blocked = format_display_event({"plate": "DL9CAB9999"}, cfg)
    assert blocked["list_status"] == "blocked"
    assert blocked["label"] == "BLOCKED"

    low = format_display_event({"plate": "GJ01AB1111", "low_confidence": True}, cfg)
    assert low["list_status"] == "unknown"
    assert low["label"] == "LOW CONFIDENCE"


def test_lan_display_token_and_sse_reconnect_resume(tmp_path: Path) -> None:
    cfg = prepare_dev_config(load_config(Path("config.yaml")), dev_dir=tmp_path)
    cfg.display.remote_enabled = True
    cfg.display.remote_token = SecretStr("lan-secret-999")
    bus = DisplayEventBus(buffer_size=50)
    srv = DisplayWebServer(
        cfg,
        bus,
        lambda: {"status": "healthy", "camera_online": True},
        host="127.0.0.1",
        port=0,
    )
    srv.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        base = f"http://127.0.0.1:{srv.port}"
        bus.publish("vehicle", {"event_id": "1", "plate": "MH12AB1234", "confidence": 0.99})
        bus.publish("vehicle", {"event_id": "2", "plate": "DL9CAB9999", "confidence": 0.96})

        # Simulate network drop & reconnect with Last-Event-ID=1 -> must receive event 2 without missing it
        req = urllib.request.Request(
            f"{base}/api/v1/events/stream",
            headers={"Last-Event-ID": "1", "Authorization": "Bearer lan-secret-999"},
        )
        with opener.open(req, timeout=3.0) as resp:
            buf = b""
            while b"DL9CAB9999" not in buf:
                line = resp.readline()
                if not line:
                    break
                buf += line
        assert b"DL9CAB9999" in buf
        assert b"MH12AB1234" not in buf

        # Verify events endpoint returns both
        with opener.open(f"{base}/api/v1/events?limit=10", timeout=3.0) as resp:
            evs = json.loads(resp.read().decode("utf-8"))["events"]
        assert [e["plate"] for e in evs] == ["MH12AB1234", "DL9CAB9999"]
    finally:
        srv.stop()


def test_anpr_ctl_display_url(capsys: object) -> None:
    assert ctl_main(["display", "url"]) == 0


def test_display_screenshots_1024x768_and_4k(tmp_path: Path) -> None:
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if not chrome.is_file():
        return

    cfg = prepare_dev_config(load_config(Path("config.yaml")), dev_dir=tmp_path)
    bus = DisplayEventBus(buffer_size=20)
    srv = DisplayWebServer(
        cfg,
        bus,
        lambda: {"status": "healthy", "camera_online": True},
        host="127.0.0.1",
        port=0,
    )
    srv.start()
    try:
        for state, win_size in (("detected", "1024,768"), ("multi", "3840,2160")):
            shot = tmp_path / f"display_{state}_{win_size.replace(',', 'x')}.png"
            cmd = [
                str(chrome),
                "--headless",
                "--disable-gpu",
                f"--window-size={win_size}",
                f"--screenshot={shot}",
                f"http://127.0.0.1:{srv.port}/display?demo={state}",
            ]
            res = subprocess.run(cmd, capture_output=True, timeout=15.0, check=False)
            assert res.returncode == 0
            assert shot.is_file() and shot.stat().st_size > 10_000
    finally:
        srv.stop()
