"""Linux X11 kiosk & second-monitor manager (xrandr, EDID-less VGA, DPMS, hotplug)."""

from __future__ import annotations

import argparse
import logging
import re
import shutil
import signal
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from anpr_core.config import DisplayConfig, load_config

LOGGER = logging.getLogger(__name__)

VESA_1024X768_MODE = "1024x768_60.00"
VESA_1024X768_MODELINE = (
    "63.50",
    "1024",
    "1072",
    "1176",
    "1328",
    "768",
    "771",
    "775",
    "798",
    "-hsync",
    "+vsync",
)


@dataclass(frozen=True)
class XrandrOutput:
    """Parsed xrandr monitor output state."""

    name: str
    connected: bool
    primary: bool
    current_mode: str | None
    modes: tuple[str, ...]
    x_offset: int = 0
    y_offset: int = 0


def parse_xrandr_query(output_text: str) -> list[XrandrOutput]:
    """Parse `xrandr --query` text into structured XrandrOutput records."""
    outputs: list[XrandrOutput] = []
    cur_name: str | None = None
    cur_conn = False
    cur_pri = False
    cur_mode: str | None = None
    cur_x = 0
    cur_y = 0
    cur_modes: list[str] = []

    def _flush() -> None:
        if cur_name is not None:
            outputs.append(
                XrandrOutput(
                    name=cur_name,
                    connected=cur_conn,
                    primary=cur_pri,
                    current_mode=cur_mode,
                    modes=tuple(cur_modes),
                    x_offset=cur_x,
                    y_offset=cur_y,
                )
            )

    for line in output_text.splitlines():
        m = re.match(r"^(\S+)\s+(connected|disconnected)\s*(primary)?\s*(\d+x\d+\+\d+\+\d+)?", line)
        if m:
            _flush()
            cur_name = m.group(1)
            cur_conn = m.group(2) == "connected"
            cur_pri = bool(m.group(3))
            geom = m.group(4)
            if geom:
                parts = geom.split("+")
                cur_mode = parts[0]
                cur_x, cur_y = int(parts[1]), int(parts[2])
            else:
                cur_mode = None
                cur_x, cur_y = 0, 0
            cur_modes = []
        elif cur_name is not None and line.startswith("   "):
            mm = re.match(r"^\s+(\d+x\d+\S*)\s+", line)
            if mm:
                cur_modes.append(mm.group(1))
    _flush()
    return outputs


def resolve_target_output(outputs: list[XrandrOutput], configured: str) -> XrandrOutput | None:
    """Select target connected monitor by 'auto', output name, or numeric index."""
    connected = [o for o in outputs if o.connected]
    if not connected:
        return None
    if configured == "auto":
        non_primary = [o for o in connected if not o.primary]
        return non_primary[0] if non_primary else connected[0]
    if configured.isdigit():
        idx = int(configured)
        return connected[idx] if 0 <= idx < len(connected) else None
    for out in connected:
        if out.name == configured:
            return out
    return None


def build_xrandr_commands(
    target: XrandrOutput,
    primary: XrandrOutput | None,
    cfg: DisplayConfig,
) -> list[list[str]]:
    """Build xrandr command sequence for mode, EDID-less VGA fallback, rotation, and position."""
    cmds: list[list[str]] = []
    chosen_mode = cfg.resolution

    # EDID-less VGA fallback: inject standard VESA 1024x768 if no modes reported
    if not target.modes:
        fallback_mode = chosen_mode or VESA_1024X768_MODE
        if fallback_mode == VESA_1024X768_MODE:
            cmds.append(["xrandr", "--newmode", VESA_1024X768_MODE, *VESA_1024X768_MODELINE])
            cmds.append(["xrandr", "--addmode", target.name, VESA_1024X768_MODE])
        chosen_mode = fallback_mode
    elif chosen_mode is None:
        chosen_mode = target.modes[0]

    cmd = ["xrandr", "--output", target.name, "--mode", chosen_mode, "--rotate", cfg.rotation]
    if primary is not None and primary.name != target.name:
        pos_flag = "--same-as" if cfg.position == "mirror" else "--right-of"
        cmd.extend([pos_flag, primary.name])
    cmds.append(cmd)
    return cmds


def build_dpms_commands(sleep_active: bool = False) -> list[list[str]]:
    """Return xset commands to disable blanking/DPMS during operation (or allow sleep)."""
    if sleep_active:
        return [["xset", "dpms", "force", "standby"]]
    return [["xset", "s", "off"], ["xset", "-dpms"], ["xset", "s", "noblank"]]


def is_in_night_sleep(now_hhmm: str, start: str | None, end: str | None) -> bool:
    """Return True if current HH:MM falls inside optional night sleep window."""
    if not start or not end:
        return False
    if start <= end:
        return start <= now_hhmm < end
    return now_hhmm >= start or now_hhmm < end


