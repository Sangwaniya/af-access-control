"""Phase 1 functional UI tests using Playwright role/text selectors (theme-agnostic)."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from anpr_core.config import load_config
from anpr_core.dev_mode import prepare_dev_config
from anpr_core.mac_app import MacAppController, MacControlServer

CHROME_BIN = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


@pytest.mark.skipif(not CHROME_BIN.is_file(), reason="Google Chrome binary not found for Playwright UI tests")
def test_ui_functional_display_and_dashboard_flows(tmp_path: Path) -> None:
    cfg = prepare_dev_config(load_config(Path("config.yaml")), dev_dir=tmp_path)
    cfg_copy = tmp_path / "config.yaml"
    cfg_copy.write_text(Path("config.yaml").read_text(encoding="utf-8"), encoding="utf-8")

    ctrl = MacAppController(cfg, display_port=0, config_path=cfg_copy)
    srv = MacControlServer(ctrl, port=0)
    srv.start()

    shots_dir = Path("data/ui_phase1_shots")
    shots_dir.mkdir(parents=True, exist_ok=True)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=str(CHROME_BIN), headless=True)
            context = browser.new_context(viewport={"width": 1920, "height": 1080})
            page = context.new_page()

            # 1. Display IDLE
            page.goto(f"{ctrl.display_url}?demo=idle", wait_until="domcontentloaded")
            assert page.get_by_text("READY").is_visible()
            assert page.get_by_text("CAMERA ONLINE").is_visible()
            page.screenshot(path=str(shots_dir / "display_idle_1080p.png"))

            # 2. Display DETECTED (ALLOWED)
            page.goto(f"{ctrl.display_url}?demo=detected", wait_until="domcontentloaded")
            assert page.get_by_text("MH12AB1234").first.is_visible()
            assert page.get_by_text("ALLOWED").first.is_visible()
            page.screenshot(path=str(shots_dir / "display_detected_1080p.png"))

            # 3. Display BLOCKED / ALERT
            page.goto(f"{ctrl.display_url}?demo=blocked", wait_until="domcontentloaded")
            assert page.get_by_text("BLOCKED VEHICLE ALERT").is_visible()
            assert page.get_by_text("DL9CAB9999").first.is_visible()
            page.screenshot(path=str(shots_dir / "display_blocked_1080p.png"))

            # 4. Display MULTI
            page.goto(f"{ctrl.display_url}?demo=multi", wait_until="domcontentloaded")
            assert page.get_by_text("MULTIPLE VEHICLES DETECTED").is_visible()
            assert page.get_by_text("22BH6517AA").first.is_visible()
            page.screenshot(path=str(shots_dir / "display_multi_1080p.png"))

            # 5. Display DEGRADED
            page.goto(f"{ctrl.display_url}?demo=degraded", wait_until="domcontentloaded")
            assert page.get_by_text("CAMERA / ENGINE DEGRADED").first.is_visible()
            page.screenshot(path=str(shots_dir / "display_degraded_1080p.png"))

            # 6. Redesigned 6-tab Dashboard flows (role/text selectors)
            page.goto(srv.url, wait_until="domcontentloaded")
            assert page.get_by_text("AIR FORCE STATION SULUR").is_visible()
            assert page.get_by_text("STOPPED").is_visible()

            page.get_by_role("button", name="Vehicle Lists").click()
            page.locator("#allow-add-input").fill("MH12AB1234")
            page.get_by_role("button", name="Add Allowed").click()
            page.locator("#block-add-input").fill("DL9CAB9999")
            page.get_by_role("button", name="Add Blocked").click()
            page.wait_for_timeout(300)

            page.get_by_role("button", name="Live Gate").click()
            page.get_by_role("button", name="Simulate").click()
            page.get_by_text("RUNNING (SIMULATE)").wait_for(timeout=5000)
            page.screenshot(path=str(shots_dir / "dashboard_running_1080p.png"))

            page.get_by_role("button", name="Stop").click()
            page.get_by_text("STOPPED").wait_for(timeout=5000)
            browser.close()
    finally:
        srv.stop()
        ctrl.close()
