"""Phase 4 tests: xrandr parsing, EDID-less VGA fallback, DPMS, hotplug recovery, and display set."""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from anpr_core.config import DisplayConfig, load_config
from anpr_core.kiosk import (
    VESA_1024X768_MODE,
    KioskSupervisor,
    build_dpms_commands,
    build_xrandr_commands,
    is_in_night_sleep,
    parse_xrandr_query,
    resolve_target_output,
)
from anpr_ctl import main as ctl_main

SAMPLE_XRANDR = """Screen 0: minimum 320 x 200, current 3840 x 1080, maximum 16384 x 16384
eDP-1 connected primary 1920x1080+0+0 (normal left inverted right x axis y axis) 344mm x 194mm
   1920x1080     60.00*+
HDMI-1 connected 1920x1080+1920+0 (normal left inverted right x axis y axis) 527mm x 296mm
   1920x1080     60.00*+
VGA-1 disconnected (normal left inverted right x axis y axis)
"""

EDID_LESS_VGA_XRANDR = """eDP-1 connected primary 1920x1080+0+0
   1920x1080     60.00*+
VGA-1 connected (normal left inverted right x axis y axis)
"""


def test_parse_xrandr_and_resolve_output() -> None:
    outputs = parse_xrandr_query(SAMPLE_XRANDR)
    assert len(outputs) == 3
    auto_target = resolve_target_output(outputs, "auto")
    assert auto_target is not None and auto_target.name == "HDMI-1"
    assert resolve_target_output(outputs, "VGA-1") is None
    idx_target = resolve_target_output(outputs, "0")
    assert idx_target is not None and idx_target.name == "eDP-1"


def test_edid_less_vga_and_dpms_commands() -> None:
    outputs = parse_xrandr_query(EDID_LESS_VGA_XRANDR)
    primary = resolve_target_output(outputs, "eDP-1")
    vga = resolve_target_output(outputs, "VGA-1")
    assert vga is not None

    cfg = DisplayConfig(output="VGA-1", position="extend", rotation="normal")
    cmds = build_xrandr_commands(vga, primary, cfg)
    assert any("--newmode" in c and VESA_1024X768_MODE in c for c in cmds)
    assert any("--addmode" in c and "VGA-1" in c for c in cmds)
    assert any("--right-of" in c and "eDP-1" in c for c in cmds)

    assert build_dpms_commands(False) == [["xset", "s", "off"], ["xset", "-dpms"], ["xset", "s", "noblank"]]
    assert build_dpms_commands(True) == [["xset", "dpms", "force", "standby"]]
    assert is_in_night_sleep("23:30", "23:00", "05:00") is True
    assert is_in_night_sleep("12:00", "23:00", "05:00") is False


def test_kiosk_hotplug_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = DisplayConfig(output="HDMI-1")
    sup = KioskSupervisor(cfg, "http://127.0.0.1:8790/display")
    monkeypatch.setattr("anpr_core.kiosk.subprocess.run", MagicMock())
    monkeypatch.setattr("anpr_core.kiosk.find_kiosk_browser", lambda: None)

    connected = parse_xrandr_query(SAMPLE_XRANDR)
    disconnected = [o for o in connected if o.name != "HDMI-1"]

    assert sup.step(connected, now_hhmm="12:00") == "configured"
    assert sup.step(connected, now_hhmm="12:01") == "ok"
    # Unplug HDMI-1 -> waiting, then replug -> reconfigured automatically
    assert sup.step(disconnected, now_hhmm="12:02") == "waiting"
    assert sup.step(connected, now_hhmm="12:03") == "configured"


def test_anpr_ctl_display_set(tmp_path: Path) -> None:
    cfg_copy = tmp_path / "config.yaml"
    cfg_copy.write_text(Path("config.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    rc = ctl_main(
        [
            "--config",
            str(cfg_copy),
            "display",
            "set",
            "HDMI-1",
            "--resolution",
            "1920x1080",
            "--position",
            "mirror",
        ]
    )
    assert rc == 0
    loaded = load_config(cfg_copy)
    assert loaded.display.output == "HDMI-1"
    assert loaded.display.resolution == "1920x1080"
    assert loaded.display.position == "mirror"


@pytest.mark.skipif(shutil.which("Xvfb") is None, reason="Xvfb virtual X11 server requires Linux")
def test_xvfb_available_on_linux() -> None:
    assert shutil.which("Xvfb") is not None