def find_kiosk_browser() -> str | None:
    """Find a non-snap Chromium/Chrome binary suitable for systemd kiosk execution."""
    for candidate in ("google-chrome", "chromium-browser", "chromium"):
        path = shutil.which(candidate)
        if path and "/snap/" not in path:
            return path
    return None


def build_kiosk_browser_cmd(
    browser_bin: str,
    url: str,
    target: XrandrOutput,
    profile_dir: Path,
) -> list[str]:
    """Build deterministic Chromium kiosk command positioned on the target monitor."""
    return [
        browser_bin,
        "--kiosk",
        "--noerrdialogs",
        "--disable-infobars",
        "--disable-session-crashed-bubble",
        "--autoplay-policy=no-user-gesture-required",
        f"--user-data-dir={profile_dir}",
        f"--window-position={target.x_offset},{target.y_offset}",
        url,
    ]


class KioskSupervisor:
    """Manages monitor placement, hotplug recovery, DPMS, and kiosk browser restarts."""

    def __init__(self, cfg: DisplayConfig, url: str) -> None:
        self._cfg = cfg
        self._url = url
        self._proc: subprocess.Popen[bytes] | None = None
        self._active_output: str | None = None
        self._last_dpms_sleep: bool | None = None

    def step(
        self,
        outputs: list[XrandrOutput],
        now_hhmm: str | None = None,
    ) -> Literal["waiting", "configured", "ok"]:
        """Evaluate monitor state, handle hotplug/reconnect, and ensure browser is alive."""
        target = resolve_target_output(outputs, self._cfg.output)
        if target is None:
            if self._active_output is not None:
                LOGGER.warning("Target display %r disconnected; waiting for replug", self._cfg.output)
                self._stop_browser()
                self._active_output = None
            return "waiting"

        reconfigure = self._active_output != target.name
        if reconfigure:
            primary = next((o for o in outputs if o.connected and o.primary), None)
            for cmd in build_xrandr_commands(target, primary, self._cfg):
                subprocess.run(cmd, check=False)
            self._active_output = target.name
            LOGGER.info("Configured kiosk output=%s mode=%s", target.name, target.current_mode)

        hhmm = now_hhmm or datetime.now().strftime("%H:%M")
        sleep_now = is_in_night_sleep(hhmm, self._cfg.night_sleep_start, self._cfg.night_sleep_end)
        if self._last_dpms_sleep != sleep_now:
            for cmd in build_dpms_commands(sleep_now):
                subprocess.run(cmd, check=False)
            self._last_dpms_sleep = sleep_now

        if self._proc is None or self._proc.poll() is not None:
            browser = find_kiosk_browser()
            if browser:
                cmd = build_kiosk_browser_cmd(browser, self._url, target, Path("/tmp/anpr-kiosk-profile"))
                self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "configured" if reconfigure else "ok"

    def _stop_browser(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    def step_platform(self, backend: Any) -> Literal["waiting", "configured", "ok"]:
        """Cross-platform monitor check and fullscreen browser launch (Windows/macOS/Mock)."""
        displays = [d for d in backend.list_displays() if d.connected]
        if not displays:
            self._active_output = None
            return "waiting"
        target = None
        if self._cfg.output.isdigit():
            idx = int(self._cfg.output)
            if 0 <= idx < len(displays):
                target = displays[idx]
        elif self._cfg.output != "auto":
            for d in displays:
                if d.name.lower() == self._cfg.output.lower():
                    target = d
                    break
        if target is None:
            non_primary = [d for d in displays if not d.is_primary]
            target = non_primary[0] if non_primary else displays[0]

        reconfigure = self._active_output != target.name
        if reconfigure:
            self._active_output = target.name
            backend.inhibit_sleep(True)
            backend.open_display_browser(self._url, fullscreen=True, screen_index=target.index)
            return "configured"
        return "ok"

    def close(self) -> None:
        """Stop kiosk browser cleanly."""
        self._stop_browser()


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for anpr-kiosk service."""
    parser = argparse.ArgumentParser(description="ANPR Second-Monitor X11 Kiosk")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    url = f"http://127.0.0.1:{cfg.display.port}/display"
    sup = KioskSupervisor(cfg.display, url)
    stop_ev = threading.Event()

    def _on_sig(_signum: int, _frame: object) -> None:
        stop_ev.set()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)
    from anpr_core.platform import get_platform_backend

    backend = get_platform_backend()
    try:
        while not stop_ev.is_set():
            if backend.name == "linux":
                proc = subprocess.run(["xrandr", "--query"], capture_output=True, text=True, check=False)
                outputs = parse_xrandr_query(proc.stdout) if proc.returncode == 0 else []
                sup.step(outputs)
            else:
                sup.step_platform(backend)
            stop_ev.wait(3.0)
    finally:
        sup.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
