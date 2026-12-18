"""Tests for external vehicle registry API lookup and Display UI rendering."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from anpr_core.config import load_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer, LiveFrameHub, format_display_event
from anpr_core.vehicle_lookup import clear_lookup_cache

_SAMPLE_TN37 = {
    "id": "38a08d08-4626-4dbb-a040-1fb03abbf9da",
    "vehicle_pass_code": "VEH-SLR-001",
    "plate_number_normalized": "TN37DQ4318",
    "owner_service_or_emp_no": "31482-F",
    "owner_full_name": "Vikramaditya Menon",
    "owner_rank_or_title": "Sqn Ldr",
    "owner_status": "ACTIVE",
    "vehicle_category": "FOUR_WHEELER",
    "make_model": "Mahindra XUV700",
    "color": "White",
    "station_permit_no": "SLR-PRK-2026-018",
    "permit_valid_until": "2027-11-15",
    "status": "ACTIVE",
    "is_blacklisted": False,
    "blacklist_reason": None,
    "presence_state": "INSIDE",
    "compliance_report": {
        "alert_tier": "GREEN",
        "primary_reason": "COMPLIANT",
        "sentry_halt_required": False,
        "certificate_statuses": [
            {"doc_kind": "RC", "expiry_date": "2029-06-02", "days_remaining": 900, "tier": "GREEN"},
            {"doc_kind": "DL", "expiry_date": "2028-08-06", "days_remaining": 600, "tier": "GREEN"},
            {"doc_kind": "INSURANCE", "expiry_date": "2027-06-13", "days_remaining": 180, "tier": "GREEN"},
            {"doc_kind": "PUC", "expiry_date": "2027-04-14", "days_remaining": 120, "tier": "GREEN"},
            {"doc_kind": "STATION_PERMIT", "expiry_date": "2027-11-15", "days_remaining": 335, "tier": "GREEN"},
        ],
    },
}


def _start_mock_registry() -> tuple[HTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.endswith("/TN37DQ4318"):
                body = json.dumps(_SAMPLE_TN37).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.endswith("/BLK999"):
                bad = dict(_SAMPLE_TN37)
                bad["is_blacklisted"] = True
                bad["blacklist_reason"] = "PASS REVOKED"
                body = json.dumps(bad).encode("utf-8")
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
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/api/v1/vehicles"


def test_vehicle_lookup_enrichment_and_halt() -> None:
    clear_lookup_cache()
    reg_srv, base_url = _start_mock_registry()
    try:
        cfg = load_config(Path("config.yaml"))
        cfg.vehicle_lookup.base_url = base_url

        ev = format_display_event({"plate": "TN37DQ4318", "confidence": 0.98}, cfg)
        assert ev["list_status"] == "allowed"
        assert ev["label"] == "COMPLIANT"
        vi = ev["vehicle_info"]
        assert vi["found"] is True
        assert vi["owner"] == "Sqn Ldr Vikramaditya Menon"
        assert vi["vehicle_desc"] == "White Mahindra XUV700"
        assert vi["station_permit_no"] == "SLR-PRK-2026-018"
        assert len(vi["certificates"]) == 5

        ev_blk = format_display_event({"plate": "BLK999", "confidence": 0.95}, cfg)
        assert ev_blk["list_status"] == "blocked"
        assert ev_blk["label"] == "PASS REVOKED"

        ev_404 = format_display_event({"plate": "UNKNOWN1", "confidence": 0.91}, cfg)
        assert ev_404["vehicle_info"]["found"] is False
    finally:
        reg_srv.shutdown()
        reg_srv.server_close()


def test_display_ui_renders_vehicle_lookup_details() -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    clear_lookup_cache()
    reg_srv, base_url = _start_mock_registry()
    cfg = load_config(Path("config.yaml"))
    cfg.display.port = 0
    cfg.display.theme = "iaf"
    cfg.vehicle_lookup.base_url = base_url

    bus = DisplayEventBus()
    srv = DisplayWebServer(cfg, bus, lambda: {"status": "ok"}, frame_hub=LiveFrameHub())
    srv.start()
    disp_base = srv.url.rsplit("/display", 1)[0]

    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.goto(f"{disp_base}/display?theme=iaf", wait_until="domcontentloaded")
            bus.publish("vehicle", {"plate": "TN37DQ4318", "confidence": 0.99, "ts_short": "03:00:00"})
            page.wait_for_selector("#single-vehicle-details:not(.hidden)")
            txt = page.locator("#single-vehicle-details").inner_text()
            assert "Sqn Ldr Vikramaditya Menon" in txt
            assert "White Mahindra XUV700" in txt
            assert "SLR-PRK-2026-018" in txt
            assert "RC (900d)" in txt

            # Also verify interactive typing TN37DQ4318 -> Lookup API on /app
            page.goto(f"{disp_base}/app?theme=iaf", wait_until="domcontentloaded")
            page.get_by_role("button", name="Events").click()
            page.locator("#ev-search").fill("TN37DQ4318")
            page.get_by_role("button", name="Lookup API").click()
            page.locator("#lookup-result").get_by_text("Sqn Ldr Vikramaditya Menon").wait_for(timeout=5000)
            ltxt = page.locator("#lookup-result").inner_text()
            assert "Sqn Ldr Vikramaditya Menon" in ltxt
            assert "SLR-PRK-2026-018" in ltxt
            browser.close()
    finally:
        srv.stop()
        reg_srv.shutdown()
        reg_srv.server_close()
