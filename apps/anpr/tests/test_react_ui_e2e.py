"""Playwright E2E tests for the React 18 + TypeScript IAF UI at /ui/."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from anpr_core.config import load_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer, LiveFrameHub


def _start_mock_registry() -> tuple[HTTPServer, str]:
    sample = {
        "vehicle_pass_code": "VEH-SLR-001",
        "plate_number_normalized": "TN37DQ4318",
        "owner_service_or_emp_no": "31482-F",
        "owner_display_pass_code": "AF-SUL-100001",
        "owner_full_name": "Vikramaditya Menon",
        "owner_rank_or_title": "Sqn Ldr",
        "vehicle_category": "FOUR_WHEELER",
        "make_model": "Mahindra XUV700",
        "color": "White",
        "station_permit_no": "SLR-PRK-2026-018",
        "permit_valid_until": "2027-11-15",
        "status": "ACTIVE",
        "is_blacklisted": False,
        "presence_state": "INSIDE",
        "compliance_report": {
            "alert_tier": "GREEN",
            "primary_reason": "COMPLIANT",
            "sentry_halt_required": False,
            "certificate_statuses": [
                {"doc_kind": "RC", "expiry_date": "2029-06-02", "days_remaining": 900, "tier": "GREEN"},
                {
                    "doc_kind": "STATION_PERMIT",
                    "expiry_date": "2027-11-15",
                    "days_remaining": 335,
                    "tier": "GREEN",
                },
            ],
        },
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.endswith("/TN37DQ4318"):
                body = json.dumps(sample).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return None

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/api/v1/vehicles"


def test_react_ui_gate_history_cameras_and_roles(tmp_path: Path) -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    reg_srv, reg_url = _start_mock_registry()
    cfg = load_config(Path("config.yaml"))
    cfg.display.port = 0
    cfg.display.theme = "iaf"
    cfg.vehicle_lookup.base_url = reg_url
    cfg.sinks.sqlite.path = tmp_path / "data" / "anpr.db"

    bus = DisplayEventBus()
    srv = DisplayWebServer(cfg, bus, lambda: {"status": "ok"}, frame_hub=LiveFrameHub())
    srv.start()
    base = srv.url.rsplit("/display", 1)[0]
    shots = Path("docs/screenshots")
    shots.mkdir(parents=True, exist_ok=True)

    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1920, "height": 1080})

            # 1. Open React UI /ui/ -> Light White theme default, 5 nav items + IAF Crest DEV ASSET
            page.goto(f"{base}/ui/", wait_until="domcontentloaded")
            assert page.locator(".nav-item").count() == 5
            assert page.evaluate("document.documentElement.getAttribute('data-theme')") == "light"
            page.wait_for_selector(".insignia-img")
            assert page.locator(".dev-asset-tag").is_visible()

            # 2. Gate flow: Simulate a vehicle -> ALLOWED + plain human details (no 900d / GREEN / FOUR_WHEELER)
            page.get_by_role("button", name="Simulate a vehicle").click()
            page.get_by_text("ALLOWED").wait_for(timeout=5000)
            gate_txt = page.locator("main").inner_text()
            assert "Vikramaditya Menon" in gate_txt
            assert "Four-wheeler" in gate_txt
            assert "Inside the station" in gate_txt
            assert "900d" not in gate_txt and "GREEN" not in gate_txt and "FOUR_WHEELER" not in gate_txt
            page.screenshot(path=str(shots / "react_light_gate_allowed_1080p.png"))

            # 3. Fix plate flow (<= 3 clicks)
            page.get_by_role("button", name="Fix plate").click()
            page.get_by_label("Corrected plate number").fill("UNKNOWN404")
            page.get_by_role("button", name="Recheck plate").click()
            page.get_by_text("UNKNOWN", exact=True).wait_for(timeout=5000)

            # 4. History: Check a vehicle (strips spaces/dashes, independent of table filter chips)
            page.get_by_role("link", name="History", exact=True).click()
            page.get_by_label("Check a vehicle").fill("tn37-dq 4318")
            assert page.get_by_label("Check a vehicle").input_value() == "TN37DQ4318"
            page.get_by_role("button", name="Check vehicle").click()
            page.get_by_text("Registration certificate (RC)").wait_for(timeout=5000)
            assert "2 Jun 2029" in page.locator("main").inner_text()
            page.get_by_label("Search plate number").fill("TN37DQ4318")
            assert "TN37DQ4318" in page.locator("table").last.inner_text()
            page.screenshot(path=str(shots / "react_light_history_1080p.png"))

            # 5. Cameras Add flow (<= 6 clicks)
            page.get_by_role("link", name="Cameras", exact=True).click()
            page.get_by_role("button", name="Add Camera").click()
            page.get_by_placeholder("Camera name").fill("Gate 2")
            page.get_by_placeholder("rtsp://192.168.1.64:554/Streaming/Channels/101").fill(
                "rtsp://192.168.1.88:554/stream1"
            )
            page.get_by_role("button", name="Save Camera").click()
            page.get_by_text("Gate 2").wait_for(timeout=5000)

            # 6. Operator role hides Cameras, Settings, System
            page.goto(f"{base}/ui/?role=operator", wait_until="domcontentloaded")
            assert page.locator(".nav-item").count() == 2

            # 7. VGA 1024x768 & 4K screenshots (Light & Dark)
            page.set_viewport_size({"width": 1024, "height": 768})
            page.goto(f"{base}/ui/", wait_until="domcontentloaded")
            page.screenshot(path=str(shots / "react_light_vga_1024x768.png"))
            page.goto(f"{base}/ui/?theme=dark", wait_until="domcontentloaded")
            page.screenshot(path=str(shots / "react_dark_vga_1024x768.png"))
            page.set_viewport_size({"width": 3840, "height": 2160})
            page.goto(f"{base}/ui/", wait_until="domcontentloaded")
            page.screenshot(path=str(shots / "react_light_4k.png"))

            browser.close()
    finally:
        srv.stop()
        reg_srv.shutdown()
        reg_srv.server_close()
