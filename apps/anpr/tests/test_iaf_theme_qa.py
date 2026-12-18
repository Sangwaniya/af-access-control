"""Phase 5 QA tests: WCAG AA contrast, bundle size < 300KB, and multi-resolution screenshots."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from anpr_core.config import load_config
from anpr_core.dev_mode import prepare_dev_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer

CHROME_BIN = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _rel_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    rgb = [int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _rel_luminance(fg_hex)
    l2 = _rel_luminance(bg_hex)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def test_iaf_wcag_aa_contrast_and_bundle_size() -> None:
    pairs = [
        ("#F4F1EA", "#0A1A33"),  # off-white on navy bg
        ("#F4F1EA", "#132C52"),  # off-white on panel
        ("#0A1A33", "#F4F1EA"),  # plate text on off-white plate
        ("#F4F1EA", "#146C43"),  # allowed badge
        ("#F4F1EA", "#B91C1C"),  # blocked badge
        ("#F4F1EA", "#9A4206"),  # unknown badge
        ("#F4F1EA", "#991B1B"),  # degraded banner
    ]
    for fg, bg in pairs:
        assert _contrast_ratio(fg, bg) >= 4.5, f"WCAG AA failed for {fg} on {bg}"

    static_dir = Path("anpr_core/static")
    bundle_files = ("display.html", "display.css", "themes.css", "display.js", "strings.json", "favicon.svg")
    total_bytes = sum((static_dir / f).stat().st_size for f in bundle_files)
    assert total_bytes < 300 * 1024


@pytest.mark.skipif(not CHROME_BIN.is_file(), reason="Google Chrome binary not found")
def test_multi_resolution_themes_no_overflow(tmp_path: Path) -> None:
    cfg = prepare_dev_config(load_config(Path("config.yaml")), dev_dir=tmp_path)
    bus = DisplayEventBus()
    srv = DisplayWebServer(
        cfg,
        bus,
        lambda: {"status": "healthy", "camera_online": True},
        host="127.0.0.1",
        port=0,
    )
    srv.start()
    shots = Path("data/ui_phase5_qa_shots")
    shots.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=str(CHROME_BIN), headless=True)
            for vw, vh in ((1024, 768), (1920, 1080), (3840, 2160)):
                page = browser.new_page(viewport={"width": vw, "height": vh})
                for theme in ("default", "iaf"):
                    for state in ("idle", "detected", "blocked", "multi", "degraded"):
                        page.goto(
                            f"http://127.0.0.1:{srv.port}/display?theme={theme}&demo={state}",
                            wait_until="networkidle",
                        )
                        page.wait_for_timeout(120)
                        overflow = page.evaluate(
                            "document.documentElement.scrollWidth > window.innerWidth"
                        )
                        assert overflow is False, f"Horizontal overflow on {theme}/{state} at {vw}x{vh}"
                        if state in ("detected", "multi") or (vw == 1920 and vh == 1080):
                            page.screenshot(path=str(shots / f"{theme}_{state}_{vw}x{vh}.png"))
                page.close()
            browser.close()
    finally:
        srv.stop()
