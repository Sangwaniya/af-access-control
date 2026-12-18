"""Step 2-5 functional parity, usability click budgets, bundle budgets, and 3D fallback tests."""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from anpr_core.config import load_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer, LiveFrameHub
from anpr_core.mac_app import MacAppController, MacControlServer


def test_bundle_size_budgets() -> None:
    static_dir = Path("anpr_core/static")
    critical_files = ("display.html", "display.css", "themes.css", "display.js", "strings.json")
    critical_bytes = sum((static_dir / f).stat().st_size for f in critical_files)
    assert critical_bytes < 300 * 1024, f"Critical Live Gate bundle exceeded 300 KB: {critical_bytes}"

    three_gz = gzip.compress((static_dir / "vendor" / "three.min.js").read_bytes())
    scene_gz = gzip.compress((static_dir / "scene3d.js").read_bytes())
    total_3d_gz = len(three_gz) + len(scene_gz)
    assert total_3d_gz < 1500 * 1024, f"3D lazy bundle exceeded 1.5 MB gzipped: {total_3d_gz}"


def test_redesign_parity_usability_and_fallbacks() -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    cfg = load_config(Path("config.yaml"))
    cfg.display.port = 0
    cfg.display.theme = "iaf"

    bus = DisplayEventBus()
    disp = DisplayWebServer(cfg, bus, lambda: {"status": "ok"}, frame_hub=LiveFrameHub())
    disp.start()
    ctrl = MacAppController(cfg, display_port=0, config_path=Path("config.yaml"))
    ctrl_srv = MacControlServer(ctrl, host="127.0.0.1", port=0)
    ctrl_srv.start()

    disp_base = disp.url.rsplit("/display", 1)[0]
    ctrl_base = ctrl_srv.url.rstrip("/")
    shots = Path("docs/screenshots")
    shots.mkdir(parents=True, exist_ok=True)

    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 800})

            # 1. Display IDLE -> DETECTED (CSS-only flip, 3D paused)
            page.goto(f"{disp_base}/display?theme=iaf", wait_until="domcontentloaded")
            assert page.locator("#idle-overlay").is_visible()
            bus.publish("vehicle", {"plate": "TN37DQ4318", "confidence": 0.99, "ts_short": "03:05:00"})
            page.wait_for_selector("#single-plate")
            assert "TN37DQ4318" in page.locator("#single-plate").inner_text()
            assert page.locator("#idle-3d-layer.hidden").count() == 1
            page.screenshot(path=str(shots / "after_display_detected.png"))

            # 2. Dashboard 6-tab navigation, About, and System Health banner
            page.goto(f"{ctrl_base}/?theme=iaf", wait_until="domcontentloaded")
            assert page.locator(".nav-btn:visible").count() <= 6
            page.screenshot(path=str(shots / "after_dashboard_live.png"))

            page.get_by_role("button", name="System Health").click()
            assert "ALL SYSTEMS NORMAL" in page.locator("#health-banner").inner_text()

            page.get_by_role("button", name="Settings").click()
            page.get_by_text("Advanced Settings & About").click()
            assert "Authorization Notice" in page.locator("#about-panel").inner_text()

            # 3. Usability click budgets: find plate <= 2 clicks, add to blocked <= 3 clicks
            ctrl._bus.publish("vehicle", {"plate": "MH12AB1234", "confidence": 0.97, "ts_short": "03:06:00"})
            page.goto(f"{ctrl_base}/?theme=iaf", wait_until="domcontentloaded")
            page.get_by_role("button", name="Events").click()  # click 1
            page.wait_for_selector("#events-tbody tr")
            page.locator("#ev-search").fill("MH12AB1234")  # 2nd action
            assert "MH12AB1234" in page.locator("#events-tbody").inner_text()
            page.locator("#events-tbody").get_by_role("button", name="Block").first.click()  # click 3

            # 4. Usability click budget: add camera <= 6 clicks
            page.get_by_role("button", name="Cameras").click()  # click 1
            page.get_by_role("button", name="Add Camera").click()  # click 2
            page.locator("#new-cam-name").fill("North Gate")
            page.locator("#new-cam-url").fill("rtsp://192.168.1.99:554/stream1")
            page.get_by_role("button", name="Save Camera").click()  # click 3
            page.wait_for_timeout(300)
            assert "North Gate" in page.locator("#cam-table-body").inner_text()

            # 5. Operator role sees only Live Gate, Events, Vehicle Lists
            page.goto(f"{ctrl_base}/?theme=iaf&role=operator", wait_until="domcontentloaded")
            assert page.locator(".nav-btn:visible").count() == 3

            # 6. WebGL-disabled fallback -> Governor steps down to minimal
            page.add_init_script("window.__ANPR_NO_WEBGL = true;")
            page.goto(f"{disp_base}/boot?theme=iaf", wait_until="domcontentloaded")
            page.wait_for_timeout(300)
            assert page.evaluate("window.__ANPR_GOVERNOR_PROFILE") in ("minimal", "off")

            # 7. VGA 1024x768 & 4K 3840x2160 screenshots
            page.set_viewport_size({"width": 1024, "height": 768})
            page.goto(f"{disp_base}/display?theme=iaf&demo=detected", wait_until="domcontentloaded")
            page.screenshot(path=str(shots / "after_display_vga_1024x768.png"))
            page.set_viewport_size({"width": 3840, "height": 2160})
            page.goto(f"{disp_base}/display?theme=iaf&demo=detected", wait_until="domcontentloaded")
            page.screenshot(path=str(shots / "after_display_4k.png"))

            # 8. Login screen
            page.set_viewport_size({"width": 1280, "height": 800})
            page.goto(f"{ctrl_base}/login?theme=iaf", wait_until="domcontentloaded")
            assert page.get_by_role("button", name="Sign In").is_visible()
            browser.close()
    finally:
        ctrl_srv.stop()
        disp.stop()
