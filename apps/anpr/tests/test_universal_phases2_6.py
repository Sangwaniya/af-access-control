"""Phases 2-6 tests: universal CLI, inference parity, service manifests, kiosk, packaging, & wizard."""

from __future__ import annotations

import json
import plistlib
from pathlib import Path

from anpr_core.config import load_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer, LiveFrameHub
from anpr_core.kiosk import KioskSupervisor
from anpr_core.models import verify_provider_parity
from anpr_core.platform.macos import render_launchd_plist
from anpr_core.platform.mock import MockPlatformBackend
from anpr_core.platform.windows import render_winsw_xml
from anpr_ctl import main as ctl_main
from deploy.macos.build_pkg import build_macos_pkg
from deploy.portable.build_portable import build_portable_bundle


def test_universal_ctl_service_and_wizard_mock(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("ANPR_PLATFORM", "mock")
    for act in ("install", "start", "stop", "restart", "status", "uninstall"):
        assert ctl_main(["--config", "config.yaml", "service", act]) == 0


def test_verify_provider_parity_fallback() -> None:
    # Matching accelerator stays selected
    kept = verify_provider_parity(
        ["CoreMLExecutionProvider", "CPUExecutionProvider"],
        eval_fn=lambda _p: ("MH12AB1234", True),
    )
    assert kept == ["CoreMLExecutionProvider", "CPUExecutionProvider"]

    # Mismatched accelerator falls back to CPUExecutionProvider
    fallback = verify_provider_parity(
        ["DmlExecutionProvider", "CPUExecutionProvider"],
        eval_fn=lambda p: ("MH12AB1234", True) if p == ["CPUExecutionProvider"] else ("MH12AB1235", True),
    )
    assert fallback == ["CPUExecutionProvider"]


def test_service_manifest_renderers(tmp_path: Path) -> None:
    plist_xml = render_launchd_plist("com.anpr.engine", ["/usr/bin/python3", "anpr.py"], tmp_path)
    parsed = plistlib.loads(plist_xml.encode("utf-8"))
    assert parsed["Label"] == "com.anpr.engine"
    assert parsed["ThrottleInterval"] == 10
    assert parsed["KeepAlive"] == {"SuccessfulExit": False}

    winsw_xml = render_winsw_xml("anpr-engine", "ANPR Engine", "python.exe", "anpr.py", tmp_path)
    assert "<id>anpr-engine</id>" in winsw_xml
    assert '<onfailure action="restart"' in winsw_xml


def test_kiosk_cross_platform_step(tmp_path: Path) -> None:
    cfg = load_config(Path("config.yaml"))
    sup = KioskSupervisor(cfg.display, "http://127.0.0.1:8790/display")
    mock = MockPlatformBackend(tmp_path)
    assert sup.step_platform(mock) == "configured"
    assert sup.step_platform(mock) == "ok"
    assert mock.mocks.sleep_inhibited is True
    assert len(mock.opened_urls) == 1


def test_portable_and_macos_pkg_builders(tmp_path: Path) -> None:
    zip_path = build_portable_bundle(Path("."), tmp_path, version="1.0.0", fmt="zip")
    assert zip_path.is_file()
    sha_file = tmp_path / f"{zip_path.name}.sha256"
    assert sha_file.is_file()

    pkg_path = build_macos_pkg(Path("."), tmp_path, version="1.0.0")
    assert pkg_path.is_file()


def test_wizard_endpoint(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import urllib.request

    monkeypatch.setenv("ANPR_PLATFORM", "mock")
    cfg = load_config(Path("config.yaml"))
    cfg.display.port = 0
    srv = DisplayWebServer(cfg, DisplayEventBus(), lambda: {"status": "ok"}, frame_hub=LiveFrameHub())
    srv.start()
    try:
        base = srv.url.rsplit("/display", 1)[0]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/wizard", timeout=5) as resp:
            assert resp.status == 200
            assert b"FIRST-RUN SETUP WIZARD" in resp.read()
        with opener.open(f"{base}/api/v1/wizard", timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert data["platform"] == "mock"
            assert len(data["cameras"]) == 2
            assert len(data["displays"]) == 2
    finally:
        srv.stop()
