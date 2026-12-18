"""Tests for the macOS ANPR.app bundle builder and MacControlServer."""

from __future__ import annotations

import json
import os
import plistlib
import urllib.request
from pathlib import Path

from anpr_core.config import load_config
from anpr_core.dev_mode import prepare_dev_config
from anpr_core.mac_app import MacAppController, MacControlServer
from deploy.macos.build_mac_app import build_mac_app


def test_build_mac_app_bundle(tmp_path: Path) -> None:
    app = build_mac_app(Path("."), tmp_path)
    plist_path = app / "Contents" / "Info.plist"
    exe_path = app / "Contents" / "MacOS" / "ANPR"
    assert plist_path.is_file()
    assert exe_path.is_file()
    assert os.access(exe_path, os.X_OK)

    with plist_path.open("rb") as handle:
        plist = plistlib.load(handle)
    assert plist["CFBundleExecutable"] == "ANPR"
    assert "NSCameraUsageDescription" in plist


def test_mac_control_server_simulate_lifecycle(tmp_path: Path) -> None:
    cfg = prepare_dev_config(load_config(Path("config.yaml")), dev_dir=tmp_path)
    ctrl = MacAppController(cfg, display_port=0)
    srv = MacControlServer(ctrl, port=0)
    srv.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        base = f"http://127.0.0.1:{srv.port}"
        with opener.open(f"{base}/", timeout=3.0) as resp:
            assert resp.status == 200
            assert b"ANPR Gate Command" in resp.read()

        with opener.open(f"{base}/api/control/state", timeout=3.0) as resp:
            st = json.loads(resp.read().decode("utf-8"))
            assert st["running"] is False

        req_start = urllib.request.Request(
            f"{base}/api/control/start",
            data=json.dumps({"mode": "simulate"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req_start, timeout=3.0) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            assert res["ok"] is True and res["mode"] == "simulate"

        req_stop = urllib.request.Request(
            f"{base}/api/control/stop",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req_stop, timeout=3.0) as resp:
            res2 = json.loads(resp.read().decode("utf-8"))
            assert res2["ok"] is True and res2["mode"] == "stopped"

        # Allowlist/blocklist persistence in temp config copy
        cfg_copy = tmp_path / "cfg_copy.yaml"
        cfg_copy.write_text(Path("config.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        ctrl._config_path = cfg_copy
        req_lists = urllib.request.Request(
            f"{base}/api/control/lists",
            data=json.dumps({"allowed_plates": ["MH12AB1234"], "blocked_plates": ["DL9CAB9999"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req_lists, timeout=3.0) as resp:
            lres = json.loads(resp.read().decode("utf-8"))
            assert lres["allowed_plates"] == ["MH12AB1234"]
            assert lres["blocked_plates"] == ["DL9CAB9999"]

        # Verify 24/7 MJPEG video stream & snapshot endpoints
        import numpy as np

        ctrl._display_srv.frame_hub.publish_frame(np.zeros((240, 320, 3), dtype=np.uint8), fps=15.0)
        disp_base = f"http://127.0.0.1:{ctrl._display_srv.port}"
        with opener.open(f"{disp_base}/api/v1/video/snapshot.jpg", timeout=3.0) as resp:
            assert resp.status == 200
            jpg = resp.read()
            assert jpg.startswith(b"\xff\xd8")

        with opener.open(f"{disp_base}/api/v1/video/stream", timeout=3.0) as resp:
            assert "multipart/x-mixed-replace" in resp.headers.get("Content-Type", "")
            chunk = resp.read(512)
            assert b"--frame" in chunk and b"image/jpeg" in chunk
    finally:
        srv.stop()
        ctrl.close()
