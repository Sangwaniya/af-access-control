"""Step 4 Playwright UI tests for /cameras-ui: URL, preset, ONVIF, test diagnostics, ROI, delete, RBAC."""

from __future__ import annotations

from pathlib import Path

import pytest

from anpr_core.config import load_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer, LiveFrameHub


def test_cameras_ui_wizard_and_rbac(tmp_path: Path) -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    cfg = load_config(Path("config.yaml"))
    cfg.display.port = 0
    cfg.display.theme = "iaf"
    cfg.sinks.sqlite.path = tmp_path / "data" / "anpr.db"

    srv = DisplayWebServer(cfg, DisplayEventBus(), lambda: {"status": "ok"}, frame_hub=LiveFrameHub())
    srv.start()
    base = srv.url.rsplit("/display", 1)[0]

    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})

            # 1. Admin opens /cameras-ui
            page.goto(f"{base}/cameras-ui", wait_until="networkidle")
            assert page.get_by_role("heading", name="CAMERAS & STREAM MANAGEMENT").is_visible()

            # 2. Brand preset populates Hikvision template
            page.get_by_role("button", name="(b) Brand Preset").click()
            page.locator("#preset-select").select_option("hikvision")
            page.locator("#preset-ip").fill("192.168.10.25")
            assert "192.168.10.25:554/Streaming/Channels/101" in page.locator("#c-main").input_value()

            # 3. Save camera by URL/preset
            page.locator("#c-id").fill("cam-ui-1")
            page.locator("#c-name").fill("Gate Entry 1")
            page.locator("#c-pass").fill("SecretPass#1")
            page.get_by_role("button", name="Save Camera").click()
            page.wait_for_timeout(400)
            assert "Gate Entry 1" in page.locator("#cam-tbody").inner_text()
            assert "SecretPass#1" not in page.locator("#cam-tbody").inner_text()

            # 4. Test Connection on unreachable port shows fix hint
            page.locator("#c-main").fill("rtsp://192.0.2.1:554/stream1")
            page.get_by_role("button", name="Test Connection").click()
            page.wait_for_timeout(6000)
            diag_txt = page.locator("#test-output").inner_text()
            assert "OFFLINE" in diag_txt or "timeout" in diag_txt.lower()

            # 5. Live preview + ROI canvas
            page.get_by_role("button", name="Preview/ROI").first.click()
            page.wait_for_timeout(400)
            box = page.locator("#roi-canvas").bounding_box()
            assert box is not None
            page.mouse.move(box["x"] + 10, box["y"] + 10)
            page.mouse.down()
            page.mouse.move(box["x"] + 80, box["y"] + 60)
            page.mouse.up()
            assert "x1" in page.locator("#roi-coords").inner_text()

            # 6. Delete camera with dialog confirm
            page.once("dialog", lambda d: d.accept())
            page.get_by_role("button", name="Delete").first.click()
            page.wait_for_timeout(400)

            # 7. Operator mode disables Save Camera
            page.goto(f"{base}/cameras-ui?role=operator", wait_until="networkidle")
            assert page.get_by_role("button", name="Save Camera").is_disabled()
            browser.close()
    finally:
        srv.stop()
