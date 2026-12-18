"""Tests for asset provenance verification, official-only gating, and logo fidelity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from anpr_core.assets_verify import verify_assets
from anpr_core.config import load_config
from anpr_core.display_server import DisplayEventBus, DisplayWebServer, LiveFrameHub
from anpr_core.mac_app import MacAppController, MacControlServer
from anpr_ctl import main as ctl_main


def test_verify_assets_repo_dev_vs_official(tmp_path: Path) -> None:
    repo = Path.cwd()
    dev_res = verify_assets(repo, require_official=False)
    assert dev_res.ok, f"Dev verification failed: {dev_res.errors}"
    assert dev_res.warnings  # dev-only assets emit warnings

    prod_res = verify_assets(repo, require_official=True)
    assert not prod_res.ok
    assert any("require_official=true" in e for e in prod_res.errors)


def test_verify_assets_rejects_tamper_script_and_external_ref(tmp_path: Path) -> None:
    (tmp_path / "branding" / "official").mkdir(parents=True)
    svg = tmp_path / "branding" / "official" / "bad.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        '<script>alert(1)</script>'
        '<image href="https://evil.example/x.png" width="10" height="10"/>'
        "</svg>",
        encoding="utf-8",
    )
    lock = tmp_path / "assets.lock.json"
    lock.write_text(
        json.dumps(
            {
                "assets": {
                    "iaf_crest": {
                        "path": "branding/official/bad.svg",
                        "sha256": "0" * 64,
                        "dimensions": {"width": 100, "height": 100},
                        "file_type": "svg",
                        "official": True,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    brand = tmp_path / "branding.yaml"
    brand.write_text("logos:\n  iaf_crest: branding/official/bad.svg\n", encoding="utf-8")

    res = verify_assets(tmp_path, lock_file=lock, branding_file=brand, require_official=True)
    assert not res.ok
    joined = "\n".join(res.errors)
    assert "SHA-256 mismatch" in joined
    assert "Unsafe script/event handler" in joined
    assert "External URL reference" in joined


def test_ctl_assets_verify_cli() -> None:
    assert ctl_main(["--config", "config.yaml", "assets", "verify", "--allow-dev-assets"]) == 0
    assert ctl_main(["--config", "config.yaml", "assets", "verify"]) == 1


def test_playwright_insignia_fidelity_and_screenshots() -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    cfg = load_config(Path("config.yaml"))
    cfg.display.port = 0
    cfg.display.theme = "iaf"
    bus = DisplayEventBus()
    hub = LiveFrameHub()
    srv = DisplayWebServer(cfg, bus, lambda: {"status": "ok"}, frame_hub=hub)
    srv.start()

    ctrl = MacAppController(cfg, display_port=0, config_path=Path("config.yaml"))
    ctrl_srv = MacControlServer(ctrl, host="127.0.0.1", port=0)
    ctrl_srv.start()
    shots_dir = Path("docs/screenshots")
    shots_dir.mkdir(parents=True, exist_ok=True)

    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1920, "height": 1080})

            def assert_insignia_fidelity() -> int:
                metrics = page.evaluate(
                    """() => {
                        const imgs = Array.from(document.querySelectorAll('.insignia-img'))
                            .filter(img => img.offsetParent !== null);
                        return imgs.map(img => {
                            const cs = getComputedStyle(img);
                            const r = img.getBoundingClientRect();
                            const tile = img.closest('.insignia-tile');
                            const tr = tile ? tile.getBoundingClientRect() : r;
                            return {
                                alt: img.alt,
                                src: img.getAttribute('src'),
                                complete: img.complete,
                                naturalWidth: img.naturalWidth,
                                naturalHeight: img.naturalHeight,
                                width: r.width,
                                height: r.height,
                                tileWidth: tr.width,
                                tileHeight: tr.height,
                                transform: cs.transform,
                                filter: cs.filter,
                                opacity: cs.opacity,
                                mixBlendMode: cs.mixBlendMode,
                                objectFit: cs.objectFit,
                            };
                        });
                    }"""
                )
                assert len(metrics) >= 1
                for m in metrics:
                    assert m["complete"] and m["naturalWidth"] > 0 and m["naturalHeight"] > 0, m
                    assert m["transform"] == "none", m
                    assert m["filter"] == "none", m
                    assert m["opacity"] == "1", m
                    assert m["mixBlendMode"] == "normal", m
                    assert m["objectFit"] == "contain", m
                    nat_ratio = m["naturalWidth"] / m["naturalHeight"]
                    ren_ratio = m["width"] / m["height"]
                    assert abs(nat_ratio - ren_ratio) <= 0.03, f"Aspect ratio mismatch: {m}"
                    assert m["tileWidth"] >= m["width"] + 8 and m["tileHeight"] >= m["height"] + 8, m
                    if "Crest" in m["alt"]:
                        assert m["height"] >= 48.0, m
                return len(metrics)

            base_url = srv.url.rsplit("/display", 1)[0]
            ctrl_base = ctrl_srv.url.rstrip("/")

            # 1. Display screen (IAF theme): crest on left, motto not duplicated, DEV ASSET tag visible
            page.goto(f"{base_url}/display?theme=iaf&demo=1", wait_until="domcontentloaded")
            page.wait_for_selector("#logo-left .insignia-img")
            assert_insignia_fidelity()
            assert page.locator("#logo-left .dev-asset-tag").is_visible()
            assert not page.locator("#brand-motto").is_visible()
            page.screenshot(path=str(shots_dir / "fidelity_display_iaf.png"))

            # 2. Boot screen: roundel + ensign + DEV ASSET tag
            page.goto(f"{base_url}/boot?theme=iaf", wait_until="domcontentloaded")
            page.wait_for_selector("#boot-logo .insignia-img")
            assert assert_insignia_fidelity() >= 2
            assert page.locator("#boot-logo .dev-asset-tag").first.is_visible()
            page.screenshot(path=str(shots_dir / "fidelity_boot_iaf.png"))

            # 3. Login screen: wordmark placeholder + roundel
            page.goto(f"{ctrl_base}/login?theme=iaf", wait_until="domcontentloaded")
            page.wait_for_selector("#login-logo .insignia-img")
            assert_insignia_fidelity()
            page.screenshot(path=str(shots_dir / "fidelity_login_iaf.png"))

            # 4. Control Center + Settings -> Advanced Settings & About (ensign)
            page.goto(f"{ctrl_base}/?theme=iaf", wait_until="domcontentloaded")
            page.wait_for_selector("#dash-logo .insignia-img")
            assert_insignia_fidelity()
            page.get_by_role("button", name="Settings").click()
            page.get_by_text("Advanced Settings & About").click()
            page.wait_for_selector("#about-ensign .insignia-img")
            assert_insignia_fidelity()
            page.screenshot(path=str(shots_dir / "fidelity_control_about_iaf.png"))

            browser.close()
    finally:
        ctrl_srv.stop()
        srv.stop()
